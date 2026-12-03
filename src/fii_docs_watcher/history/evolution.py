"""A regulatory form as a grid: one column per period, one row per form line.

Two forms use it: ANEXO 39-I (Informe Mensal, `MONTHLY`) and the fixed lines
of ANEXO 39-II (Informe Trimestral, `QUARTERLY`). Read straight from `facts`,
never from the curated tables: the forms have far more lines than the curated
tables keep, and the point is the granularity they give up. The curated table
still decides *which* filing stands for a period -- the live one, the
re-filing over the original -- so the two can never disagree about that.

Outputs of one grid:

- the card: a period beside the one before it, in the form's layout;
- for the monthly only, a landscape evolution PDF with the latest six
  competences (longer periods are the CSV's job);
- one long CSV row per fund, period and line, `;`-separated with a decimal
  comma and a BOM, so a Brazilian spreadsheet opens it as numbers.

A blank cell means the filing left the field empty (as the form shows it); an
em dash means the field did not exist in that filing's layout at all. A value
no form line maps still appears, under its XML path, at the end.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import batched

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from ..clock import timestamp
from . import fmt, forms, series
from .cards import FundLabel, pdf_text
from .forms import Fmt, Line, Section
from .kinds import FilingKind
from .store import HistoryRepo

BLOCK = 6

Cell = tuple[str | None, float | None]


@dataclass
class Column:
    competence: str  # yyyy-mm: the month the period closes
    document_id: int
    version: int
    delivery_date: str


Picker = Callable[[HistoryRepo, int], list[tuple[str, int, int]]]


def _monthly_periods(repo: HistoryRepo, fundosnet_id: int) -> list[tuple[str, int, int]]:
    return [
        (r["competence"], r["document_id"], r["version"])
        for r in series.monthly(repo, fundosnet_id)
    ]


def _quarterly_periods(repo: HistoryRepo, fundosnet_id: int) -> list[tuple[str, int, int]]:
    # Keyed on the closing month: one fund files 2023-12-29, the next quarter
    # ends on the 31st. Two live filings for one month keep the later one.
    chosen: dict[str, tuple[int, int]] = {}
    for row in series.quarterly_results(repo, fundosnet_id):
        month = (row["reference_date"] or "")[:7]
        if len(month) == 7 and (row["version"], row["document_id"]) > chosen.get(month, (-1, -1)):
            chosen[month] = (row["version"], row["document_id"])
    return [
        (month, document_id, version) for month, (version, document_id) in sorted(chosen.items())
    ]


@dataclass(frozen=True)
class FormSpec:
    kind: FilingKind
    title: str  # "Informe Mensal"
    header: tuple[Line, ...]
    sections: tuple[Section, ...]
    body: str  # where unmapped values are looked for
    step: int  # months from one period to the next
    periods: Picker
    variation_header: str
    source: str  # the filing named in a PDF's footnote
    # Paths that are not a series (position lists, free text): never "unmapped".
    positions: tuple[str, ...] = ()
    # The monthly header ends with the competence; the quarterly form has its
    # own lines for it.
    competence_pair: bool = True
    card_landscape: bool = False
    # The monthly card sets the month beside the one before; the quarterly card
    # is the filing alone, as ANEXO 39-II shows it. Its series is the CSV.
    card_compares: bool = True

    def period_label(self, competence: str) -> str:
        if self.step == 3 and len(competence) == 7:
            return f"{(int(competence[5:7]) + 2) // 3}T{competence[:4]}"
        return fmt.date_br(competence)


MONTHLY = FormSpec(
    kind=FilingKind.MONTHLY,
    title="Informe Mensal",
    header=forms.MONTHLY_HEADER,
    sections=forms.MONTHLY,
    body=forms.MONTHLY_BODY,
    step=1,
    periods=_monthly_periods,
    variation_header="Var. m/m (%)",
    source="Informe Mensal Estruturado",
)

QUARTERLY = FormSpec(
    kind=FilingKind.QUARTERLY,
    title="Informe Trimestral",
    header=forms.QUARTERLY_HEADER,
    sections=forms.QUARTERLY,
    body=forms.QUARTERLY_BODY,
    step=3,
    periods=_quarterly_periods,
    variation_header="Var. t/t (%)",
    source="Informe Trimestral Estruturado",
    positions=forms.QUARTERLY_POSITIONS,
    competence_pair=False,
    card_landscape=True,
    card_compares=False,
)


@dataclass
class Grid:
    spec: FormSpec = MONTHLY
    columns: list[Column] = field(default_factory=list)
    # path -> one entry per column; None when the path is absent from that filing
    cells: dict[str, list[Cell | None]] = field(default_factory=dict)
    unmapped: list[str] = field(default_factory=list)

    def row(self, path: str | None) -> list[Cell | None]:
        if path is None:
            return [None] * len(self.columns)
        return self.cells.get(path, [None] * len(self.columns))

    def present(self, path: str | None) -> bool:
        return any(cell is not None for cell in self.row(path))

    def index_of(self, competence: str | None) -> int | None:
        for index, column in enumerate(self.columns):
            if column.competence == competence:
                return index
        return None

    def previous(self, index: int) -> int | None:
        """The period immediately before, or None when the history has a gap."""
        return self.index_of(series.shift_month(self.columns[index].competence, -self.spec.step))


def build(repo: HistoryRepo, fundosnet_id: int, spec: FormSpec = MONTHLY) -> Grid:
    grid = Grid(spec=spec)
    per_column: list[dict[str, Cell]] = []
    for competence, document_id, version in spec.periods(repo, fundosnet_id):
        stored = repo.get(document_id, version)
        grid.columns.append(
            Column(
                competence=competence,
                document_id=document_id,
                version=version,
                delivery_date=stored.delivery_date if stored else "",
            )
        )
        facts: dict[str, Cell] = {}
        for fact in repo.facts(document_id, version):
            if fact["ordinal"] == 0:
                facts[fact["path"]] = (fact["value_text"], fact["value_num"])
        per_column.append(facts)

    paths = {path for facts in per_column for path in facts}
    for path in paths:
        grid.cells[path] = [facts.get(path) for facts in per_column]

    mapped = forms.mapped_paths(spec.sections, spec.header)
    grid.unmapped = sorted(
        path
        for path in paths
        if path.startswith(spec.body)
        and path not in mapped
        and not any(marker in path for marker in spec.positions)
    )
    return grid


def periodo(grid: Grid, section: Section | None, index: int) -> str:
    """What period a value covers: `mês`, `trimestre`, or `semestre`.

    The distribution block (F..M) of the 2nd and 4th quarters accumulates the
    semester; everything else in the quarterly covers the quarter.
    """
    if grid.spec.step == 1:
        return "mês"
    month = grid.columns[index].competence[5:7]
    if section is not None and section.semiannual and month in {"06", "12"}:
        return "semestre"
    return "trimestre"


# ---------------------------------------------------------------- formatting


def show(kind: Fmt, cell: Cell | None) -> str:
    """A cell as the form prints it."""
    if cell is None:
        return fmt.DASH
    text, number = cell
    if text is None:
        return ""
    if kind is Fmt.TEXT:
        return text
    if kind is Fmt.DATE:
        return fmt.date_br(text)
    if kind is Fmt.BOOL:
        return fmt.yes_no(text)
    if number is None:
        return text
    if kind is Fmt.PCT:
        return fmt.pct(number, digits=4)
    if kind is Fmt.INT:
        return fmt.integer(number)
    if kind is Fmt.NAV:
        return fmt.br(number, 6)
    if kind is Fmt.UNITS:
        return fmt.br(number, 4)
    return fmt.br(number, 2)


def raw(kind: Fmt, cell: Cell | None) -> str:
    """A cell for the CSV: full precision, decimal comma, no thousands separator."""
    if cell is None or cell[0] is None:
        return ""
    text, number = cell
    if kind is Fmt.DATE:
        return fmt.date_br(text)
    if kind is Fmt.BOOL:
        return fmt.yes_no(text)
    if number is None or kind is Fmt.TEXT:
        return text
    if kind is Fmt.PCT:
        # Percent, as the form states it: 0.000905 -> 0,0905
        return f"{number * 100:.10f}".rstrip("0").rstrip(".").replace(".", ",")
    return text.strip().replace(".", ",")


def variation(kind: Fmt, current: Cell | None, previous: Cell | None) -> str:
    now = current[1] if current else None
    before = previous[1] if previous else None
    if now is None or before is None:
        return ""
    if kind is Fmt.PCT:
        return fmt.pp(now - before, digits=4)
    if kind in {Fmt.MONEY, Fmt.UNITS, Fmt.NAV, Fmt.INT}:
        return fmt.change(now, before) if before else ""
    return ""


def _flags(grid: Grid, index: int, prefix: str, names: dict[str, str]) -> str:
    chosen = [
        label
        for tag, label in names.items()
        if (cell := grid.row(prefix + tag)[index]) and (cell[0] or "").lower() == "true"
    ]
    return ", ".join(chosen)


def header_pairs(grid: Grid, index: int) -> list[tuple[str, str]]:
    """The identification block of one competence, label and value."""
    pairs = []
    for line in grid.spec.header:
        cell = grid.row(line.path)[index]
        if line.legacy and cell is None:
            continue
        value = show(line.fmt, cell) if cell is not None else ""
        if line.label.startswith("CNPJ"):
            value = fmt.cnpj(cell[0] if cell else None)
        pairs.append((line.label, value))
    g = "DadosGerais/"
    pairs.append(
        (
            "Mercado de negociação das cotas",
            _flags(grid, index, g + "MercadoNegociacao/", forms.MARKET_FLAGS),
        )
    )
    pairs.append(
        (
            "Entidade administradora de mercado organizado",
            _flags(grid, index, g + "EntidadeAdministradora/", forms.ADMIN_ENTITY_FLAGS),
        )
    )
    address = [
        (grid.row(g + tag)[index] or (None, None))[0]
        for tag in ("Logradouro", "Numero", "Complemento", "Bairro", "Cidade", "Estado", "CEP")
    ]
    pairs.append(("Endereço", ", ".join(part for part in address if part)))
    phones = [(grid.row(g + f"Telefone{n}")[index] or (None, None))[0] for n in (1, 2, 3)]
    pairs.append(("Telefones", " / ".join(p for p in phones if p)))
    if grid.spec.competence_pair:
        pairs.append(("Competência", fmt.date_br(grid.columns[index].competence)))
    return pairs


def _lines_for(grid: Grid) -> list[tuple[Section, list[Line]]]:
    """The form's sections with legacy lines kept only where some filing had them."""
    sections = [
        (section, [ln for ln in section.lines if not ln.legacy or grid.present(ln.path)])
        for section in grid.spec.sections
    ]
    if grid.unmapped:
        lines = tuple(Line("", path, path, Fmt.MONEY, level=1) for path in grid.unmapped)
        sections.append((Section("Campos sem linha no formulário atual", lines), list(lines)))
    return sections


# ----------------------------------------------------------------------- CSV
#
# One long table for every monitored fund: a row per fund, competence and
# reported line. Long because it is the shape a spreadsheet query works with
# -- filter by fund, pivot by competence, chart any line -- and one file
# because a query segregating by fund is easier to keep than one file per
# fund. It is rewritten whole from the history on every run, never appended,
# so a re-filing replaces the original's rows instead of sitting beside them.
#
# Lines the filing left empty are omitted (a pivot shows them as blanks
# anyway); `valor` is numeric with a decimal comma and percentages in percent,
# `valor_texto` carries dates (ISO), text and yes/no. Every date is ISO so a
# query reads it as a date whatever the machine's locale.

LONG_COLUMNS = (
    "ativo",
    "ticker",
    "cnpj",
    "fundo",
    "competencia",
    "documento",
    "versao",
    "entregue_em",
    "ordem",
    "secao",
    "numero",
    "item",
    "unidade",
    "valor",
    "valor_texto",
    "campo_xml",
    # Appended, so a query written against the earlier columns keeps working.
    "base",
    "periodo",
)

UNITS = {
    Fmt.MONEY: "R$",
    Fmt.UNITS: "cotas",
    Fmt.NAV: "R$/cota",
    Fmt.PCT: "%",
    Fmt.INT: "cotistas",
    Fmt.DATE: "data",
    Fmt.TEXT: "texto",
    Fmt.BOOL: "sim/não",
}

_NUMERIC = {Fmt.MONEY, Fmt.UNITS, Fmt.NAV, Fmt.PCT, Fmt.INT}


def _ordered_lines(grid: Grid) -> list[tuple[Section | None, str, Line]]:
    lines: list[tuple[Section | None, str, Line]] = [
        (None, "Identificação", line) for line in grid.spec.header
    ]
    for section, group in _lines_for(grid):
        lines.extend((section, section.title, line) for line in group)
    return lines


def _reads(section: Section | None, line: Line) -> list[tuple[str, str]]:
    """`(path, base)` for each value a line carries: one, or one per column."""
    if line.path is None:
        return []
    if section is None or not section.columns:
        return [(line.path, "")]
    return [(line.path + column.suffix, column.long) for column in section.columns]


def long_rows(grid: Grid, label: FundLabel, name: str) -> list[list[str]]:
    rows = []
    lines = _ordered_lines(grid)
    for index, column in enumerate(grid.columns):
        for order, (section, title, line) in enumerate(lines, start=1):
            for path, base in _reads(section, line):
                cell = grid.row(path)[index]
                if cell is None or cell[0] is None:
                    continue
                text, number = cell
                value = value_text = ""
                if line.fmt in _NUMERIC and number is not None:
                    value = raw(line.fmt, cell)
                elif line.label.startswith("CNPJ"):
                    value_text = fmt.cnpj(text)
                elif line.fmt is Fmt.BOOL:
                    value_text = fmt.yes_no(text)
                else:
                    value_text = text
                rows.append(
                    [
                        name,
                        label.ticker or "",
                        fmt.cnpj(label.cnpj),
                        label.description,
                        f"{column.competence}-01",
                        str(column.document_id),
                        str(column.version),
                        column.delivery_date,
                        str(order),
                        title,
                        line.code,
                        line.label,
                        UNITS[line.fmt],
                        value,
                        value_text,
                        path,
                        base,
                        periodo(grid, section, index),
                    ]
                )
    return rows


def render_long_csv(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(LONG_COLUMNS)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")


# ----------------------------------------------------------------------- PDF
#
# One drawing routine serves the monthly evolution report (landscape, the
# latest six competences) and both cards (the period beside the one before
# it): all are the form, with more or fewer value columns. A section whose
# lines carry several values (contábil and financeiro) gets a column per value
# under each period.

_ROW_H = 3.6
_FONT = 6.5

Appendix = Callable[["_Report"], None]


class _Report(FPDF):
    def __init__(self, title: str, *, landscape: bool, code_w: float = 12.0) -> None:
        super().__init__(orientation="L" if landscape else "P", unit="mm", format="A4")
        self._footer_title = title
        self.label_w = 96.0 if landscape else 86.0
        self.code_w = code_w
        self.set_margins(10, 10, 10)
        self.set_auto_page_break(auto=False)
        self.alias_nb_pages()

    def footer(self) -> None:
        self.set_y(-8)
        self.set_font("Helvetica", "", 6)
        self.cell(0, 4, pdf_text(self._footer_title), align="L")
        self.set_x(self.l_margin)
        self.cell(0, 4, f"{self.page_no()}/{{nb}}", align="R")

    @property
    def bottom(self) -> float:
        return self.h - 12

    @property
    def usable(self) -> float:
        return self.w - self.l_margin - self.r_margin

    def text_lines(self, width: float, text: str, style: str = "") -> int:
        self.set_font("Helvetica", style, _FONT)
        return len(self.multi_cell(width, _ROW_H, pdf_text(text), dry_run=True, output="LINES"))


def _row(
    pdf: _Report,
    code: str,
    label: str,
    values: list[str],
    *,
    bold: bool = False,
    level: int = 0,
    fill: bool = False,
    on_break=None,
    spans: list[int] | None = None,
) -> None:
    style = "B" if bold else ""
    indent = 3.0 * level
    label_w = pdf.label_w
    lines = max(
        pdf.text_lines(label_w - indent - 1, label, style),
        pdf.text_lines(pdf.code_w - 1, code, style),
    )
    height = max(1, lines) * _ROW_H + 0.8
    if pdf.get_y() + height > pdf.bottom:
        pdf.add_page()
        if on_break:
            on_break()
    x, y = pdf.l_margin, pdf.get_y()
    spans = spans or [1] * len(values)
    unit = (pdf.usable - pdf.code_w - label_w) / sum(spans)
    if fill:
        pdf.set_fill_color(232, 236, 241)
        pdf.rect(x, y, pdf.usable, height, style="F")
    pdf.set_font("Helvetica", style, _FONT)
    pdf.rect(x, y, pdf.code_w, height)
    pdf.set_xy(x + 0.5, y + 0.4)
    pdf.multi_cell(pdf.code_w - 1, _ROW_H, pdf_text(code), align="C")
    pdf.rect(x + pdf.code_w, y, label_w, height)
    pdf.set_xy(x + pdf.code_w + indent + 0.5, y + 0.4)
    pdf.multi_cell(label_w - indent - 1, _ROW_H, pdf_text(label))
    pdf.set_xy(x + pdf.code_w + label_w, y)
    for value, span in zip(values, spans, strict=True):
        pdf.cell(unit * span, height, pdf_text(value), border=1, align="R")
    pdf.set_xy(x, y + height)


def _identification(pdf: _Report, pairs: list[tuple[str, str]]) -> None:
    usable = pdf.usable
    label_w = 52.0 if pdf.w > pdf.h else 40.0
    value_w = usable / 2 - label_w
    for left, right in batched(pairs, 2):
        cells = [*left, *(right if right else ("", ""))]
        heights = []
        for index, text in enumerate(cells):
            width = label_w if index % 2 == 0 else value_w
            heights.append(pdf.text_lines(width - 1, text, "B" if index % 2 == 0 else ""))
        height = max(heights) * _ROW_H + 0.8
        if pdf.get_y() + height > pdf.bottom:
            pdf.add_page()
        x, y = pdf.l_margin, pdf.get_y()
        for index, text in enumerate(cells):
            width = label_w if index % 2 == 0 else value_w
            pdf.rect(x, y, width, height)
            pdf.set_xy(x + 0.5, y + 0.4)
            pdf.set_font("Helvetica", "B" if index % 2 == 0 else "", _FONT)
            pdf.multi_cell(width - 1, _ROW_H, pdf_text(text))
            x += width
        pdf.set_xy(pdf.l_margin, y + height)


def _section_values(
    grid: Grid,
    section: Section,
    line: Line,
    indices: list[int],
    previous: int | None,
    *,
    compare: bool = True,
) -> list[str]:
    """Each period's values for one line, then (when comparing) the change on the one before."""
    reads = [path for path, _ in _reads(section, line)] or [None]
    newest = indices[-1]
    values = []
    for index in indices:
        for path in reads:
            values.append(show(line.fmt, grid.row(path)[index]) if path else "")
    if not compare:
        return values
    comparable = previous is not None and periodo(grid, section, previous) == periodo(
        grid, section, newest
    )
    for path in reads:
        if path is None or not comparable:
            values.append("")
            continue
        assert previous is not None
        cells = grid.row(path)
        values.append(variation(line.fmt, cells[newest], cells[previous]))
    return values


def _form_pdf(
    grid: Grid,
    indices: list[int],
    *,
    heading: str,
    subtitle: str,
    footer: str,
    landscape: bool,
    notes: tuple[str, ...] = (),
    appendix: Appendix | None = None,
    compare: bool = True,
) -> bytes:
    """The form for the periods at `indices`, plus (when comparing) the change on the one before."""
    spec = grid.spec
    pdf = _Report(footer, landscape=landscape, code_w=12.0 if spec.step == 1 else 26.0)
    pdf.set_title(pdf_text(footer))
    pdf.set_creator("fii-docs-watcher")
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 7, pdf_text(heading), align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 7.5)
    pdf.multi_cell(0, 4, pdf_text(subtitle), align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    for note in notes:
        pdf.set_font("Helvetica", "B", 7.5)
        pdf.multi_cell(0, 4, pdf_text(note), align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)
    newest = indices[-1]
    _identification(pdf, header_pairs(grid, newest))
    previous = grid.previous(newest)
    periods = [spec.period_label(grid.columns[i].competence) for i in indices]
    tail = [spec.variation_header] if compare else []
    blank = [""] if compare else []

    def head() -> None:
        _row(
            pdf,
            "",
            "Competência" if spec.step == 1 else "Trimestre",
            [*periods, *tail],
            bold=True,
            fill=True,
        )
        _row(
            pdf,
            "",
            "Documento",
            [f"{grid.columns[i].document_id} v{grid.columns[i].version:02d}" for i in indices]
            + blank,
        )
        _row(
            pdf,
            "",
            "Entregue em",
            [fmt.date_br(grid.columns[i].delivery_date) for i in indices] + blank,
        )

    def section_head(section: Section) -> None:
        width = len(section.columns) or 1
        title = section.title
        if section.semiannual and spec.step == 3:
            if len(indices) == 1:
                title += f" (acumulado do {periodo(grid, section, indices[0])})"
            else:
                title += (
                    " ("
                    + ", ".join(
                        f"{periods[n]}: {periodo(grid, section, i)}" for n, i in enumerate(indices)
                    )
                    + ")"
                )
        groups = len(indices) + len(tail)
        _row(
            pdf,
            "",
            title,
            [*periods, *tail],
            bold=True,
            fill=True,
            spans=[width] * groups,
        )
        if section.columns:
            _row(
                pdf,
                "",
                "",
                [column.short for column in section.columns] * groups,
                bold=True,
            )

    pdf.ln(3)
    head()
    for section, lines in _lines_for(grid):

        def again(section: Section = section) -> None:
            head()
            section_head(section)

        section_head(section)
        for line in lines:
            _row(
                pdf,
                line.code,
                line.label,
                _section_values(grid, section, line, indices, previous, compare=compare),
                bold=line.bold,
                level=line.level,
                on_break=again,
            )

    if appendix is not None:
        appendix(pdf)

    pdf.ln(2)
    if pdf.get_y() + 10 > pdf.bottom:
        pdf.add_page()
    pdf.set_font("Helvetica", "", 6)
    accumulation = ""
    if spec.step == 3:
        accumulation = " No 2º e no 4º trimestre, as linhas F a M acumulam o semestre."
        if compare:
            accumulation += " A variação não é calculada entre períodos de acumulação diferente."
    change = (
        f" {spec.variation_header}: variação do período mais recente sobre o anterior, em pontos "
        "percentuais (p.p.) nas linhas que já são percentuais."
        if compare
        else ""
    )
    pdf.multi_cell(
        0,
        3,
        pdf_text(
            "Célula vazia: campo não informado no informe. "
            f"{fmt.DASH}: campo inexistente no layout daquele informe.{change}{accumulation} "
            f"Fonte: {spec.source} (XML), Fundos.NET; reapresentações substituem o original."
        ),
    )
    return bytes(pdf.output())


# A position list drawn under the form on a card: wrapped text, numbers on the right.


def table(
    pdf: _Report,
    title: str,
    headers: list[str],
    rows: list[list[str]],
    weights: list[float],
    numeric: list[bool],
) -> None:
    widths = [pdf.usable * w / sum(weights) for w in weights]

    def head() -> None:
        _measured_row(pdf, headers, widths, numeric, bold=True, fill=True)

    # A title, the header and at least a row or two, or none of them on this page.
    if pdf.get_y() + 12 * _ROW_H > pdf.bottom:
        pdf.add_page()
    pdf.ln(2)
    pdf.set_font("Helvetica", "B", 7.5)
    pdf.multi_cell(0, 4.5, pdf_text(title), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    head()
    for row in rows:
        _measured_row(pdf, row, widths, numeric, on_break=head)


def _measured_row(
    pdf: _Report,
    cells: list[str],
    widths: list[float],
    numeric: list[bool],
    *,
    bold: bool = False,
    fill: bool = False,
    on_break=None,
) -> None:
    style = "B" if bold else ""
    height = max(pdf.text_lines(w - 1, c, style) for c, w in zip(cells, widths, strict=True))
    height = max(1, height) * _ROW_H + 0.8
    if pdf.get_y() + height > pdf.bottom:
        pdf.add_page()
        if on_break:
            on_break()
    x, y = pdf.l_margin, pdf.get_y()
    if fill:
        pdf.set_fill_color(232, 236, 241)
        pdf.rect(x, y, sum(widths), height, style="F")
    pdf.set_font("Helvetica", style, _FONT)
    for cell, width, right in zip(cells, widths, numeric, strict=True):
        pdf.rect(x, y, width, height)
        pdf.set_xy(x + 0.5, y + 0.4)
        pdf.multi_cell(width - 1, _ROW_H, pdf_text(cell), align="R" if right and not bold else "L")
        x += width
    pdf.set_xy(pdf.l_margin, y + height)


def text_block(pdf: _Report, title: str, text: str, *, limit: int = 1800) -> None:
    if pdf.get_y() + 4 * _ROW_H > pdf.bottom:
        pdf.add_page()
    pdf.ln(2)
    pdf.set_font("Helvetica", "B", 7.5)
    pdf.multi_cell(0, 4.5, pdf_text(title), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    body = text if len(text) <= limit else text[:limit].rstrip() + " [...]"
    pdf.set_font("Helvetica", "", _FONT)
    for paragraph in body.splitlines():
        if not paragraph.strip():
            continue
        lines = pdf.text_lines(pdf.usable, paragraph)
        if pdf.get_y() + lines * _ROW_H > pdf.bottom:
            pdf.add_page()
        pdf.set_font("Helvetica", "", _FONT)
        pdf.multi_cell(0, _ROW_H, pdf_text(paragraph.strip()), new_x=XPos.LMARGIN, new_y=YPos.NEXT)


def _generated() -> str:
    now = timestamp()
    return f"gerado em {fmt.date_br(now)} {now[11:16]}"


def render_pdf(grid: Grid, label: FundLabel) -> bytes:
    """The latest six competences. The whole series is the CSV's job."""
    indices = list(range(len(grid.columns)))[-BLOCK:]
    first, last = grid.columns[indices[0]], grid.columns[indices[-1]]
    title = grid.spec.title
    return _form_pdf(
        grid,
        indices,
        heading=f"{title} - evolutivo",
        subtitle=(
            f"{label.title}  |  competências {fmt.date_br(first.competence)} a "
            f"{fmt.date_br(last.competence)}  |  série completa ({len(grid.columns)} "
            f"informes) no CSV  |  {_generated()}"
        ),
        footer=f"{label.title} - {title} - evolutivo",
        landscape=True,
    )


def render_card(
    grid: Grid,
    label: FundLabel,
    index: int,
    *,
    notes: tuple[str, ...] = (),
    appendix: Appendix | None = None,
) -> bytes:
    """One period in the form's layout; the monthly sets the month before beside it."""
    spec = grid.spec
    column = grid.columns[index]
    previous = grid.previous(index) if spec.card_compares else None
    indices = [index] if previous is None else [previous, index]
    period = spec.period_label(column.competence)
    return _form_pdf(
        grid,
        indices,
        heading=spec.title,
        subtitle=(
            f"{label.title}  |  {'competência' if spec.step == 1 else 'trimestre'} {period}  |  "
            f"entregue em {fmt.date_br(column.delivery_date)}  |  documento "
            f"{column.document_id} v{column.version:02d}  |  {_generated()}"
        ),
        footer=f"{label.title} - {spec.title} {period}",
        landscape=spec.card_landscape,
        notes=notes,
        appendix=appendix,
        compare=spec.card_compares,
    )
