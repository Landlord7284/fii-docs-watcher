"""How a command decides which fund a person means.

The rule under test: an exact ticker or CNPJ acts, part of a name never acts on
its own. A person chooses or confirms it, and without a terminal it is refused
-- otherwise `rm renda --yes` removes whichever fund still shares the word once
the intended one has left the list.
"""

from __future__ import annotations

import pytest

from fii_docs_watcher import cli
from fii_docs_watcher.config import Config
from fii_docs_watcher.cvm.registry import RegisteredFund, RegistrySnapshot
from fii_docs_watcher.scope.cnpj import parse_typed
from fii_docs_watcher.scope.models import Entity, Scope, ScopeMode
from fii_docs_watcher.scope.yaml_store import FundsFile

KNRI = "12005956000165"
FATN = "30567216000102"
UMBRELLA = "59849627000164"
ITS_CLASS = "59890241000104"

WATCHED = (
    (KNRI, "KNRI11", "KINEA RENDA IMOBILIÁRIA"),
    (FATN, "FATN11", "BRC RENDA CORPORATIVA"),
    (UMBRELLA, "MULT11", "FUNDO GUARDA CHUVA"),
)


def _fund(index: int, cnpj: str, name: str) -> RegisteredFund:
    return RegisteredFund(
        registry_id=str(index),
        cnpj=cnpj,
        cvm_code=str(index),
        legal_name=name,
        situation="Em Funcionamento Normal",
        family="FII",
    )


class _Registry:
    funds = (
        _fund(1, KNRI, "KINEA RENDA IMOBILIÁRIA"),
        _fund(2, FATN, "BRC RENDA CORPORATIVA"),
        *(_fund(100 + n, f"{n:014d}", f"SHOPPING NUMERO {n:02d}") for n in range(1, 31)),
    )

    def __init__(self, *_args: object) -> None:
        pass

    def load(self, *_args: object) -> RegistrySnapshot:
        return RegistrySnapshot(list(self.funds), [], fetched_at="2026-12-27T00:00:00Z")


@pytest.fixture
def cli_run(config: Config, monkeypatch: pytest.MonkeyPatch):
    """Run a command line; `answers` puts a person at the terminal."""
    config.paths.data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cli, "_bootstrap", lambda _args: config)
    monkeypatch.setattr(cli, "RegistryCache", _Registry)

    def run(*argv: str, answers: list[str] | None = None) -> int:
        queue = list(answers or [])
        monkeypatch.setattr(cli, "_has_a_human", lambda: answers is not None)
        monkeypatch.setattr("builtins.input", lambda _prompt: queue.pop(0))
        code = cli.main(list(argv))
        assert not queue, f"questions never asked: {queue}"
        return code

    return run


@pytest.fixture
def watched(config: Config, cli_run):
    funds = FundsFile.load(config.paths.funds_file)
    for cnpj, ticker, name in WATCHED:
        scope = Scope(cnpj=cnpj, ticker=ticker, legal_name=name)
        scope.entities = [Entity(cnpj=cnpj, fundosnet_id=int(cnpj[:5]))]
        if cnpj == UMBRELLA:
            scope.entities.append(Entity(cnpj=ITS_CLASS, fundosnet_id=2, kind="class"))
        funds.add_scope(scope)
        funds.update_scope(scope)
    funds.save()
    return cli_run


def _tickers(config: Config) -> dict[str, str | None]:
    return {s.cnpj: s.ticker for s in FundsFile.load(config.paths.funds_file).scopes()}


class TestRmYesNeedsAnExactIdentifier:
    @pytest.mark.parametrize("query", ["KNRI11", "knri11", "12.005.956/0001-65", KNRI, "12005956"])
    def test_an_identifier_removes_that_fund_and_no_other(self, config, watched, query) -> None:
        assert watched("rm", query, "--yes") == 0
        assert set(_tickers(config)) == {FATN, UMBRELLA}

    @pytest.mark.parametrize(
        "query",
        ["corporativa", "12", "KNRI", "", " ", "nope", "renda", ITS_CLASS],
        ids=["name", "digits", "root", "empty", "blank", "none", "ambiguous", "class"],
    )
    def test_anything_else_is_refused_without_a_terminal(
        self, config, watched, query, capsys
    ) -> None:
        assert watched("rm", query, "--yes") == 2
        assert len(_tickers(config)) == 3
        captured = capsys.readouterr()
        assert captured.err.startswith("error: ")
        assert captured.out == ""

    def test_the_refusal_says_what_to_type(self, watched, capsys) -> None:
        watched("rm", "corporativa", "--yes")
        assert "use: rm FATN11 --yes" in capsys.readouterr().err

    def test_an_empty_query_does_not_take_the_only_fund(self, config, watched) -> None:
        for ticker in ("KNRI11", "FATN11"):
            assert watched("rm", ticker, "--yes") == 0
        assert watched("rm", "", "--yes") == 2
        assert len(_tickers(config)) == 1

    def test_part_of_a_name_is_confirmed_even_with_yes(self, config, watched) -> None:
        assert watched("rm", "corporativa", "--yes", answers=["n"]) == 0
        assert len(_tickers(config)) == 3
        assert watched("rm", "corporativa", "--yes", answers=["y"]) == 0
        assert FATN not in _tickers(config)

    def test_choosing_from_the_list_settles_it(self, config, watched) -> None:
        assert watched("rm", "renda", "--yes", answers=["9", "2"]) == 0
        assert FATN not in _tickers(config)

    def test_enter_cancels_with_a_clean_exit(self, config, watched) -> None:
        assert watched("rm", "renda", answers=[""]) == 0
        assert len(_tickers(config)) == 3


class TestTickerFollowsTheSameRule:
    def test_part_of_a_name_is_refused_without_a_terminal(self, config, watched) -> None:
        assert watched("ticker", "corporativa", "--set", "XXXX11") == 2
        assert _tickers(config)[FATN] == "FATN11"

    def test_part_of_a_name_is_confirmed_on_one(self, config, watched) -> None:
        assert watched("ticker", "corporativa", "--set", "XXXX11", answers=["y"]) == 0
        assert _tickers(config)[FATN] == "XXXX11"

    def test_set_and_clear_contradict_each_other(self, watched) -> None:
        with pytest.raises(SystemExit) as exit_info:
            watched("ticker", "KNRI11", "--set", "A", "--clear")
        assert exit_info.value.code == 2

    def test_two_funds_with_one_ticker_are_told_apart_by_cnpj(self, config, watched, capsys):
        assert watched("ticker", "FATN11", "--set", "KNRI11") == 0
        assert watched("rm", "KNRI11", "--yes") == 2
        assert "30.567.216/0001-02" in capsys.readouterr().err
        assert len(_tickers(config)) == 3


class TestListPutsTheIdentifierFirst:
    def test_an_exact_ticker_hides_the_partial_matches(self, watched, capsys) -> None:
        watched("list", "KNRI11")
        assert "1 fund(s)" in capsys.readouterr().out

    def test_part_of_a_name_still_lists_every_match(self, watched, capsys) -> None:
        watched("list", "renda")
        assert "2 fund(s)" in capsys.readouterr().out

    def test_a_class_cnpj_finds_its_fund(self, watched, capsys) -> None:
        watched("list", ITS_CLASS)
        assert "MULT11" in capsys.readouterr().out


class TestAdd:
    @pytest.mark.parametrize("query", ["12.005.956/0001-65", KNRI])
    @pytest.mark.parametrize("flag", [[], ["--cnpj"]])
    def test_a_cnpj_is_taken_with_or_without_punctuation(
        self, config, cli_run, query, flag
    ) -> None:
        assert cli_run("add", *flag, query, "--ticker", "KNRI11") == 0
        assert _tickers(config) == {query: "KNRI11"}

    def test_a_leading_zero_lost_on_the_way_is_restored(self, config, cli_run) -> None:
        assert cli_run("add", "8431747000106") == 0
        assert list(_tickers(config)) == ["08431747000106"]

    @pytest.mark.parametrize("query", ["123", "191", "12005956", "12.005.956/0001-66"])
    def test_an_impossible_cnpj_is_refused(self, config, cli_run, query) -> None:
        assert cli_run("add", query) == 2
        assert cli_run("add", "--cnpj", query) == 2
        assert _tickers(config) == {}

    def test_a_valid_cnpj_the_registry_lacks_is_only_warned_about(
        self, config, cli_run, capsys
    ) -> None:
        assert cli_run("add", "11.222.333/0001-81") == 0
        assert "warning:" in capsys.readouterr().err
        assert len(_tickers(config)) == 1

    def test_one_match_by_name_registers_directly(self, config, cli_run) -> None:
        assert cli_run("add", "kinea renda", answers=["KNRI11"]) == 0
        assert _tickers(config) == {KNRI: "KNRI11"}

    def test_several_matches_are_chosen_from(self, config, cli_run) -> None:
        assert cli_run("add", "renda", "--ticker", "FATN11", answers=["1"]) == 0
        assert _tickers(config) == {FATN: "FATN11"}

    def test_a_name_is_refused_without_a_terminal(self, config, cli_run, capsys) -> None:
        assert cli_run("add", "kinea renda") == 2
        assert "12.005.956/0001-65" in capsys.readouterr().err
        assert _tickers(config) == {}

    def test_a_long_list_says_how_much_it_leaves_out(self, cli_run, capsys) -> None:
        cli_run("add", "shopping")
        assert "matches 30 fund(s) or class(es); showing 25" in capsys.readouterr().err

    def test_a_ticker_gets_told_how_to_register(self, cli_run, capsys) -> None:
        assert cli_run("add", "knri11") == 2
        assert "--ticker KNRI11" in capsys.readouterr().err

    @pytest.mark.parametrize("argv", [[], [""], [KNRI, "--name", "x"], ["--cnpj", KNRI, "x"]])
    def test_the_fund_is_named_exactly_once(self, config, cli_run, argv) -> None:
        try:
            code = cli_run("add", *argv)
        except SystemExit as exc:
            code = exc.code
        assert code == 2
        assert _tickers(config) == {}


class TestRepeatingAddChangesOnlyWhatWasGiven:
    def test_a_ticker_left_out_is_kept(self, config, watched, capsys) -> None:
        assert watched("add", KNRI) == 0
        assert _tickers(config)[KNRI] == "KNRI11"
        assert "Already registered" in capsys.readouterr().out

    def test_a_mode_left_out_is_kept(self, config, watched) -> None:
        assert watched("add", KNRI, "--this-entity-only") == 0
        assert watched("add", KNRI, "--ticker", "ABCD11") == 0
        scope = FundsFile.load(config.paths.funds_file).scopes()[0]
        assert (scope.ticker, scope.mode) == ("ABCD11", ScopeMode.THIS_ENTITY_ONLY)

    def test_no_ticker_is_asked_for_a_fund_already_there(self, config, watched) -> None:
        assert watched("add", "kinea renda", answers=[]) == 0
        assert _tickers(config)[KNRI] == "KNRI11"


class TestTheCommandLineItself:
    @pytest.mark.parametrize(
        ("argv", "advice"),
        [
            (["add", "kinea", "renda"], 'add "kinea renda"'),
            (["add", "--name", "kinea", "renda", "imob"], 'add --name "kinea renda imob"'),
            (["rm", "kinea", "renda", "--yes"], 'rm "kinea renda"'),
            (["list", "kinea", "renda"], 'list "kinea renda"'),
            (["ticker", "kinea", "renda", "--clear"], 'ticker "kinea renda"'),
            (["run", "foo"], "unrecognized arguments: foo"),
            (["list", "--nope"], "unrecognized arguments: --nope"),
        ],
    )
    def test_leftover_words_come_with_advice(self, argv, advice, capsys) -> None:
        with pytest.raises(SystemExit) as exit_info:
            cli.main(argv)
        assert exit_info.value.code == 2
        assert advice in capsys.readouterr().err

    @pytest.mark.parametrize(("argv", "word"), [([], "Everyday:"), (["history"], "sync")])
    def test_a_missing_subcommand_prints_the_help(self, argv, word, capsys) -> None:
        assert cli.main(argv) == 2
        assert word in capsys.readouterr().err

    def test_every_command_is_in_the_grouped_help(self) -> None:
        sub = next(a for a in cli.build_parser()._subparsers._group_actions)
        assert set(sub.choices) == set(cli._COMMAND_HELP)


@pytest.mark.parametrize("text", ["08.431.747/0001-06", "08431747000106", " 8431747000106 "])
def test_every_spelling_of_a_cnpj_reads_the_same(text: str) -> None:
    assert parse_typed(text) == "08431747000106"
