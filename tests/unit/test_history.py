"""Pipeline B's pure parts: parser, store, series, tickers and the inbox section.

Parser tests run on real KNRI11 filings from 2024 and 2026, because the layout
drifts between them and tolerating that drift is the parser's whole job.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from conftest import FIXTURES, write_funds_yaml
from fii_docs_watcher.clock import retention_window, today
from fii_docs_watcher.config import Config
from fii_docs_watcher.errors import WatcherError
from fii_docs_watcher.history import parse, series, store, tickers
from fii_docs_watcher.history.cards import FundLabel, card_filename
from fii_docs_watcher.history.kinds import FilingKind, kind_of
from fii_docs_watcher.history.store import Filing, HistoryRepo
from fii_docs_watcher.pipeline import inbox
from fii_docs_watcher.scope.yaml_store import FundsFile

STRUCTURED = FIXTURES / "structured"


def filing(document_id: int, kind: FilingKind, *, reference: str | None = None, **extra) -> Filing:
    values = {
        "document_id": document_id,
        "version": 1,
        "kind": kind,
        "fundosnet_id": 21189,
        "entity_cnpj": "12005956000165",
        "fund_description": "KINEA RENDA IMOBILIARIA FII",
        "category": "Informes Periódicos",
        "doc_type": "Informe Mensal Estruturado",
        "reference_date": reference,
        "reference_date_format": "2",
        "delivery_at": "2026-11-20T10:00",
        "delivery_date": "2026-11-20",
        "source_state": "active",
        "source_status_text": "Ativo com visualização",
        "superseded_by_id": None,
        "superseded_by_version": None,
        "fetched": True,
        "fetch_attempts": 0,
        "last_error": None,
        "parsed_version": None,
        "card_path": None,
    }
    values.update(extra)
    return Filing(**values)


def curated(document_id: int, kind: FilingKind, **extra) -> dict[str, list[dict]]:
    content = (STRUCTURED / f"{document_id}.xml").read_bytes()
    return parse.curate(parse.parse_tree(content), filing(document_id, kind, **extra))


class TestKinds:
    def test_the_type_is_matched_exactly_after_stripping(self) -> None:
        assert kind_of("Informe Mensal Estruturado ") is FilingKind.MONTHLY
        assert kind_of("Rendimentos e Amortizações") is FilingKind.DISTRIBUTION
        # A prefix is not a match: guessing a kind is how a filing gets misread.
        assert kind_of("Informe Mensal") is None
        assert kind_of("") is None and kind_of(None) is None


class TestParserAcrossTheLayoutDrift:
    def test_the_2026_monthly_reads_the_holder_total_from_an_attribute(self) -> None:
        row = curated(1381803, FilingKind.MONTHLY)["monthly"][0]
        assert row["competence"] == "2026-10"
        assert row["nav_per_unit"] == pytest.approx(163.18, abs=0.01)
        assert row["holders_total"] == 311413

    def test_a_nil_element_is_null_never_zero(self) -> None:
        # The per-class holder counts are xsi:nil in the 2026 layout.
        row = curated(1381803, FilingKind.MONTHLY)["monthly"][0]
        assert row["holders_individuals"] is None

    def test_the_2023_monthly_still_parses(self) -> None:
        row = curated(583318, FilingKind.MONTHLY)["monthly"][0]
        assert row["competence"] == "2023-12"
        assert row["net_equity"] and row["nav_per_unit"]

    @pytest.mark.parametrize("document_id", [593645, 1397433])
    def test_distributions_carry_the_ticker(self, document_id: int) -> None:
        rows = curated(document_id, FilingKind.DISTRIBUTION)["distributions"]
        assert rows and all(row["ticker"] == "KNRI11" for row in rows)
        assert all(row["amount"] for row in rows)

    def test_the_2026_distribution(self) -> None:
        row = curated(1397433, FilingKind.DISTRIBUTION)["distributions"][0]
        assert row["amount"] == pytest.approx(1.10)
        assert row["payment_date"] == "2026-12-14"

    @pytest.mark.parametrize("document_id", [602253, 1382704])
    def test_both_quarterly_layouts_yield_properties(self, document_id: int) -> None:
        tables = curated(document_id, FilingKind.QUARTERLY, reference="2026-09-30")
        assert tables["quarterly_properties"]
        assert tables["quarterly_result"]

    def test_the_2026_quarterly_counts(self) -> None:
        tables = curated(1382704, FilingKind.QUARTERLY, reference="2026-09-30")
        assert len(tables["quarterly_properties"]) == 17
        assert len(tables["quarterly_receivables"]) == 81

    @pytest.mark.parametrize("document_id", [742251, 1330417])
    def test_both_annual_layouts_parse(self, document_id: int) -> None:
        assert curated(document_id, FilingKind.ANNUAL, reference="2026-06-30")["annual"]

    def test_facts_keep_attributes(self) -> None:
        root = parse.parse_tree((STRUCTURED / "1381803.xml").read_bytes())
        paths = {path for path, *_ in parse.flatten(root)}
        assert any(path.endswith("Cotistas@total") for path in paths)


class TestParserRefusals:
    def test_an_html_body_is_not_a_filing(self) -> None:
        with pytest.raises(WatcherError):
            parse.parse_tree(b"<html><body>erro</body></html>")

    def test_an_unexpected_root_is_refused(self) -> None:
        with pytest.raises(WatcherError):
            parse.parse_tree(b"<?xml version='1.0'?><Outro/>")

    def test_entity_declarations_are_refused(self) -> None:
        hostile = (
            b'<?xml version="1.0"?><!DOCTYPE d [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
            b"<DadosEconomicoFinanceiros>&x;</DadosEconomicoFinanceiros>"
        )
        with pytest.raises(WatcherError):
            parse.parse_tree(hostile)


class TestStore:
    def test_connecting_twice_is_harmless(self, tmp_path: Path) -> None:
        path = tmp_path / "history.sqlite"
        store.connect(path).close()
        connection = store.connect(path)
        assert connection.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        connection.close()

    def test_a_newer_database_is_refused_not_rebuilt(self, tmp_path: Path) -> None:
        # Unlike the manifest, history cannot be re-derived cheaply: a build
        # that does not understand it must leave it alone.
        path = tmp_path / "history.sqlite"
        store.connect(path).close()
        raw = sqlite3.connect(path)
        raw.execute(f"PRAGMA user_version = {store.SCHEMA_VERSION + 1}")
        raw.close()
        with pytest.raises(RuntimeError, match="newer"):
            store.connect(path)
        assert path.exists()

    def test_every_migration_step_is_shipped(self) -> None:
        assert set(store.MIGRATIONS) == set(range(2, store.SCHEMA_VERSION + 1))

    @pytest.mark.parametrize(
        ("text", "state"),
        [
            ("Ativo com visualização", "active"),
            ("Inativo com visualização", "inactive"),
            ("Cancelado com visualização", "cancelled"),
            # A reworded status must never hide a filing.
            ("Something new", "active"),
            (None, "active"),
        ],
    )
    def test_source_state(self, text, state) -> None:
        assert store.source_state_of(text) == state


class TestSeries:
    def test_shift_month_crosses_years(self) -> None:
        assert series.shift_month("2026-01", -1) == "2025-12"
        assert series.shift_month("2026-10-31", -12) == "2025-10"
        assert series.shift_month(None, 1) is None

    def test_trailing_sum_counts_calendar_months(self) -> None:
        rows = [
            {"base_date": f"2026-{m:02d}-28", "amount": 1.0, "kind": "Rendimento"}
            for m in range(1, 13)
        ] + [{"base_date": "2025-12-30", "amount": 9.0, "kind": "Rendimento"}]
        assert series.trailing_sum(rows, until="2026-12-01") == pytest.approx(12.0)


class TestCards:
    def test_the_card_name_mirrors_the_document_name(self) -> None:
        label = FundLabel(ticker="KNRI11", description="KINEA", cnpj="12005956000165")
        name = card_filename(filing(1397433, FilingKind.DISTRIBUTION), label)
        assert name == "KNRI11_Rendimentos_1397433_V01.ficha.pdf"
        assert name.endswith(inbox.CARD_SUFFIX)


class TestTickers:
    def _repo_with_notice(self, config: Config) -> HistoryRepo:
        repo = HistoryRepo(store.connect(config.paths.history_file))
        notice = filing(1397433, FilingKind.DISTRIBUTION)
        rows = curated(1397433, FilingKind.DISTRIBUTION)["distributions"]
        with store.transaction(repo.connection):
            repo.insert_curated("distributions", rows)
        assert tickers.observed_ticker(repo, notice.fundosnet_id) == "KNRI11"
        return repo

    def test_an_empty_ticker_is_filled(self, config: Config) -> None:
        write_funds_yaml(config.paths.funds_file, "12005956000165", 21189)
        repo = self._repo_with_notice(config)
        funds_file = FundsFile.load(config.paths.funds_file)
        report = tickers.reconcile(repo, config, funds_file, funds_file.scopes())
        assert report.filled
        assert FundsFile.load(config.paths.funds_file).scopes()[0].ticker == "KNRI11"

    def test_a_human_ticker_is_never_replaced(self, config: Config) -> None:
        write_funds_yaml(config.paths.funds_file, "12005956000165", 21189, ticker="KNRI12")
        before = config.paths.funds_file.read_bytes()
        repo = self._repo_with_notice(config)
        funds_file = FundsFile.load(config.paths.funds_file)
        report = tickers.reconcile(repo, config, funds_file, funds_file.scopes())
        assert report.conflicts and not report.filled
        assert config.paths.funds_file.read_bytes() == before


class TestInboxCardsSection:
    def test_cards_are_listed_by_name(self, tmp_path: Path) -> None:
        window = retention_window(7)
        card = tmp_path / "2026-11-30" / "KNRI11_Rendimentos_1397433_V01.ficha.pdf"
        text = inbox.render([], for_date=today(), window=window, cards=[card])
        assert "Structured filings (1)" in text
        assert card.name in text
        assert "Nothing new arrived today." not in text

    def test_no_section_without_cards(self) -> None:
        text = inbox.render([], for_date=today(), window=retention_window(7))
        assert "Structured filings" not in text


def test_funds_yaml_history_months_round_trips(config: Config) -> None:
    write_funds_yaml(config.paths.funds_file, "12005956000165", 21189)
    data = json.loads(config.paths.funds_file.read_text(encoding="utf-8"))
    data["scopes"][0]["history_months"] = 5
    config.paths.funds_file.write_text(json.dumps(data), encoding="utf-8")
    assert FundsFile.load(config.paths.funds_file).scopes()[0].history_months == 5


def test_window_is_relative_to_today() -> None:
    from fii_docs_watcher.history.sync import months_before

    assert months_before(today(), 0) == today()
    assert months_before(today(), 1) < today() - timedelta(days=27)


class TestDownloadProgress:
    """The download phase reports progress, throttled, with an estimate."""

    @staticmethod
    def _progress(total: int, ticks: list[float]):
        from fii_docs_watcher.history.sync import _Progress

        clock = iter(ticks)
        return _Progress(total, interval=30.0, clock=lambda: next(clock))

    def test_reports_are_throttled_and_carry_an_eta(self, caplog) -> None:
        from fii_docs_watcher.history.sync import SyncReport

        report = SyncReport()
        # start, then completions at 10s, 40s, 50s, 80s.
        progress = self._progress(10, [0.0, 10.0, 40.0, 50.0, 80.0])
        with caplog.at_level("INFO", logger="fii_docs_watcher.history.sync"):
            for _ in range(4):
                progress.advance(report)
        records = [r for r in caplog.records if r.getMessage() == "downloading structured filings"]
        assert [r.done for r in records] == ["2/10", "4/10"]
        # 80s for 4 filings -> 20s each -> 6 left is 2m.
        assert records[-1].elapsed == "1m"
        assert records[-1].eta == "2m"

    def test_the_last_filing_is_left_to_the_summary(self, caplog) -> None:
        from fii_docs_watcher.history.sync import SyncReport

        progress = self._progress(1, [0.0, 100.0])
        with caplog.at_level("INFO", logger="fii_docs_watcher.history.sync"):
            progress.advance(SyncReport())
        assert not [r for r in caplog.records if r.getMessage() == "downloading structured filings"]

    @pytest.mark.parametrize(
        ("seconds", "text"), [(0.4, "0s"), (45, "45s"), (90, "2m"), (3900, "1h05m")]
    )
    def test_durations_are_coarse(self, seconds: float, text: str) -> None:
        from fii_docs_watcher.history.sync import _duration

        assert _duration(seconds) == text
