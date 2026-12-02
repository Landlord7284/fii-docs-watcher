"""Pipeline B end to end, against the in-process fake of Fundos.NET.

The payloads are real KNRI11 filings (tests/fixtures/structured), so these
tests exercise the real parser on real layouts, not a hand-written miniature.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from conftest import FIXTURES, FakeFnet, make_row, write_funds_yaml
from fii_docs_watcher.clock import retention_window, to_dir_name, today
from fii_docs_watcher.config import Config, HistoryConfig
from fii_docs_watcher.fnet.client import FnetClient
from fii_docs_watcher.history import cards, job, reports, series, store, sync, tickers
from fii_docs_watcher.manifest.db import connect
from fii_docs_watcher.manifest.repo import ManifestRepo
from fii_docs_watcher.pipeline import purge
from fii_docs_watcher.run import prepare_roots
from fii_docs_watcher.scope.yaml_store import FundsFile

CNPJ = "12005956000165"
FUND_ID = 21189
KNRI = "KINEA RENDA IMOBILIÁRIA FUNDO DE INVESTIMENTO IMOBILIÁRIO"
STRUCTURED = FIXTURES / "structured"

DISTRIBUTION = {
    "category": "Aviso aos Cotistas - Estruturado",
    "doc_type": "Rendimentos e Amortizações",
}
MONTHLY = {"category": "Informes Periódicos", "doc_type": "Informe Mensal Estruturado "}
QUARTERLY = {"category": "Informes Periódicos", "doc_type": "Informe Trimestral Estruturado "}


def structured_row(
    document_id: int,
    kind: dict,
    *,
    delivery: date,
    reference: str,
    ref_format: str,
    version: int = 1,
    status: str = "Ativo com visualização",
) -> dict:
    row = make_row(
        document_id,
        delivery=delivery,
        version=version,
        fund=KNRI,
        reference=reference,
        status=status,
        **kind,
    )
    row["formatoDataReferencia"] = ref_format
    return row


def payload(fixture: int) -> bytes:
    return (STRUCTURED / f"{fixture}.xml").read_bytes()


def publish(fake: FakeFnet, row: dict, fixture: int) -> None:
    fake.add_documents(FUND_ID, [row])
    fake.payloads[row["id"]] = payload(fixture)


def set_status(fake: FakeFnet, document_id: int, status: str) -> None:
    for row in fake.documents[FUND_ID]:
        if row["id"] == document_id:
            row["descricaoStatus"] = status


@pytest.fixture
def env(config: Config, fake_fnet: FakeFnet):
    # Five months, never more: the depth the user set for development runs.
    config = replace(config, history=HistoryConfig(months=5, revalidate_months=2))
    prepare_roots(config)
    write_funds_yaml(config.paths.funds_file, CNPJ, FUND_ID)
    connection = store.connect(config.paths.history_file)
    repo = store.HistoryRepo(connection)
    client = FnetClient(config.source, transport=fake_fnet.transport)
    try:
        yield config, fake_fnet, repo, client
    finally:
        client.close()
        connection.close()


def full_sync(config, repo, client, **kwargs):
    """What `history sync` does, with the fake client instead of a real one."""
    funds_file = FundsFile.load(config.paths.funds_file)
    scopes = funds_file.scopes()
    report = sync.run(client, repo, config, scopes, **kwargs)
    ticker_report = tickers.reconcile(repo, config, funds_file, scopes)
    window = retention_window(config.retention.days)
    labels = {fid: label for fid, label, _ in reports.report_targets(scopes)}
    written = cards.write_for(repo, config, report.stored, labels, window)
    removed = cards.retire(repo, config, report.retired_identities)
    result = reports.write_all(repo, config, reports.report_targets(scopes))
    return report, ticker_report, written, removed, result


def downloads(fake: FakeFnet) -> list[str]:
    return [entry for entry in fake.request_log if entry.startswith("downloadDocumento")]


def seed_three(fake: FakeFnet) -> None:
    publish(
        fake,
        structured_row(
            1397433, DISTRIBUTION, delivery=today() - timedelta(days=1),
            reference="28/11/2026", ref_format="3",
        ),
        1397433,
    )
    publish(
        fake,
        structured_row(
            1381803, MONTHLY, delivery=today() - timedelta(days=20),
            reference="10/2026", ref_format="2",
        ),
        1381803,
    )
    publish(
        fake,
        structured_row(
            1382704, QUARTERLY, delivery=today() - timedelta(days=40),
            reference="30/09/2026", ref_format="3",
        ),
        1382704,
    )


class TestSync:
    def test_first_sync_stores_parses_and_presents(self, env) -> None:
        config, fake, repo, client = env
        seed_three(fake)
        # A filing beyond the five-month depth is never asked for.
        publish(
            fake,
            structured_row(
                583318, MONTHLY, delivery=today() - timedelta(days=400),
                reference="12/2023", ref_format="2",
            ),
            583318,
        )
        # Something Pipeline B does not handle is ignored, not downloaded.
        fake.add_documents(FUND_ID, [make_row(5555, delivery=today(), fund=KNRI,
                                              doc_type="Relatório Gerencial")])

        report, ticker_report, written, _, result = full_sync(config, repo, client)

        assert report.downloaded == 3
        assert report.pending == 0
        assert len(downloads(fake)) == 3

        months = series.monthly(repo, FUND_ID)
        assert [m["competence"] for m in months] == ["2026-10"]
        assert months[0]["nav_per_unit"] == pytest.approx(163.18, abs=0.01)
        # The holder total moved into an attribute in the 2026 layout.
        assert months[0]["holders_total"] == 311413

        paid = series.distributions(repo, FUND_ID)
        assert paid[-1]["amount"] == pytest.approx(1.10)
        assert paid[-1]["ticker"] == "KNRI11"

        # The ticker is learned from the distribution notice and written back.
        assert ticker_report.filled
        assert FundsFile.load(config.paths.funds_file).scopes()[0].ticker == "KNRI11"

        # Only the filing delivered inside the seven-day window gets a card,
        # and its name carries the learned ticker.
        assert written == 1
        day = config.paths.documents_root / to_dir_name(today() - timedelta(days=1))
        card = day / "KNRI11_Rendimentos_1397433_V01.ficha.pdf"
        assert card.read_bytes().startswith(b"%PDF-")
        outside = config.paths.documents_root / to_dir_name(today() - timedelta(days=20))
        assert not outside.exists()

        evolution = config.paths.reports_dir / "KNRI11" / "KNRI11_Informe-Mensal_evolutivo"
        assert evolution.with_suffix(".pdf").read_bytes().startswith(b"%PDF-")
        # One CSV for every monitored fund, at the reports root.
        aggregate = config.paths.reports_dir / reports.MONTHLY_CSV
        lines = aggregate.read_text(encoding="utf-8-sig").splitlines()
        assert lines[0].startswith("ativo;ticker;cnpj;fundo;competencia")
        assert any(line.startswith("KNRI11;KNRI11;12.005.956/0001-65;") for line in lines[1:])
        assert not evolution.with_suffix(".csv").exists()
        assert result.written

    def test_a_second_sync_downloads_nothing(self, env) -> None:
        config, fake, repo, client = env
        seed_three(fake)
        full_sync(config, repo, client)
        before = len(downloads(fake))

        report, *_ = full_sync(config, repo, client)

        assert report.downloaded == 0 and report.new == 0
        assert len(downloads(fake)) == before

    def test_a_capped_sync_takes_the_newest_first_and_the_next_resumes(self, env) -> None:
        config, fake, repo, client = env
        seed_three(fake)

        first, *_ = full_sync(config, repo, client, max_downloads=1)
        assert first.capped and first.downloaded == 1 and first.pending == 2
        assert "id=1397433" in downloads(fake)[0]

        second, *_ = full_sync(config, repo, client)
        assert second.downloaded == 2 and second.pending == 0
        assert len(downloads(fake)) == 3

    def test_a_failed_download_is_retried_next_sync(self, env) -> None:
        config, fake, repo, client = env
        seed_three(fake)
        fake.fail_downloads.add(1381803)

        first, *_ = full_sync(config, repo, client)
        assert first.download_failed == 1 and first.pending == 1

        fake.fail_downloads.clear()
        second, *_ = full_sync(config, repo, client)
        assert second.downloaded == 1 and second.pending == 0

    def test_widening_the_depth_backfills_the_older_span(self, env) -> None:
        config, fake, repo, client = env
        seed_three(fake)
        publish(
            fake,
            structured_row(
                583318, MONTHLY, delivery=today() - timedelta(days=200),
                reference="12/2023", ref_format="2",
            ),
            583318,
        )
        full_sync(config, repo, client)
        assert repo.get(583318, 1) is None

        wider = replace(config, history=HistoryConfig(months=12, revalidate_months=2))
        report, *_ = full_sync(wider, repo, client)

        assert report.downloaded == 1
        assert repo.get(583318, 1).fetched
        # Settled: the depth is now claimed, so the next sync only revalidates.
        assert sync._window(repo, FundsFile.load(config.paths.funds_file).scopes()[0].entities[0],
                            12, wider)[2] is False


class TestRefilings:
    def test_a_refiling_replaces_the_original_everywhere(self, env) -> None:
        config, fake, repo, client = env
        original = structured_row(
            9001, MONTHLY, delivery=today() - timedelta(days=3),
            reference="10/2026", ref_format="2",
        )
        publish(fake, original, 1381803)
        full_sync(config, repo, client)
        old_card = repo.get(9001, 1).card_path
        assert old_card and (config.paths.documents_root / old_card).exists()

        # The measured shape: the source marks v1 Inativo and lists a new id at
        # versao 2 for the same competence.
        set_status(fake, 9001, "Inativo com visualização")
        publish(
            fake,
            structured_row(
                9002, MONTHLY, delivery=today() - timedelta(days=1),
                reference="10/2026", ref_format="2", version=2,
            ),
            1381803,
        )
        report, _, written, removed, _ = full_sync(config, repo, client)

        assert report.retired == 1 and report.downloaded == 1
        assert {row["document_id"] for row in series.monthly(repo, FUND_ID)} == {9002}
        assert repo.get(9001, 1).superseded_by_id == 9002
        assert removed == 1 and written == 1
        assert not (config.paths.documents_root / old_card).exists()
        # The raw XML of what was filed is kept for audit.
        assert repo.raw_xml(9001, 1) is not None

    def test_a_withdrawn_filing_leaves_the_series(self, env) -> None:
        config, fake, repo, client = env
        seed_three(fake)
        full_sync(config, repo, client)
        assert series.monthly(repo, FUND_ID)

        set_status(fake, 1381803, "Cancelado com visualização")
        report, *_ = full_sync(config, repo, client)

        assert report.retired == 1
        assert series.monthly(repo, FUND_ID) == []

    def test_an_unfetched_inactive_filing_is_never_downloaded(self, env) -> None:
        config, fake, repo, client = env
        publish(
            fake,
            structured_row(
                9001, MONTHLY, delivery=today() - timedelta(days=3),
                reference="10/2026", ref_format="2", status="Inativo com visualização",
            ),
            1381803,
        )
        report, *_ = full_sync(config, repo, client)
        assert report.downloaded == 0 and downloads(fake) == []


class TestBoundaries:
    def test_purge_never_touches_the_reports(self, env) -> None:
        config, fake, repo, client = env
        seed_three(fake)
        full_sync(config, repo, client)
        connection = connect(config.paths.manifest_file)
        try:
            purge.run(ManifestRepo(connection), config, retention_window(config.retention.days))
        finally:
            connection.close()
        report = config.paths.reports_dir / "KNRI11" / "KNRI11_Informe-Mensal_evolutivo.pdf"
        assert report.exists()

    def test_job_takes_its_own_lock_not_the_runs(self, config: Config) -> None:
        from fii_docs_watcher.lock import ProcessLock

        prepare_roots(config)
        write_funds_yaml(config.paths.funds_file, CNPJ, FUND_ID)
        # Pipeline A holding its lock must not block a report.
        with ProcessLock(config.paths.lock_file):
            report = job.execute_report(config)
        assert report.exit_code == 0
