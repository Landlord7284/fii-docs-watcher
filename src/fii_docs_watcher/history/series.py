"""Time series read back from the curated tables, for cards and reports.

The curated tables already hold live filings only, so this module's one job is
ordering and de-duplicating: two live filings for one period should not exist
(R2 retires the older version), but if the source ever leaves two standing,
the later filing -- the higher `document_id` -- is the one shown, rather than
the series silently doubling a month.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from .store import HistoryRepo


def _rows(repo: HistoryRepo, table: str, fundosnet_id: int) -> list[dict[str, Any]]:
    return [dict(row) for row in repo.curated(table, fundosnet_id)]


def _latest_per(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    best: dict[Any, dict[str, Any]] = {}
    for row in rows:
        period = row.get(key)
        if period is None:
            continue
        current = best.get(period)
        if current is None or (row["version"], row["document_id"]) > (
            current["version"],
            current["document_id"],
        ):
            best[period] = row
    return [best[period] for period in sorted(best)]


def monthly(repo: HistoryRepo, fundosnet_id: int) -> list[dict[str, Any]]:
    return _latest_per(_rows(repo, "monthly", fundosnet_id), "competence")


def distributions(repo: HistoryRepo, fundosnet_id: int) -> list[dict[str, Any]]:
    rows = _rows(repo, "distributions", fundosnet_id)
    rows.sort(key=lambda r: (r["base_date"] or "", r["document_id"], r["ordinal"]))
    return rows


def quarterly_results(repo: HistoryRepo, fundosnet_id: int) -> list[dict[str, Any]]:
    return _latest_per(_rows(repo, "quarterly_result", fundosnet_id), "reference_date")


def annual(repo: HistoryRepo, fundosnet_id: int) -> list[dict[str, Any]]:
    return _latest_per(_rows(repo, "annual", fundosnet_id), "reference_date")


@dataclass
class QuarterProperties:
    reference_date: str
    document_id: int
    rows: list[dict[str, Any]]


def quarterly_properties(repo: HistoryRepo, fundosnet_id: int) -> list[QuarterProperties]:
    """Property rows grouped by quarter, oldest first, one filing per quarter."""
    by_filing: dict[tuple[str, int, int], list[dict[str, Any]]] = defaultdict(list)
    for row in _rows(repo, "quarterly_properties", fundosnet_id):
        if row["reference_date"]:
            by_filing[(row["reference_date"], row["version"], row["document_id"])].append(row)
    chosen: dict[str, tuple[int, int]] = {}
    for reference, version, document_id in by_filing:
        if reference not in chosen or (version, document_id) > chosen[reference]:
            chosen[reference] = (version, document_id)
    return [
        QuarterProperties(
            reference_date=reference,
            document_id=chosen[reference][1],
            rows=by_filing[(reference, *chosen[reference])],
        )
        for reference in sorted(chosen)
    ]


def receivables(repo: HistoryRepo, fundosnet_id: int, document_id: int) -> list[dict[str, Any]]:
    return [
        row
        for row in _rows(repo, "quarterly_receivables", fundosnet_id)
        if row["document_id"] == document_id
    ]


def shift_month(period: str | None, months: int) -> str | None:
    """`2026-10` (or `2026-10-31`) shifted by `months`, as `yyyy-mm`."""
    if not period or len(period) < 7 or period[4] != "-":
        return None
    index = int(period[:4]) * 12 + int(period[5:7]) - 1 + months
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def trailing_sum(rows: list[dict[str, Any]], *, until: str | None, months: int = 12) -> float:
    """Sum of distribution amounts with a base date in the `months` up to `until`.

    Counts by calendar month of the base date, so twelve monthly payments sum
    to twelve whatever day of the month each fell on.
    """
    if not until:
        return 0.0
    year, month = int(until[:4]), int(until[5:7])
    start_index = year * 12 + month - 1 - (months - 1)
    total = 0.0
    for row in rows:
        base = row.get("base_date")
        if not base or row.get("amount") is None or row.get("kind") != "Rendimento":
            continue
        index = int(base[:4]) * 12 + int(base[5:7]) - 1
        if start_index <= index <= year * 12 + month - 1:
            total += row["amount"]
    return total
