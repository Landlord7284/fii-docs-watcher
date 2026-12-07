"""The history database: permanent, migrated forward, never rebuilt.

`manifest.sqlite` can afford to be deleted on a schema bump because the next
run re-derives the window from the source. This database cannot: it is the
accumulated result of a backfill that costs tens of minutes per fund against a
source whose responses stall for a minute about half the time. So:

- the schema version lives in `PRAGMA user_version`, like the manifest's;
- version 0 (a new file) is created from `schema.sql`;
- an older version is brought forward by the numbered steps in `MIGRATIONS`,
  each inside one transaction, and never by deleting anything;
- a newer version refuses to open: upgrade the build, never downgrade the data.

The raw XML of every fetched filing is kept in `filings.raw_xml`. Everything
else here -- `facts` and the curated tables -- is derived from it and can be
regenerated whenever the parser improves (`PARSER_VERSION` in `parse.py`).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..clock import timestamp, to_dir_name
from ..fnet.schema import DocumentRow
from .kinds import FilingKind

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2
_SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# target version -> SQL that brings version (target - 1) to it. Never edit a
# shipped entry. A new curated column needs no backfill here: bumping
# `PARSER_VERSION` alongside it re-derives every curated row from raw XML.
MIGRATIONS: dict[int, str] = {
    2: "ALTER TABLE distributions ADD COLUMN amortization_type TEXT;",
}

# Curated tables, in the order they are cleared. Every one is keyed on
# (document_id, version) and holds rows for live filings only.
CURATED_TABLES = (
    "distributions",
    "monthly",
    "quarterly_properties",
    "quarterly_result",
    "quarterly_receivables",
    "annual",
)


class SourceState:
    ACTIVE = "active"
    INACTIVE = "inactive"
    CANCELLED = "cancelled"


def source_state_of(status_text: str | None) -> str:
    """Map `descricaoStatus` onto active / inactive / cancelled.

    Measured values are "Ativo com visualização", "Inativo com visualização"
    and "Cancelado com visualização". Anything unrecognised is treated as
    active: hiding a filing because the source reworded its status would be a
    silent loss, while showing one that was quietly withdrawn is visible and
    corrected by the next re-filing.
    """
    text = (status_text or "").strip().casefold()
    if text.startswith("inativ"):
        return SourceState.INACTIVE
    if text.startswith("cancel"):
        return SourceState.CANCELLED
    return SourceState.ACTIVE


@dataclass(frozen=True)
class Filing:
    """One row of `filings`, without the raw bytes.

    Exposes the same attributes `pipeline.supersede.correlate` reads, so the
    R1/R2 rules are shared rather than reimplemented.
    """

    document_id: int
    version: int
    kind: FilingKind
    fundosnet_id: int
    entity_cnpj: str
    fund_description: str
    category: str
    doc_type: str
    reference_date: str | None
    reference_date_format: str | None
    delivery_at: str
    delivery_date: str
    source_state: str
    source_status_text: str
    superseded_by_id: int | None
    superseded_by_version: int | None
    fetched: bool
    fetch_attempts: int
    last_error: str | None
    parsed_version: int | None
    card_path: str | None

    species: str = ""

    @property
    def identity(self) -> tuple[int, int]:
        return (self.document_id, self.version)

    @property
    def superseded(self) -> bool:
        return self.superseded_by_id is not None

    @property
    def live(self) -> bool:
        """Active at the source, not replaced, and fetched."""
        return self.source_state == SourceState.ACTIVE and not self.superseded and self.fetched


_FILING_COLUMNS = (
    "document_id, version, kind, fundosnet_id, entity_cnpj, fund_description, category, "
    "doc_type, reference_date, reference_date_format, delivery_at, delivery_date, "
    "source_state, source_status_text, superseded_by_id, superseded_by_version, "
    "raw_xml IS NOT NULL AS fetched, fetch_attempts, last_error, parsed_version, card_path"
)


def _filing(row: sqlite3.Row) -> Filing:
    return Filing(
        document_id=row["document_id"],
        version=row["version"],
        kind=FilingKind(row["kind"]),
        fundosnet_id=row["fundosnet_id"],
        entity_cnpj=row["entity_cnpj"],
        fund_description=row["fund_description"],
        category=row["category"],
        doc_type=row["doc_type"],
        reference_date=row["reference_date"],
        reference_date_format=row["reference_date_format"],
        delivery_at=row["delivery_at"],
        delivery_date=row["delivery_date"],
        source_state=row["source_state"],
        source_status_text=row["source_status_text"],
        superseded_by_id=row["superseded_by_id"],
        superseded_by_version=row["superseded_by_version"],
        fetched=bool(row["fetched"]),
        fetch_attempts=row["fetch_attempts"],
        last_error=row["last_error"],
        parsed_version=row["parsed_version"],
        card_path=row["card_path"],
    )


# ------------------------------------------------------------------ connection


def connect(path: Path) -> sqlite3.Connection:
    """Open the history database, creating or migrating it as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = _open(path)
    current = connection.execute("PRAGMA user_version").fetchone()[0]

    if current > SCHEMA_VERSION:
        connection.close()
        raise RuntimeError(
            f"history schema version {current} is newer than this build understands "
            f"({SCHEMA_VERSION}); upgrade fii-docs-watcher rather than downgrading the database"
        )

    if current == 0:
        with transaction(connection):
            for statement in _statements(_SCHEMA_PATH.read_text(encoding="utf-8")):
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        log.info("history schema created", extra={"version": SCHEMA_VERSION, "path": str(path)})
        return connection

    while current < SCHEMA_VERSION:
        target = current + 1
        sql = MIGRATIONS.get(target)
        if sql is None:  # pragma: no cover - a shipped build always carries its steps
            connection.close()
            raise RuntimeError(f"no migration from history schema {current} to {target}")
        with transaction(connection):
            for statement in _statements(sql):
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {target}")
        log.warning(
            "history schema migrated", extra={"from": current, "to": target, "path": str(path)}
        )
        current = target
    return connection


def _statements(script: str) -> Iterator[str]:
    """Split a schema script into statements, so it can run inside one transaction.

    `executescript` would commit implicitly, which is exactly what a migration
    must not do. The schema has no semicolons inside literals or triggers, and
    comment lines are dropped before splitting.
    """
    lines = [line for line in script.splitlines() if not line.lstrip().startswith("--")]
    for statement in "\n".join(lines).split(";"):
        statement = statement.strip()
        if statement:
            yield statement


def _open(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, isolation_level=None, timeout=30.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    return connection


@contextmanager
def transaction(connection: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")


# ------------------------------------------------------------------ repository


class HistoryRepo:
    """Every read and write Pipeline B makes, in one place."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    # ----------------------------------------------------------- listing rows

    def upsert_listing(
        self, row: DocumentRow, *, kind: FilingKind, fundosnet_id: int, entity_cnpj: str
    ) -> bool:
        """Record a listing row. True when the publication is new to the history.

        A row already known only has its mutable fields refreshed -- above all
        its status, which is how a re-filing's `Inativo` reaches the original.
        Nothing here ever triggers a re-download: identity is
        `(document_id, version)`, and that pair's bytes never change.
        """
        state = source_state_of(row.status)
        now = timestamp()
        cursor = self.connection.execute(
            """
            INSERT INTO filings (
                document_id, version, kind, fundosnet_id, entity_cnpj, fund_description,
                category, doc_type, reference_date, reference_date_format, delivery_at,
                delivery_date, source_state, source_status_text, seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (document_id, version) DO NOTHING
            """,
            (
                row.document_id,
                row.version,
                kind.value,
                fundosnet_id,
                entity_cnpj,
                row.fund_description,
                row.category,
                row.doc_type,
                row.reference_date,
                row.reference_date_format,
                row.delivery_at.isoformat(timespec="minutes"),
                to_dir_name(row.delivery_date),
                state,
                row.status,
                now,
            ),
        )
        if cursor.rowcount:
            return True
        self.connection.execute(
            """
            UPDATE filings
               SET source_state = ?, source_status_text = ?, fund_description = ?,
                   category = ?, doc_type = ?, reference_date = ?, reference_date_format = ?,
                   seen_at = ?
             WHERE document_id = ? AND version = ?
            """,
            (
                state,
                row.status,
                row.fund_description,
                row.category,
                row.doc_type,
                row.reference_date,
                row.reference_date_format,
                now,
                row.document_id,
                row.version,
            ),
        )
        return False

    # ----------------------------------------------------------------- reads

    def get(self, document_id: int, version: int) -> Filing | None:
        row = self.connection.execute(
            f"SELECT {_FILING_COLUMNS} FROM filings WHERE document_id = ? AND version = ?",
            (document_id, version),
        ).fetchone()
        return _filing(row) if row else None

    def raw_xml(self, document_id: int, version: int) -> bytes | None:
        row = self.connection.execute(
            "SELECT raw_xml FROM filings WHERE document_id = ? AND version = ?",
            (document_id, version),
        ).fetchone()
        return bytes(row["raw_xml"]) if row and row["raw_xml"] is not None else None

    def filings(self, fundosnet_id: int | None = None) -> list[Filing]:
        if fundosnet_id is None:
            rows = self.connection.execute(f"SELECT {_FILING_COLUMNS} FROM filings").fetchall()
        else:
            rows = self.connection.execute(
                f"SELECT {_FILING_COLUMNS} FROM filings WHERE fundosnet_id = ?", (fundosnet_id,)
            ).fetchall()
        return [_filing(row) for row in rows]

    def pending_fetch(self, fundosnet_ids: Iterable[int]) -> list[Filing]:
        """Filings still to download, newest delivery first.

        Newest first so that an interrupted or capped backfill has already
        produced the part of the history a reader looks at first. Inactive,
        cancelled and superseded filings are never fetched: their numbers are
        not the live ones, and the raw XML of a replaced version is only worth
        keeping when it was already stored before it was replaced.
        """
        ids = sorted(set(fundosnet_ids))
        if not ids:
            return []
        placeholders = ", ".join("?" for _ in ids)
        rows = self.connection.execute(
            f"""
            SELECT {_FILING_COLUMNS} FROM filings
             WHERE raw_xml IS NULL
               AND source_state = 'active'
               AND superseded_by_id IS NULL
               AND fundosnet_id IN ({placeholders})
             ORDER BY delivery_at DESC, document_id DESC
            """,
            ids,
        ).fetchall()
        return [_filing(row) for row in rows]

    def needs_parse(self, parser_version: int) -> list[Filing]:
        rows = self.connection.execute(
            f"""
            SELECT {_FILING_COLUMNS} FROM filings
             WHERE raw_xml IS NOT NULL
               AND (parsed_version IS NULL OR parsed_version <> ?)
             ORDER BY delivery_at
            """,
            (parser_version,),
        ).fetchall()
        return [_filing(row) for row in rows]

    def live(self, fundosnet_ids: Iterable[int] | None = None) -> list[Filing]:
        filings = [f for f in self.filings() if f.live]
        if fundosnet_ids is None:
            return filings
        wanted = set(fundosnet_ids)
        return [f for f in filings if f.fundosnet_id in wanted]

    def counts(self) -> list[sqlite3.Row]:
        """Per fund and kind: how many live, pending and retired filings."""
        return self.connection.execute(
            """
            SELECT fundosnet_id, kind,
                   SUM(raw_xml IS NOT NULL AND source_state = 'active'
                       AND superseded_by_id IS NULL) AS live,
                   SUM(raw_xml IS NULL AND source_state = 'active'
                       AND superseded_by_id IS NULL) AS pending,
                   SUM(source_state <> 'active' OR superseded_by_id IS NOT NULL) AS retired,
                   MIN(reference_date) AS first_reference,
                   MAX(reference_date) AS last_reference
              FROM filings
             GROUP BY fundosnet_id, kind
             ORDER BY fundosnet_id, kind
            """
        ).fetchall()

    def facts(self, document_id: int, version: int) -> list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT path, ordinal, value_text, value_num FROM facts "
            "WHERE document_id = ? AND version = ? ORDER BY rowid",
            (document_id, version),
        ).fetchall()

    def curated(self, table: str, fundosnet_id: int) -> list[sqlite3.Row]:
        if table not in CURATED_TABLES:
            raise ValueError(f"not a curated table: {table}")
        return self.connection.execute(
            f"SELECT * FROM {table} WHERE fundosnet_id = ? ORDER BY rowid", (fundosnet_id,)
        ).fetchall()

    # ----------------------------------------------------------------- writes

    def store_content(self, filing: Filing, content: bytes, content_hash: str) -> None:
        self.connection.execute(
            """
            UPDATE filings
               SET raw_xml = ?, content_sha256 = ?, fetched_at = ?,
                   fetch_attempts = fetch_attempts + 1, last_error = NULL
             WHERE document_id = ? AND version = ?
            """,
            (content, content_hash, timestamp(), filing.document_id, filing.version),
        )

    def record_failure(self, filing: Filing, error: str) -> None:
        self.connection.execute(
            """
            UPDATE filings SET fetch_attempts = fetch_attempts + 1, last_error = ?
             WHERE document_id = ? AND version = ?
            """,
            (error[:500], filing.document_id, filing.version),
        )

    def replace_facts(
        self, identity: tuple[int, int], facts: Iterable[tuple[str, int, str | None, float | None]]
    ) -> None:
        document_id, version = identity
        self.connection.execute(
            "DELETE FROM facts WHERE document_id = ? AND version = ?", (document_id, version)
        )
        self.connection.executemany(
            "INSERT INTO facts (document_id, version, path, ordinal, value_text, value_num) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(document_id, version, *fact) for fact in facts],
        )

    def clear_curated(self, identity: tuple[int, int]) -> None:
        for table in CURATED_TABLES:
            self.connection.execute(
                f"DELETE FROM {table} WHERE document_id = ? AND version = ?", identity
            )

    def insert_curated(self, table: str, rows: list[dict[str, Any]]) -> None:
        if table not in CURATED_TABLES:
            raise ValueError(f"not a curated table: {table}")
        for row in rows:
            columns = ", ".join(row)
            placeholders = ", ".join("?" for _ in row)
            self.connection.execute(
                f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", list(row.values())
            )

    def set_parsed(self, identity: tuple[int, int], parser_version: int) -> None:
        self.connection.execute(
            "UPDATE filings SET parsed_version = ? WHERE document_id = ? AND version = ?",
            (parser_version, *identity),
        )

    def mark_superseded(self, loser: tuple[int, int], winner: tuple[int, int]) -> bool:
        """Record what replaced a filing. True when this is news."""
        cursor = self.connection.execute(
            """
            UPDATE filings SET superseded_by_id = ?, superseded_by_version = ?
             WHERE document_id = ? AND version = ?
               AND (superseded_by_id IS NOT ? OR superseded_by_version IS NOT ?)
            """,
            (*winner, *loser, winner[0], winner[1]),
        )
        return bool(cursor.rowcount)

    def set_card_path(self, identity: tuple[int, int], relative: str | None) -> None:
        self.connection.execute(
            "UPDATE filings SET card_path = ? WHERE document_id = ? AND version = ?",
            (relative, *identity),
        )

    # ------------------------------------------------------------- sync state

    def sync_state(self, fundosnet_id: int) -> sqlite3.Row | None:
        return self.connection.execute(
            "SELECT * FROM sync_state WHERE fundosnet_id = ?", (fundosnet_id,)
        ).fetchone()

    def last_synced_at(self) -> str | None:
        """When any fund was last synced: the newest sync, across the history."""
        row = self.connection.execute("SELECT MAX(last_synced_at) FROM sync_state").fetchone()
        return row[0] if row else None

    def save_sync_state(
        self, fundosnet_id: int, *, oldest_date: str, last_delivery_date: str | None
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO sync_state (fundosnet_id, oldest_date, last_delivery_date, last_synced_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (fundosnet_id) DO UPDATE SET
                oldest_date = excluded.oldest_date,
                last_delivery_date = COALESCE(excluded.last_delivery_date,
                                              sync_state.last_delivery_date),
                last_synced_at = excluded.last_synced_at
            """,
            (fundosnet_id, oldest_date, last_delivery_date, timestamp()),
        )

    # ------------------------------------------------------------------- meta

    def meta(self, key: str) -> str | None:
        row = self.connection.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.connection.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
