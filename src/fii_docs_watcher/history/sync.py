"""`history sync`: bringing the structured-filing history up to date.

Per entity, one listing scan covers everything a sync needs to know:

    first sync, or the depth widened   [today - depth, today]       backfill
    afterwards                         [today - revalidate, today]  incremental

The incremental window is the revalidation window on purpose. Every new
filing arrives with a recent delivery date, so the six months that catch a
late re-filing's `Inativo` mark also catch everything new, and one scan does
both. A re-filing older than that is not lost either: the replacement itself
is recent, and R2 retires the original as soon as both are known.

Downloads come afterwards, for every entity at once, **newest delivery first**
and committed one at a time. A sync interrupted at any point resumes where it
stopped, and a capped run (`--max-downloads`) has already produced the part of
the history a reader looks at first. At 24 months a fund is about seventy
downloads, and with this source's bimodal latency that is 35-70 minutes, so
both properties matter.

A failure is isolated to its entity or its filing and the rest proceed. Nothing
here touches Pipeline A's manifest or files.
"""

from __future__ import annotations

import calendar
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from ..clock import parse_dir_name, to_dir_name, today
from ..config import Config
from ..errors import WatcherError
from ..fnet import download, listing
from ..fnet.client import FnetClient
from ..lock import ShutdownSignal
from ..pipeline.supersede import correlate
from ..scope.models import Entity, Scope
from . import parse
from .kinds import kind_of
from .store import Filing, HistoryRepo, transaction

log = logging.getLogger(__name__)

# A fetch that keeps failing is still retried every sync, but loudly.
NOISY_ATTEMPTS = 5

# The download phase is long and quiet: a backfill is hundreds of requests, any
# of which can stall ~60s. Progress is reported at most this often, so the
# terminal shows the sync is alive without a line per filing.
PROGRESS_INTERVAL_SECONDS = 30.0


@dataclass
class SyncReport:
    entities: int = 0
    entities_failed: int = 0
    listed: int = 0
    new: int = 0
    downloaded: int = 0
    download_failed: int = 0
    pending: int = 0
    capped: bool = False
    retired: int = 0
    reparsed: int = 0
    interrupted: bool = False
    # Filings stored by this sync, for the caller to render cards from once
    # every download has landed and the ticker has been learned.
    stored: list[tuple[int, int]] = field(default_factory=list)
    # Filings that stopped being live, whose cards (if any) must go.
    retired_identities: list[tuple[int, int]] = field(default_factory=list)
    unresolved_scopes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def months_before(value: date, months: int) -> date:
    """The same day `months` earlier, clamped to the end of a shorter month."""
    year_offset, month_index = divmod(value.month - 1 - months, 12)
    year = value.year + year_offset
    month = month_index + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def depth_for(scope: Scope, config: Config) -> int:
    return scope.history_months or config.history.months


def _window(
    repo: HistoryRepo, entity: Entity, depth: int, config: Config
) -> tuple[date, date, bool]:
    """The window to scan, and whether it is a backfill."""
    last = today()
    target_oldest = months_before(last, depth)
    revalidate_from = months_before(last, config.history.revalidate_months)
    state = repo.sync_state(entity.fundosnet_id)
    oldest = parse_dir_name(state["oldest_date"]) if state and state["oldest_date"] else None
    if oldest is None or oldest > target_oldest:
        return target_oldest, last, True
    return min(revalidate_from, last), last, False


def _snapshot(
    repo: HistoryRepo, fundosnet_id: int
) -> dict[tuple[int, int], tuple[str, int | None]]:
    return {
        filing.identity: (filing.source_state, filing.superseded_by_id)
        for filing in repo.filings(fundosnet_id)
    }


def list_entity(
    client: FnetClient,
    repo: HistoryRepo,
    config: Config,
    scope: Scope,
    entity: Entity,
    report: SyncReport,
) -> None:
    """Scan one entity's window, record what it shows, and settle re-filings."""
    first, last, backfill = _window(repo, entity, depth_for(scope, config), config)
    log.info(
        "listing structured filings",
        extra={
            "fund": scope.label,
            "fundosnet_id": entity.fundosnet_id,
            "first": to_dir_name(first),
            "last": to_dir_name(last),
            "backfill": backfill,
        },
    )
    result = listing.scan(
        client,
        first=first,
        last=last,
        fundosnet_id=entity.fundosnet_id,
        page_length=config.source.page_length,
        fund_type=entity.fnet_fund_type,
    )

    before = _snapshot(repo, entity.fundosnet_id)
    newest: str | None = None
    with transaction(repo.connection):
        for row in result.rows:
            kind = kind_of(row.doc_type)
            if kind is None:
                continue
            report.listed += 1
            if repo.upsert_listing(
                row,
                kind=kind,
                fundosnet_id=entity.fundosnet_id,
                entity_cnpj=entity.normalized_cnpj or entity.cnpj,
            ):
                report.new += 1
            delivered = to_dir_name(row.delivery_date)
            newest = max(newest or delivered, delivered)

        for loser, winner in correlate(repo.filings(entity.fundosnet_id)):
            if repo.mark_superseded(loser.identity, winner.identity):
                log.info(
                    "structured filing superseded by a re-filing",
                    extra={
                        "fund": scope.label,
                        "kind": loser.kind.value,
                        "reference": loser.reference_date,
                        "loser": f"{loser.document_id} v{loser.version}",
                        "winner": f"{winner.document_id} v{winner.version}",
                    },
                )

        # Anything whose standing changed -- marked Inativo or Cancelado by the
        # source, or replaced by R1/R2 -- is re-applied, which drops its
        # curated rows. Its facts and raw XML stay: they are what was filed.
        for filing in repo.filings(entity.fundosnet_id):
            previous = before.get(filing.identity)
            current = (filing.source_state, filing.superseded_by_id)
            if previous is None or previous == current or not filing.fetched:
                continue
            content = repo.raw_xml(*filing.identity)
            if content is not None:
                try:
                    parse.apply(repo, filing, content)
                except WatcherError:
                    repo.clear_curated(filing.identity)
            report.retired += 1
            report.retired_identities.append(filing.identity)

        if result.complete:
            state = repo.sync_state(entity.fundosnet_id)
            kept_oldest = state["oldest_date"] if state and state["oldest_date"] else None
            oldest = to_dir_name(first) if backfill or kept_oldest is None else kept_oldest
            repo.save_sync_state(entity.fundosnet_id, oldest_date=oldest, last_delivery_date=newest)

    if not result.complete:
        # The rows found are real and are kept, but an incomplete backfill
        # proves nothing about the span it missed: the depth stays unclaimed and
        # the next sync scans it again.
        message = (
            f"{scope.label}: listing scan incomplete "
            f"({len(result.rows)} of {result.records_filtered}); will retry next sync"
        )
        report.warnings.append(message)
        log.warning(message, extra={"fundosnet_id": entity.fundosnet_id})


def _duration(seconds: float) -> str:
    """`45s`, `12m`, `1h05m`: coarse on purpose, since the estimate is."""
    seconds = max(0, round(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h{minutes % 60:02d}m"


class _Progress:
    """Throttled progress for the download phase, with a naive ETA.

    The estimate is the mean time per filing so far times what is left. With
    this source's bimodal latency (~0.3s or ~60s) it is rough early on and
    settles as the sample grows; it is a sense of scale, not a promise.
    """

    def __init__(
        self,
        total: int,
        *,
        interval: float = PROGRESS_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.total = total
        self.interval = interval
        self.clock = clock
        self.started = clock()
        self.last_report = self.started
        self.done = 0

    def advance(self, report: SyncReport) -> None:
        self.done += 1
        now = self.clock()
        if self.done >= self.total or now - self.last_report < self.interval:
            return
        self.last_report = now
        elapsed = now - self.started
        remaining = elapsed / self.done * (self.total - self.done)
        log.info(
            "downloading structured filings",
            extra={
                "done": f"{self.done}/{self.total}",
                "ok": report.downloaded,
                "failed": report.download_failed,
                "elapsed": _duration(elapsed),
                "eta": _duration(remaining),
            },
        )


def fetch_pending(
    client: FnetClient,
    repo: HistoryRepo,
    fundosnet_ids: set[int],
    report: SyncReport,
    *,
    max_downloads: int | None,
    shutdown: ShutdownSignal | None,
) -> list[tuple[int, int]]:
    """Download pending filings, newest first. Returns the identities stored."""
    stored_identities: list[tuple[int, int]] = []
    pending = repo.pending_fetch(fundosnet_ids)
    if max_downloads is not None and len(pending) > max_downloads:
        report.capped = True
        pending = pending[:max_downloads]

    if pending:
        log.info(
            "downloading structured filings, newest first",
            extra={"pending": len(pending), "capped": report.capped},
        )
    progress = _Progress(len(pending))
    for filing in pending:
        if shutdown is not None and shutdown.requested:
            report.interrupted = True
            break
        try:
            fetched = download.fetch(
                client,
                document_id=filing.document_id,
                version=filing.version,
                expect_structured=True,
            )
            if fetched.kind is not download.ContentKind.XML:
                raise WatcherError(
                    f"structured filing arrived as {fetched.kind.value}, not XML",
                    context={"document_id": filing.document_id},
                )
        except WatcherError as exc:
            report.download_failed += 1
            with transaction(repo.connection):
                repo.record_failure(filing, str(exc))
            noisy = filing.fetch_attempts + 1 >= NOISY_ATTEMPTS
            log.log(
                logging.ERROR if noisy else logging.WARNING,
                "structured filing could not be fetched; will retry next sync",
                extra={
                    "document_id": filing.document_id,
                    "version": filing.version,
                    "attempts": filing.fetch_attempts + 1,
                    "error": str(exc),
                },
            )
            progress.advance(report)
            continue

        with transaction(repo.connection):
            repo.store_content(filing, fetched.content, fetched.content_hash)
        report.downloaded += 1
        stored = repo.get(*filing.identity)
        assert stored is not None
        if _apply_isolated(repo, stored, fetched.content, report) is not None:
            stored_identities.append(stored.identity)
        progress.advance(report)

    report.pending = len(repo.pending_fetch(fundosnet_ids))
    return stored_identities


def _apply_isolated(
    repo: HistoryRepo, filing: Filing, content: bytes, report: SyncReport
) -> parse.Node | None:
    """Parse one filing in its own transaction. A bad filing never stops the rest."""
    try:
        with transaction(repo.connection):
            return parse.apply(repo, filing, content)
    except WatcherError as exc:
        message = f"filing {filing.document_id} v{filing.version} could not be parsed: {exc}"
        report.errors.append(message)
        log.error(message, extra={"document_id": filing.document_id})
        with transaction(repo.connection):
            repo.record_failure(filing, f"parse: {exc}")
        return None


def reparse(repo: HistoryRepo, report: SyncReport) -> None:
    """Re-derive facts and curated rows for every filing the parser has not seen.

    Covers a parser upgrade (`PARSER_VERSION` bumped) and any filing whose
    earlier parse failed. Cheap: it reads stored bytes, never the network.
    """
    for filing in repo.needs_parse(parse.PARSER_VERSION):
        content = repo.raw_xml(*filing.identity)
        if content is None:  # pragma: no cover - needs_parse selects stored rows
            continue
        if _apply_isolated(repo, filing, content, report) is not None:
            report.reparsed += 1


def run(
    client: FnetClient,
    repo: HistoryRepo,
    config: Config,
    scopes: list[Scope],
    *,
    max_downloads: int | None = None,
    shutdown: ShutdownSignal | None = None,
) -> SyncReport:
    report = SyncReport()
    reparse(repo, report)

    fundosnet_ids: set[int] = set()
    for scope in scopes:
        if not scope.entities:
            report.unresolved_scopes.append(scope.label)
            continue
        for entity in scope.entities:
            if shutdown is not None and shutdown.requested:
                report.interrupted = True
                return report
            report.entities += 1
            fundosnet_ids.add(entity.fundosnet_id)
            try:
                list_entity(client, repo, config, scope, entity, report)
            except WatcherError as exc:
                report.entities_failed += 1
                message = f"{scope.label} (fundosnet_id {entity.fundosnet_id}): {exc}"
                report.errors.append(message)
                log.error(
                    "structured-filing listing failed for an entity; continuing with the rest",
                    extra={
                        "fund": scope.label,
                        "fundosnet_id": entity.fundosnet_id,
                        "error": str(exc),
                    },
                )

    if report.unresolved_scopes:
        log.warning(
            "scopes without resolved entities are skipped; run `resolve` or the daily run first",
            extra={"scopes": report.unresolved_scopes},
        )

    report.stored = fetch_pending(
        client, repo, fundosnet_ids, report, max_downloads=max_downloads, shutdown=shutdown
    )
    log.info(
        "history sync finished",
        extra={
            "entities": report.entities,
            "new": report.new,
            "downloaded": report.downloaded,
            "failed": report.download_failed,
            "pending": report.pending,
            "retired": report.retired,
        },
    )
    return report
