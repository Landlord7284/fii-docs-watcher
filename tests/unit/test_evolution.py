"""The Informe Mensal evolution: ANEXO 39-I lines, one column per competence.

Built from real KNRI11 filings from 2023 and 2026, whose layouts differ, so the
legacy-line and unmapped-field rules are exercised on the drift that exists.
"""

from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from conftest import FIXTURES
from fii_docs_watcher.history import evolution, fmt, forms, parse, store
from fii_docs_watcher.history.cards import FundLabel
from fii_docs_watcher.history.kinds import FilingKind
from fii_docs_watcher.history.store import HistoryRepo

STRUCTURED = FIXTURES / "structured"
FUND = 21189
LABEL = FundLabel(ticker="KNRI11", description="KINEA RENDA", cnpj="12005956000165")


class _Row:
    """Just enough of a listing row for `upsert_listing`."""

    def __init__(self, document_id: int, reference: str, delivered: str) -> None:
        from datetime import date, datetime

        self.document_id = document_id
        self.version = 1
        self.fund_description = "KINEA RENDA"
        self.category = "Informes Periódicos"
        self.doc_type = "Informe Mensal Estruturado"
        self.species = ""
        self.reference_date = reference
        self.reference_date_format = "2"
        self.delivery_at = datetime.fromisoformat(f"{delivered}T10:00")
        self.delivery_date = date.fromisoformat(delivered)
        self.status = "Ativo com visualização"


@pytest.fixture
def repo(tmp_path: Path) -> HistoryRepo:
    repo = HistoryRepo(store.connect(tmp_path / "history.sqlite"))
    for document_id, reference, delivered in (
        (583318, "2023-12", "2024-01-15"),
        (1381803, "2026-10", "2026-11-13"),
    ):
        content = (STRUCTURED / f"{document_id}.xml").read_bytes()
        with store.transaction(repo.connection):
            repo.upsert_listing(
                _Row(document_id, reference, delivered),
                kind=FilingKind.MONTHLY,
                fundosnet_id=FUND,
                entity_cnpj="12005956000165",
            )
            filing = repo.get(document_id, 1)
            repo.store_content(filing, content, "sha")
            parse.apply(repo, repo.get(document_id, 1), content)
    return repo


def test_columns_are_competences_oldest_first(repo) -> None:
    grid = evolution.build(repo, FUND)
    assert [c.competence for c in grid.columns] == ["2023-12", "2026-10"]
    assert [c.document_id for c in grid.columns] == [583318, 1381803]


def test_values_print_as_the_form_does(repo) -> None:
    grid = evolution.build(repo, FUND)
    nav = grid.row("InformeMensal/Resumo/ValorPatrCotas")[1]
    assert evolution.show(forms.Fmt.NAV, nav) == "163,177960"
    fee = grid.row("InformeMensal/Resumo/DespesasTxAdministracao")[1]
    assert evolution.show(forms.Fmt.PCT, fee) == "0,0905%"
    assets = grid.row("InformeMensal/Resumo/Ativo")[1]
    assert evolution.show(forms.Fmt.MONEY, assets) == "5.044.065.551,18"


def test_nil_is_blank_and_absent_is_a_dash(repo) -> None:
    grid = evolution.build(repo, FUND)
    individuals = grid.row("InformeMensal/Cotistas/PessoaFisica")
    assert evolution.show(forms.Fmt.INT, individuals[0]) == "264.165"
    assert evolution.show(forms.Fmt.INT, individuals[1]) == ""  # xsi:nil in 2026
    # Notas Comerciais did not exist in the 2023 layout.
    commercial = grid.row("InformeMensal/InformacoesAtivo/TotalInvestido/NotasComerciais")
    assert evolution.show(forms.Fmt.MONEY, commercial[0]) == fmt.DASH


def test_a_legacy_line_appears_only_when_some_filing_has_it(repo) -> None:
    lines = [
        line.path
        for _, group in evolution._lines_for(evolution.build(repo, FUND))
        for line in group
    ]
    assert "InformeMensal/InformacoesAtivo/TotalInvestido/CedulasDebentures" in lines


def test_the_form_maps_every_field_of_both_layouts(repo) -> None:
    # A field no line maps would still be shown under its path; today there is none.
    assert evolution.build(repo, FUND).unmapped == []


def _long(repo) -> list[dict[str, str]]:
    content = evolution.render_long_csv(
        evolution.long_rows(evolution.build(repo, FUND), LABEL, "KNRI11")
    )
    assert content.startswith(b"\xef\xbb\xbf")
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")), delimiter=";")
    assert tuple(reader.fieldnames) == evolution.LONG_COLUMNS
    return list(reader)


def test_the_csv_is_one_long_row_per_competence_and_line(repo) -> None:
    rows = _long(repo)
    assert {r["competencia"] for r in rows} == {"2023-12-01", "2026-10-01"}
    october = {r["item"]: r for r in rows if r["competencia"] == "2026-10-01"}
    fee_payable = october["Taxa de administração a pagar"]
    assert (fee_payable["numero"], fee_payable["valor"], fee_payable["unidade"]) == (
        "13",
        "4166074,21",
        "R$",
    )
    fee = october[
        "Despesas com a taxa de administração em relação ao patrimônio líquido do mês (%)"
    ]
    assert (fee["valor"], fee["unidade"]) == ("0,0905", "%")
    assert october["Número de cotistas"]["valor"] == "311413"
    # Masked, so a spreadsheet never turns it into a number.
    assert october["CNPJ do Fundo/Classe"]["valor_texto"] == "12.005.956/0001-65"
    assert october["Ativo \u2013 R$"]["documento"] == "1381803"


def test_the_csv_omits_what_the_filing_left_empty(repo) -> None:
    october = {r["item"] for r in _long(repo) if r["competencia"] == "2026-10-01"}
    assert "Pessoa física" not in october  # xsi:nil in 2026
    december = {r["item"] for r in _long(repo) if r["competencia"] == "2023-12-01"}
    assert "Pessoa física" in december


def test_the_csv_keeps_the_form_order(repo) -> None:
    october = [r for r in _long(repo) if r["competencia"] == "2026-10-01"]
    orders = [int(r["ordem"]) for r in october]
    assert orders == sorted(orders)


def test_pdf_renders(repo) -> None:
    assert evolution.render_pdf(evolution.build(repo, FUND), LABEL).startswith(b"%PDF-")


@pytest.mark.parametrize(
    ("value", "digits", "text"),
    [(1234567.891, 2, "1.234.567,89"), (-645786.14, 2, "-645.786,14"), (0.5, 0, "0")],
)
def test_brazilian_numbers(value, digits, text) -> None:
    assert fmt.br(value, digits) == text


def test_dates() -> None:
    assert fmt.date_br("2026-12-14") == "14/12/2026"
    assert fmt.date_br("2026-10") == "10/2026"
    assert fmt.date_br("2026-11-13T11:13") == "13/11/2026"


def test_the_monthly_card_is_the_form_beside_the_previous_month(repo, monkeypatch) -> None:
    drawn: list[list[int]] = []
    real = evolution._form_pdf

    def spy(grid, indices, **kwargs):
        drawn.append(list(indices))
        return real(grid, indices, **kwargs)

    monkeypatch.setattr(evolution, "_form_pdf", spy)
    grid = evolution.build(repo, FUND)
    assert evolution.render_card(grid, LABEL, 1).startswith(b"%PDF-")
    # 2023-12 is not the month before 2026-10: a gap stays a gap.
    assert drawn == [[1]]


def test_the_evolution_pdf_shows_at_most_six_competences(repo, monkeypatch) -> None:
    drawn: list[list[int]] = []
    monkeypatch.setattr(evolution, "_form_pdf", lambda grid, indices, **_: drawn.append(indices))
    grid = evolution.build(repo, FUND)
    grid.columns = grid.columns * 4  # eight competences
    evolution.render_pdf(grid, LABEL)
    assert drawn == [[2, 3, 4, 5, 6, 7]]
