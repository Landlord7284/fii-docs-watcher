"""The commands a person runs by hand, beside the run they must not disturb.

`reconcile`, `purge` and `rm` change the manifest or the archive, so they take
the run lock: a document being downloaded looks exactly like one a crash left
behind, and only the lock tells them apart. `status` summarises both the archive
and the structured filings, in words a reader knows -- never "Pipeline B".
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from conftest import make_row, write_funds_yaml
from fii_docs_watcher import cli
from fii_docs_watcher.config import Config
from fii_docs_watcher.errors import LockHeldError
from fii_docs_watcher.fnet.schema import parse_row
from fii_docs_watcher.history import store
from fii_docs_watcher.history.kinds import FilingKind
from fii_docs_watcher.lock import ProcessLock

CNPJ = "08431747000106"


@pytest.fixture
def running(config: Config):
    """A run in progress: someone else holds the run lock."""
    config.paths.data_root.mkdir(parents=True, exist_ok=True)
    with ProcessLock(config.paths.lock_file):
        yield config


class TestCommandsThatChangeTheArchiveWaitForNoRun:
    def test_reconcile_is_refused_during_a_run(self, running: Config) -> None:
        with pytest.raises(LockHeldError):
            cli.cmd_reconcile(running, argparse.Namespace())

    def test_purge_is_refused_during_a_run(self, running: Config) -> None:
        with pytest.raises(LockHeldError):
            cli.cmd_purge(running, argparse.Namespace())

    def test_rm_is_refused_during_a_run_and_leaves_the_watch_list(
        self, running: Config
    ) -> None:
        write_funds_yaml(running.paths.funds_file, CNPJ, 21348)
        args = argparse.Namespace(query=CNPJ, yes=True, delete_documents=False)

        with pytest.raises(LockHeldError):
            cli.cmd_rm(running, args)

        assert len(cli.FundsFile.load(running.paths.funds_file).scopes()) == 1

    def test_reconcile_runs_when_nothing_holds_the_lock(self, config: Config, capsys) -> None:
        config.paths.data_root.mkdir(parents=True, exist_ok=True)
        assert cli.cmd_reconcile(config, argparse.Namespace()) == 0
        assert "promoted=0" in capsys.readouterr().out


class TestStatusIncludesTheStructuredFilings:
    def test_an_empty_history_says_so(self, config: Config, capsys) -> None:
        config.paths.data_root.mkdir(parents=True, exist_ok=True)

        cli.cmd_status(config, argparse.Namespace())

        out = capsys.readouterr().out
        assert "structured filings:" in out
        assert "(nothing stored yet)" in out
        assert "pipeline" not in out.lower()

    def test_stored_filings_are_counted_per_type(self, config: Config, capsys) -> None:
        config.paths.data_root.mkdir(parents=True, exist_ok=True)
        connection = store.connect(config.paths.history_file)
        try:
            repo = store.HistoryRepo(connection)
            for document_id in (1, 2):
                repo.upsert_listing(
                    parse_row(make_row(document_id)),
                    kind=FilingKind.MONTHLY,
                    fundosnet_id=10,
                    entity_cnpj=CNPJ,
                )
            connection.commit()
        finally:
            connection.close()

        cli.cmd_status(config, argparse.Namespace())

        out = capsys.readouterr().out
        assert "Informe Mensal" in out
        # Listed but not downloaded yet: counted as waiting, not as stored.
        assert "2 filing(s) waiting to download" in out


class TestTheCommandSet:
    def test_resolve_is_gone(self) -> None:
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args(["resolve"])

    @pytest.mark.parametrize("command", ["sync", "report", "status"])
    def test_every_history_command_dispatches_and_describes_itself(self, command) -> None:
        parser = cli.build_parser()
        args = parser.parse_args(["history", command])
        assert args.handler.__name__ == f"cmd_history_{command}"

        sub = next(a for a in parser._subparsers._group_actions)
        history = sub.choices["history"]
        leaf = next(a for a in history._subparsers._group_actions).choices[command]
        assert leaf.description

    def test_the_history_help_does_not_name_an_internal_pipeline(self) -> None:
        parser = cli.build_parser()
        sub = next(a for a in parser._subparsers._group_actions)
        assert "pipeline" not in sub.choices["history"].description.lower()
