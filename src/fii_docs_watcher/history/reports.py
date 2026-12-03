"""Evolution reports per fund, written to `documents_root/_reports/<FUND>/`.

One report per filing type, never one document mixing timelines: a monthly
series, a quarterly one and an annual one move at different cadences and read
badly side by side.

- Informe Mensal: a PDF per fund in the ANEXO 39-I layout, and one long CSV
  with every fund's series.
- Informe Trimestral: the long CSV only. Its fixed lines are few enough that a
  spreadsheet shows their evolution better than a PDF would, and the rest of
  the form -- the position lists -- is a snapshot with no series to draw. The
  quarter itself is read on its card.

`_reports/` is not a date, so A's purge leaves it alone, and it is named in
`PROTECTED_NAMES` so that is a decision rather than an accident. Every file is
written through `.tmp/` and renamed into place, so a reader opening one
mid-sync gets the previous version, never half of the new one.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import Config
from . import evolution
from .cards import FundLabel
from .store import HistoryRepo

log = logging.getLogger(__name__)

MONTHLY_STEM = "Informe-Mensal_evolutivo"
# Every monitored fund's monthly series, one long table, at the reports root.
MONTHLY_CSV = "Informe-Mensal.csv"
QUARTERLY_CSV = "Informe-Trimestral.csv"


@dataclass
class ReportResult:
    written: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _place(config: Config, target: Path, content: bytes) -> None:
    staging = config.paths.tmp_dir
    staging.mkdir(parents=True, exist_ok=True)
    temporary = staging / f".{target.name}.part"
    try:
        with temporary.open("wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        with suppress(OSError):
            temporary.chmod(config.files.file_mode)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def write(
    repo: HistoryRepo,
    config: Config,
    label: FundLabel,
    grid: evolution.Grid,
    *,
    name: str,
) -> list[str]:
    """Write one entity's PDF evolution. Paths relative to documents_root."""
    directory = config.paths.reports_dir / name
    directory.mkdir(parents=True, exist_ok=True)
    with suppress(OSError):
        directory.chmod(config.files.directory_mode)
    target = directory / f"{name}_{MONTHLY_STEM}.pdf"
    _place(config, target, evolution.render_pdf(grid, label))
    return [str(target.relative_to(config.paths.documents_root))]


def write_all(
    repo: HistoryRepo, config: Config, targets: list[tuple[int, FundLabel, str]]
) -> ReportResult:
    """Each fund's monthly PDF, then one CSV per filing type holding every fund."""
    result = ReportResult()
    monthly: list[list[str]] = []
    quarterly: list[list[str]] = []
    for fundosnet_id, label, name in targets:
        try:
            grid = evolution.build(repo, fundosnet_id, evolution.MONTHLY)
            if grid.columns:
                result.written += write(repo, config, label, grid, name=name)
                monthly.extend(evolution.long_rows(grid, label, name))
            quarters = evolution.build(repo, fundosnet_id, evolution.QUARTERLY)
            quarterly.extend(evolution.long_rows(quarters, label, name))
            if not grid.columns and not quarters.columns:
                result.skipped.append(name)
        except Exception as exc:  # one fund's report never blocks the others
            log.error("report could not be written", extra={"fund": name, "error": str(exc)})
            result.skipped.append(name)
    for filename, rows in ((MONTHLY_CSV, monthly), (QUARTERLY_CSV, quarterly)):
        if not rows:
            continue
        config.paths.reports_dir.mkdir(parents=True, exist_ok=True)
        target = config.paths.reports_dir / filename
        _place(config, target, evolution.render_long_csv(rows))
        result.written.append(str(target.relative_to(config.paths.documents_root)))
    if result.written:
        log.info("reports written", extra={"files": len(result.written)})
    return result


def report_targets(
    scopes: Iterable[Any],
) -> list[tuple[int, FundLabel, str]]:
    """One target per entity, named after the fund; classes get their id appended."""
    targets = []
    for scope in scopes:
        for entity in scope.entities:
            label = FundLabel(
                ticker=scope.ticker,
                description=scope.legal_name or entity.fnet_fund_description,
                cnpj=entity.normalized_cnpj or entity.cnpj,
            )
            name = label.prefix
            if len(scope.entities) > 1:
                name = f"{name}_{entity.fundosnet_id}"
            targets.append((entity.fundosnet_id, label, name))
    return targets
