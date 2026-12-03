"""The Informe Trimestral: ANEXO 39-II fixed lines as a grid, positions as a snapshot.

Built from two real KNRI11 filings: the 4th quarter of 2023, whose F..M block
accumulates the semester, and the 3rd quarter of 2026, whose layout has
disposals and the per-property tenant lists.
"""

from __future__ import annotations

import csv
import io
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from conftest import FIXTURES
from fii_docs_watcher.history import evolution, forms, parse, quarterly, store
from fii_docs_watcher.history.cards import FundLabel
from fii_docs_watcher.history.kinds import FilingKind
from fii_docs_watcher.history.store import HistoryRepo

STRUCTURED = FIXTURES / "structured"
FUND = 21189
LABEL = FundLabel(ticker="KNRI11", description="KINEA RENDA", cnpj="12005956000165")
DRE = "InformeTrimestral/DemonstracoesContabilFinanc/"
DIS = "InformeTrimestral/DistrResultadoAcumulado/"


class _Row:
    def __init__(self, document_id: int, reference: str, delivered: str) -> None:
        self.document_id = document_id
        self.version = 1
        self.fund_description = "KINEA RENDA"
        self.category = "Informes Periódicos"
        self.doc_type = "Informe Trimestral Estruturado"
        self.species = ""
        self.reference_date = reference
        self.reference_date_format = "3"
        self.delivery_at = datetime.fromisoformat(f"{delivered}T10:00")
        self.delivery_date = date.fromisoformat(delivered)
        self.status = "Ativo com visualização"


@pytest.fixture
def repo(tmp_path: Path) -> HistoryRepo:
    repo = HistoryRepo(store.connect(tmp_path / "history.sqlite"))
    for document_id, reference, delivered in (
        (602253, "2023-12-29", "2024-02-28"),
        (1382704, "2026-09-30", "2026-11-13"),
    ):
        content = (STRUCTURED / f"{document_id}.xml").read_bytes()
        with store.transaction(repo.connection):
            repo.upsert_listing(
                _Row(document_id, reference, delivered),
                kind=FilingKind.QUARTERLY,
                fundosnet_id=FUND,
                entity_cnpj="12005956000165",
            )
            repo.store_content(repo.get(document_id, 1), content, "sha")
            parse.apply(repo, repo.get(document_id, 1), content)
    return repo


@pytest.fixture
def grid(repo) -> evolution.Grid:
    return evolution.build(repo, FUND, evolution.QUARTERLY)


def test_columns_are_quarters_keyed_on_the_closing_month(grid) -> None:
    # 2023's quarter closed on the 29th; the key is the month, not the date.
    assert [c.competence for c in grid.columns] == ["2023-12", "2026-09"]
    assert [evolution.QUARTERLY.period_label(c.competence) for c in grid.columns] == [
        "4T2023",
        "3T2026",
    ]


def test_every_form_line_is_in_both_layouts(grid) -> None:
    missing = [
        line.path
        for section in forms.QUARTERLY
        for line in section.lines
        if line.path and not grid.present(line.path)
    ]
    assert missing == []


def test_positions_are_not_reported_as_unmapped_fields(grid) -> None:
    assert grid.unmapped == []


def _long(grid) -> list[dict[str, str]]:
    content = evolution.render_long_csv(evolution.long_rows(grid, LABEL, "KNRI11"))
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")), delimiter=";")
    assert tuple(reader.fieldnames) == evolution.LONG_COLUMNS
    return list(reader)


def _value(rows, competence: str, path: str) -> dict[str, str]:
    (row,) = [r for r in rows if r["competencia"] == competence and r["campo_xml"] == path]
    return row


def test_the_csv_matches_the_rendered_form(grid) -> None:
    # Values as ANEXO 39-II renders KNRI11's 3rd quarter of 2026.
    rows = _long(grid)
    result = _value(rows, "2026-09-01", DRE + "ResultadoTrimestralLiquido@financeiro")
    assert (result["valor"], result["base"], result["numero"]) == (
        "96420060,5",
        "Financeiro",
        "E = A + B + C + D",
    )
    declared = _value(rows, "2026-09-01", DIS + "ResultadoLiquidoDeclarado")
    assert (declared["valor"], declared["unidade"]) == ("96,529", "%")
    ipca = _value(
        rows,
        "2026-09-01",
        "InformeTrimestral/InfoTipoAtivo/DireitosReaisImoveis/Imoveis/ImoveisRendaAcabados/"
        "DistrContratosIndexador/IPCA@percentReceitasFII",
    )
    assert (ipca["valor"], ipca["base"]) == ("58,6754", "% em relação às receitas do FII")
    assert _value(rows, "2026-09-01", "DadosGerais/Competencia")["valor_texto"] == "03/2026"


def test_the_csv_says_which_values_cover_the_semester(grid) -> None:
    rows = _long(grid)
    assert _value(rows, "2023-12-01", DIS + "ResultadoFinanLiqAcumulado")["periodo"] == "semestre"
    assert _value(rows, "2026-09-01", DIS + "ResultadoFinanLiqAcumulado")["periodo"] == "trimestre"
    # The statement is always the quarter's, whatever the quarter.
    assert (
        _value(rows, "2023-12-01", DRE + "ResultadoTrimestralLiquido@contabil")["periodo"]
        == "trimestre"
    )


def test_the_monthly_csv_gains_the_two_columns_empty(repo) -> None:
    content = evolution.render_long_csv(
        evolution.long_rows(evolution.build(repo, FUND), LABEL, "KNRI11")
    )
    assert content.decode("utf-8-sig").splitlines()[0].endswith(";campo_xml;base;periodo")


def test_no_change_is_shown_between_a_semester_and_a_quarter(grid) -> None:
    grid.columns[0].competence = "2026-06"  # pretend the history is consecutive
    distribution = next(s for s in forms.QUARTERLY if s.semiannual)
    statement = next(s for s in forms.QUARTERLY if s.columns and "Resultados" in s.title)
    f_line = distribution.lines[0]
    e_line = statement.lines[-1]
    assert evolution._section_values(grid, distribution, f_line, [0, 1], 0)[-1] == ""
    contabil, financeiro = evolution._section_values(grid, statement, e_line, [0, 1], 0)[-2:]
    assert contabil.endswith("%") and financeiro.endswith("%")


def test_the_card_draws_the_form_and_the_positions(repo, monkeypatch) -> None:
    from fii_docs_watcher.history import cards

    drawn: list[list[int]] = []
    real = evolution._form_pdf

    def spy(grid, indices, **kwargs):
        drawn.append(list(indices))
        assert kwargs["landscape"] is True
        assert kwargs["appendix"] is not None
        assert kwargs["compare"] is False
        return real(grid, indices, **kwargs)

    monkeypatch.setattr(evolution, "_form_pdf", spy)
    filing = repo.get(1382704, 1)
    assert cards.render(repo, filing, LABEL).startswith(b"%PDF-")
    assert drawn == [[1]]


def test_the_card_is_the_quarter_alone_even_when_the_one_before_is_stored(
    grid, monkeypatch
) -> None:
    # ANEXO 39-II shows one period; the series is the CSV's job.
    grid.columns[0].competence = "2026-06"  # the quarter before 3T2026 is now in the history
    drawn: list[tuple[list[int], bool]] = []
    real = evolution._form_pdf

    def spy(grid, indices, **kwargs):
        drawn.append((list(indices), kwargs["compare"]))
        return real(grid, indices, **kwargs)

    monkeypatch.setattr(evolution, "_form_pdf", spy)
    assert evolution.render_card(grid, LABEL, 1).startswith(b"%PDF-")
    assert drawn == [([1], False)]
    statement = next(s for s in forms.QUARTERLY if s.columns and "Resultados" in s.title)
    values = evolution._section_values(grid, statement, statement.lines[-1], [1], 0, compare=False)
    assert values == ["96.601.075,98", "96.420.060,50"]  # contábil, financeiro; no change


def test_the_snapshot_keeps_each_tenant_with_its_property() -> None:
    root = parse.parse_tree((STRUCTURED / "1382704.xml").read_bytes())
    tables = {title: (headers, rows) for title, headers, rows, _ in quarterly.snapshot(root)}
    headers, rows = tables["1.1.2.1.1 Relação de Imóveis para renda acabados"]
    assert len(rows) == 17
    botafogo = dict(
        zip(headers, next(r for r in rows if r[0] == "Botafogo Trade Center"), strict=True)
    )
    assert botafogo[quarterly.LABELS["Inquilinos"]].splitlines() == [
        "Serviços: 9,5532% / 0,1517%",
        "Indústria: 32,4448% / 0,5153%",
        "Comércio: 9,1007% / 0,1445%",
    ]
    assert botafogo["% de Vacância"] == "0,2000%"
    disposals = tables["2.2.2 Imóveis: alienações realizadas no trimestre"][1]
    assert disposals[0][0] == "Pib Sumaré"
    cri_headers, cri = tables[next(t for t in tables if t.startswith("1.2.2"))]
    assert cri[-1][0] == "Total"


def test_free_text_items_are_kept() -> None:
    root = parse.parse_tree((STRUCTURED / "1382704.xml").read_bytes())
    titles = [title for title, _ in quarterly.texts(root)]
    assert titles[0].startswith("1.1.2.1.4")


def test_retained_income_sums_the_parcels() -> None:
    xml = (
        b'<?xml version="1.0"?><DadosEconomicoFinanceiros><InformeTrimestral>'
        b"<DistrResultadoAcumulado><ParcelasRendimentosRetidos>"
        b'<Parcela valor="100.5"/><Parcela valor="20"/>'
        b"</ParcelasRendimentosRetidos></DistrResultadoAcumulado>"
        b"</InformeTrimestral></DadosEconomicoFinanceiros>"
    )
    filing = SimpleNamespace(document_id=1, version=1, fundosnet_id=1, reference_date="2026-06-30")
    (row,) = parse.quarterly_result(parse.parse_tree(xml), filing)
    assert row["retained_income"] == 120.5
    empty = xml.replace(b'<Parcela valor="100.5"/><Parcela valor="20"/>', b"")
    (row,) = parse.quarterly_result(parse.parse_tree(empty), filing)
    assert row["retained_income"] is None
