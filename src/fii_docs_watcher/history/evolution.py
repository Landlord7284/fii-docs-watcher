"""The Informe Mensal evolution: the ANEXO 39-I form, one column per competence.

Read straight from `facts`, never from the curated `monthly` table: the form
has some seventy lines and the curated table about twenty, and the point of
this report is the granularity the curated table gives up. The curated table
still decides *which* filing stands for a competence -- the live one, the
re-filing over the original -- so the two can never disagree about that.

Two outputs of one grid:

- a landscape PDF in the form's layout with the latest six competences and
  the change on the previous month (longer periods are the CSV's job);
- a CSV of the whole grid, oldest to newest, `;`-separated with a decimal
  comma and a BOM, so a Brazilian spreadsheet opens it as numbers.

A blank cell means the filing left the field empty (as the form shows it); an
em dash means the field did not exist in that filing's layout at all. A value
no form line maps still appears, under its XML path, at the end.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from itertools import batched

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from ..clock import timestamp
from . import fmt, forms, series
from .cards import FundLabel, pdf_text
from .forms import Fmt, Line
from .store import HistoryRepo

BLOCK = 6

Cell = tuple[str | None, float | None]


@dataclass
class Column:
    competence: str  # yyyy-mm
    document_id: int
    version: int
    delivery_date: str


@dataclass
class Grid:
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


def build(repo: HistoryRepo, fundosnet_id: int) -> Grid:
    grid = Grid()
    filings = series.monthly(repo, fundosnet_id)
    per_column: list[dict[str, Cell]] = []
    for row in filings:
        stored = repo.get(row["document_id"], row["version"])
        grid.columns.append(
            Column(
                competence=row["competence"],
                document_id=row["document_id"],
                version=row["version"],
                delivery_date=stored.delivery_date if stored else "",
            )
        )
        facts: dict[str, Cell] = {}
        for fact in repo.facts(row["document_id"], row["version"]):
            if fact["ordinal"] == 0:
                facts[fact["path"]] = (fact["value_text"], fact["value_num"])
        per_column.append(facts)

    paths = {path for facts in per_column for path in facts}
    for path in paths:
        grid.cells[path] = [facts.get(path) for facts in per_column]

    mapped = forms.mapped_paths(forms.MONTHLY, forms.MONTHLY_HEADER)
    grid.unmapped = sorted(
        path for path in paths if path.startswith(forms.MONTHLY_BODY) and path not in mapped
    )
    return grid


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
    for line in forms.MONTHLY_HEADER:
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
    pairs.append(("Competência", fmt.date_br(grid.columns[index].competence)))
    return pairs


def _lines_for(grid: Grid) -> list[tuple[str, list[Line]]]:
    """The form's sections with legacy lines kept only where some filing had them."""
    sections = [
        (section.title, [ln for ln in section.lines if not ln.legacy or grid.present(ln.path)])
        for section in forms.MONTHLY
    ]
    if grid.unmapped:
        sections.append(
            (
                "Campos sem linha no formulário atual",
                [Line("", path, path, Fmt.MONEY, level=1) for path in grid.unmapped],
            )
        )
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


def _ordered_lines(grid: Grid) -> list[tuple[str, Line]]:
    lines = [("Identificação", line) for line in forms.MONTHLY_HEADER]
    for title, group in _lines_for(grid):
        lines.extend((title, line) for line in group)
    return lines


def long_rows(grid: Grid, label: FundLabel, name: str) -> list[list[str]]:
    rows = []
    lines = _ordered_lines(grid)
    for index, column in enumerate(grid.columns):
        for order, (section, line) in enumerate(lines, start=1):
            cell = grid.row(line.path)[index]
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
                    section,
                    line.code,
                    line.label,
                    UNITS[line.fmt],
                    value,
                    value_text,
                    line.path or "",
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
# One drawing routine serves both the evolution report (landscape, the latest
# six competences) and the monthly card (portrait, the competence beside the
# month before it): both are the form, with more or fewer value columns.

_CODE_W = 12.0
_ROW_H = 3.6
_FONT = 6.5
VARIATION_HEADER = "Var. m/m (%)"


class _Report(FPDF):
    def __init__(self, title: str, *, landscape: bool) -> None:
        super().__init__(orientation="L" if landscape else "P", unit="mm", format="A4")
        self._footer_title = title
        self.label_w = 96.0 if landscape else 86.0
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
) -> None:
    style = "B" if bold else ""
    indent = 3.0 * level
    label_w = pdf.label_w
    lines = pdf.text_lines(label_w - indent - 1, label, style)
    height = max(1, lines) * _ROW_H + 0.8
    if pdf.get_y() + height > pdf.bottom:
        pdf.add_page()
        if on_break:
            on_break()
    x, y = pdf.l_margin, pdf.get_y()
    width = (pdf.w - pdf.l_margin - pdf.r_margin - _CODE_W - label_w) / len(values)
    if fill:
        pdf.set_fill_color(232, 236, 241)
        pdf.rect(x, y, pdf.w - pdf.l_margin - pdf.r_margin, height, style="F")
    pdf.set_font("Helvetica", style, _FONT)
    pdf.set_xy(x, y)
    pdf.cell(_CODE_W, height, pdf_text(code), border=1, align="C")
    pdf.rect(x + _CODE_W, y, label_w, height)
    pdf.set_xy(x + _CODE_W + indent + 0.5, y + 0.4)
    pdf.multi_cell(label_w - indent - 1, _ROW_H, pdf_text(label))
    pdf.set_xy(x + _CODE_W + label_w, y)
    for value in values:
        pdf.cell(width, height, pdf_text(value), border=1, align="R")
    pdf.set_xy(x, y + height)


def _identification(pdf: _Report, pairs: list[tuple[str, str]]) -> None:
    usable = pdf.w - pdf.l_margin - pdf.r_margin
    label_w = 52.0 if pdf.w > pdf.h else 40.0
    value_w = usable / 2 - label_w
    for left, right in batched(pairs, 2):
        cells = [*left, *(right if right else ("", ""))]
        heights = []
        for index, text in enumerate(cells):
            width = label_w if index % 2 == 0 else value_w
            heights.append(pdf.text_lines(width - 1, text, "B" if index % 2 == 0 else ""))
        height = max(heights) * _ROW_H + 0.8
        x, y = pdf.l_margin, pdf.get_y()
        for index, text in enumerate(cells):
            width = label_w if index % 2 == 0 else value_w
            pdf.rect(x, y, width, height)
            pdf.set_xy(x + 0.5, y + 0.4)
            pdf.set_font("Helvetica", "B" if index % 2 == 0 else "", _FONT)
            pdf.multi_cell(width - 1, _ROW_H, pdf_text(text))
            x += width
        pdf.set_xy(pdf.l_margin, y + height)


def _form_pdf(
    grid: Grid,
    indices: list[int],
    *,
    heading: str,
    subtitle: str,
    footer: str,
    landscape: bool,
    notes: tuple[str, ...] = (),
) -> bytes:
    """The form for the competences at `indices`, plus the change on the month before."""
    pdf = _Report(footer, landscape=landscape)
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
    previous = grid.index_of(series.shift_month(grid.columns[newest].competence, -1))

    def head() -> None:
        _row(
            pdf,
            "",
            "Competência",
            [fmt.date_br(grid.columns[i].competence) for i in indices] + [VARIATION_HEADER],
            bold=True,
            fill=True,
        )
        _row(
            pdf,
            "",
            "Documento",
            [f"{grid.columns[i].document_id} v{grid.columns[i].version:02d}" for i in indices]
            + [""],
        )
        _row(
            pdf,
            "",
            "Entregue em",
            [fmt.date_br(grid.columns[i].delivery_date) for i in indices] + [""],
        )

    pdf.ln(3)
    head()
    for title, lines in _lines_for(grid):
        _row(pdf, "", title, [""] * (len(indices) + 1), bold=True, fill=True, on_break=head)
        for line in lines:
            cells = grid.row(line.path)
            values = [show(line.fmt, cells[i]) for i in indices]
            values.append(
                variation(line.fmt, cells[newest], cells[previous]) if previous is not None else ""
            )
            _row(
                pdf,
                line.code,
                line.label,
                values,
                bold=line.bold,
                level=line.level,
                on_break=head,
            )

    pdf.ln(2)
    if pdf.get_y() + 10 > pdf.bottom:
        pdf.add_page()
    pdf.set_font("Helvetica", "", 6)
    pdf.multi_cell(
        0,
        3,
        pdf_text(
            "Célula vazia: campo não informado no informe. "
            f"{fmt.DASH}: campo inexistente no layout daquele informe. {VARIATION_HEADER}: "
            "variação da competência mais recente sobre o mês anterior, em pontos percentuais "
            "(p.p.) nas linhas que já são percentuais. Fonte: Informe Mensal Estruturado (XML), "
            "Fundos.NET; reapresentações substituem o original."
        ),
    )
    return bytes(pdf.output())


def _generated() -> str:
    now = timestamp()
    return f"gerado em {fmt.date_br(now)} {now[11:16]}"


def render_pdf(grid: Grid, label: FundLabel) -> bytes:
    """The latest six competences. The whole series is the CSV's job."""
    indices = list(range(len(grid.columns)))[-BLOCK:]
    first, last = grid.columns[indices[0]], grid.columns[indices[-1]]
    return _form_pdf(
        grid,
        indices,
        heading="Informe Mensal - evolutivo",
        subtitle=(
            f"{label.title}  |  competências {fmt.date_br(first.competence)} a "
            f"{fmt.date_br(last.competence)}  |  série completa ({len(grid.columns)} "
            f"informes) no CSV  |  {_generated()}"
        ),
        footer=f"{label.title} - Informe Mensal - evolutivo",
        landscape=True,
    )


def render_card(grid: Grid, label: FundLabel, index: int, *, notes: tuple[str, ...] = ()) -> bytes:
    """One competence beside the month before it, in the form's layout."""
    column = grid.columns[index]
    previous = grid.index_of(series.shift_month(column.competence, -1))
    indices = [index] if previous is None else [previous, index]
    return _form_pdf(
        grid,
        indices,
        heading="Informe Mensal",
        subtitle=(
            f"{label.title}  |  competência {fmt.date_br(column.competence)}  |  entregue em "
            f"{fmt.date_br(column.delivery_date)}  |  documento {column.document_id} "
            f"v{column.version:02d}  |  {_generated()}"
        ),
        footer=f"{label.title} - Informe Mensal {fmt.date_br(column.competence)}",
        landscape=False,
        notes=notes,
    )
