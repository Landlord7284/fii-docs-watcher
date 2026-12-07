"""The composition root of `history sync` and `history report`.

The order is what makes each output correct:

    sync      list, settle re-filings, download newest first
    tickers   learn an empty ticker from the newest distribution notice
    cards     for what this sync stored -- after every download, so a card can
              compare with the months the same backfill fetched after it, and
              after the ticker, so its filename carries it
    retire    delete the cards of filings that stopped being live
    reports   regenerate every fund's monthly evolution PDF and the all-funds CSVs

Pipeline B takes its own lock: a sweep and a history sync never wait on each
other, because they share no state but the archive's day directories, where B
only ever adds or removes its own `.ficha.pdf` files.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator
from dataclasses import dataclass, field

from ..clock import retention_window
from ..config import Config
from ..fnet.client import FnetClient
from ..lock import ProcessLock, ShutdownSignal
from ..run import ExitCode, prepare_roots
from ..scope.yaml_store import FundsFile
from . import cards, reports, store, sync, tickers

log = logging.getLogger(__name__)


@dataclass
class HistoryReport:
    sync: sync.SyncReport | None = None
    tickers: tickers.TickerReport | None = None
    cards_written: int = 0
    cards_removed: int = 0
    reports: reports.ReportResult | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        if self.errors:
            return ExitCode.PARTIAL
        if self.sync and (
            self.sync.errors or self.sync.entities_failed or self.sync.download_failed
        ):
            return ExitCode.PARTIAL
        return ExitCode.OK


def _labels(scopes: list) -> dict[int, cards.FundLabel]:
    return {fid: label for fid, label, _ in reports.report_targets(scopes)}


@contextlib.contextmanager
def _session(config: Config) -> Iterator[tuple[store.HistoryRepo, FundsFile]]:
    """The history lock, the watch list and the open history, for one command."""
    prepare_roots(config)
    with ProcessLock(config.paths.history_lock_file):
        funds_file = FundsFile.load(config.paths.funds_file)
        connection = store.connect(config.paths.history_file)
        try:
            yield store.HistoryRepo(connection), funds_file
        finally:
            connection.close()


def execute_sync(config: Config, *, max_downloads: int | None = None) -> HistoryReport:
    report = HistoryReport()
    with _session(config) as (repo, funds_file), ShutdownSignal() as shutdown:
        scopes = funds_file.scopes()
        with FnetClient(config.source) as client:
            report.sync = sync.run(
                client,
                repo,
                config,
                scopes,
                max_downloads=max_downloads,
                shutdown=shutdown,
            )
        report.tickers = tickers.reconcile(repo, config, funds_file, scopes)

        window = retention_window(config.retention.days)
        labels = _labels(scopes)
        report.cards_written = cards.write_for(repo, config, report.sync.stored, labels, window)
        report.cards_removed = cards.retire(repo, config, report.sync.retired_identities)
        report.reports = reports.write_all(repo, config, reports.report_targets(scopes))
    return report


def execute_report(config: Config) -> HistoryReport:
    """Regenerate the reports from what is stored. Never touches the network."""
    report = HistoryReport()
    with _session(config) as (repo, funds_file):
        report.reports = reports.write_all(
            repo, config, reports.report_targets(funds_file.scopes())
        )
    return report
