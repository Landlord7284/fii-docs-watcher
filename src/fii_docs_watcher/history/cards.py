"""One-page PDF cards: a structured filing made readable, in the day folder.

The reading queue is PDFs. A raw XML is not readable, so each structured
filing that arrives gets a card beside A's documents, in the directory of its
delivery date, named like them:

    KNRI11_Rendimentos_1397433_V01.ficha.pdf

A card shows the filing *in context* -- this month against last month and a
year ago, this quarter's vacancy against the last -- because a single number
from a fund means little on its own, and the context is exactly what the
history exists to supply.

**Stated deviation:** `documents_root` gains a second writer. It costs Pipeline
A nothing: A's purge removes whole day directories past the frontier, so cards
age out with the documents beside them; `reconcile` only looks at manifest
rows and `.tmp/`; and the inbox lists cards from a directory listing, reading
names, never content. B still never reads a file A wrote.

Two rules keep the archive honest:

- a card is written only for a delivery date inside the retention window, so a
  backfill never recreates a directory purge has removed;
- writes go through `.tmp/` and an atomic rename, like every other file in the
  archive, so a reader never opens half a PDF.

fpdf2 is used because it is pure Python: the slim container image needs no
system libraries for it. Its core fonts are Latin-1, which covers Portuguese;
anything outside that range is transliterated rather than allowed to fail a
card.
"""

from __future__ import annotations

import logging
import os
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from ..clock import RetentionWindow, parse_dir_name, timestamp
from ..config import Config
from ..pipeline import naming
from ..pipeline.inbox import CARD_SUFFIX
from . import fmt, series
from .kinds import FILE_LABELS, LABELS, FilingKind
from .store import Filing, HistoryRepo

log = logging.getLogger(__name__)


# Characters a Latin-1 core font cannot draw, written as escapes so the
# source stays unambiguous: em and en dash, curly quotes, bullet, ellipsis,
# no-break space.
_REPLACEMENTS = {
    "\u2014": "-",
    "\u2013": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2022": "-",
    "\u2026": "...",
    "\u00a0": " ",
}


def pdf_text(value: object) -> str:
    """Make text safe for a Latin-1 core font."""
    text = "" if value is None else str(value)
    for source, target in _REPLACEMENTS.items():
        text = text.replace(source, target)
    return text.encode("latin-1", "replace").decode("latin-1")


_t = pdf_text


@dataclass(frozen=True)
class FundLabel:
    ticker: str | None
    description: str
    cnpj: str

    @property
    def prefix(self) -> str:
        return naming.entity_prefix(
            ticker=self.ticker, fund_description=self.description, cnpj=self.cnpj
        )

    @property
    def title(self) -> str:
        return f"{self.ticker} - {self.description}" if self.ticker else self.description


def card_filename(filing: Filing, label: FundLabel) -> str:
    return naming.document_filename(
        prefix=label.prefix,
        category=FILE_LABELS[filing.kind],
        species="",
        document_id=filing.document_id,
        version=filing.version,
        extension=CARD_SUFFIX.lstrip("."),
    )


# --------------------------------------------------------------------- drawing


class _Card(FPDF):
    def __init__(self) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self.set_auto_page_break(auto=True, margin=14)
        self.set_margins(14, 14, 14)
        self.add_page()

    def heading(self, text: str, size: int = 15) -> None:
        self.set_font("Helvetica", "B", size)
        self.multi_cell(0, 7, _t(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def line_text(self, text: str, *, size: int = 9, style: str = "", gap: float = 5) -> None:
        self.set_font("Helvetica", style, size)
        self.multi_cell(0, gap, _t(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def section(self, text: str) -> None:
        self.ln(3)
        self.set_font("Helvetica", "B", 11)
        self.set_fill_color(235, 238, 242)
        self.cell(0, 7, _t(text), fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.ln(1)

    def kpi(self, label: str, value: str) -> None:
        self.set_font("Helvetica", "", 10)
        self.cell(70, 6, _t(label))
        self.set_font("Helvetica", "B", 10)
        self.cell(0, 6, _t(value), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def table(self, headers: list[str], rows: list[list[str]], widths: list[float]) -> None:
        self.set_font("Helvetica", "B", 8)
        for index, (header, width) in enumerate(zip(headers, widths, strict=True)):
            self.cell(width, 5.5, _t(header), border="B", align="L" if index == 0 else "R")
        self.ln()
        self.set_font("Helvetica", "", 8)
        for row in rows:
            for index, (cell, width) in enumerate(zip(row, widths, strict=True)):
                text = _t(cell)
                while text and self.get_string_width(text) > width - 1:
                    text = text[:-1]
                self.cell(width, 5, text, align="L" if index == 0 else "R")
            self.ln()


# -------------------------------------------------------------------- content
#
# Labels follow the form each filing is rendered as at Fundos.NET (see
# forms.py): the reader knows the numbers by those names.


def _header(pdf: _Card, filing: Filing, label: FundLabel, replaced: list[Filing]) -> None:
    pdf.heading(label.title)
    reference = "Competência" if filing.kind is FilingKind.MONTHLY else "Data de referência"
    pdf.line_text(
        f"{LABELS[filing.kind]}  |  {reference} {fmt.date_br(filing.reference_date)}  |  "
        f"entregue em {fmt.date_br(filing.delivery_at)} {filing.delivery_at[11:16]}  |  "
        f"documento {filing.document_id} v{filing.version:02d}",
        size=9,
    )
    for old in replaced:
        pdf.line_text(
            f"Reapresentação: substitui o documento {old.document_id} v{old.version:02d} "
            f"({reference.lower()} {fmt.date_br(old.reference_date)}). Os valores "
            "substituídos não aparecem mais em nenhuma ficha ou relatório.",
            size=9,
            style="B",
        )


def _provento(value: float | None) -> str:
    """Cents always, and more digits only when the fund filed them: R$ 1,10, R$ 0,0875."""
    if value is None:
        return fmt.DASH
    text = fmt.br(value, 8).rstrip("0")
    decimals = len(text.split(",")[1])
    return "R$ " + (text + "0" * (2 - decimals) if decimals < 2 else text)


def _distribution(pdf: _Card, repo: HistoryRepo, filing: Filing) -> None:
    rows = series.distributions(repo, filing.fundosnet_id)
    own = [r for r in rows if r["document_id"] == filing.document_id]
    for row in own:
        pdf.section(f"{row['kind']} {row['reference_period'] or ''}".strip())
        pdf.kpi("Valor do provento (R$/unidade)", _provento(row["amount"]))
        pdf.kpi('Data-base (último dia "com")', fmt.date_br(row["base_date"]))
        pdf.kpi("Data do pagamento", fmt.date_br(row["payment_date"]))
        pdf.kpi("Período de referência", row["reference_period"] or fmt.DASH)
        exempt = {1: "Sim", 0: "Não"}.get(row["tax_exempt"], fmt.DASH)
        pdf.kpi("Rendimento isento de IR", exempt)
        if row["ticker"] or row["isin"]:
            pdf.kpi(
                "Código de negociação / ISIN",
                f"{row['ticker'] or fmt.DASH} / {row['isin'] or fmt.DASH}",
            )
        if row["approval_act"]:
            pdf.kpi("Ato societário de aprovação", row["approval_act"])
    until = own[0]["base_date"] if own else None
    pdf.kpi("Soma dos últimos 12 meses", fmt.money(series.trailing_sum(rows, until=until)))

    recent = [r for r in rows if r["kind"] == "Rendimento"][-12:]
    if recent:
        pdf.section("Últimos 12 rendimentos")
        pdf.table(
            ["Data-base", "Pagamento", "Valor (R$/unidade)", "Período de referência"],
            [
                [
                    fmt.date_br(r["base_date"]),
                    fmt.date_br(r["payment_date"]),
                    _provento(r["amount"]),
                    r["reference_period"] or "",
                ]
                for r in reversed(recent)
            ],
            [35, 35, 35, 77],
        )


def _monthly(pdf: _Card, repo: HistoryRepo, filing: Filing) -> None:
    # Reached only when the filing does not stand for its competence; a live
    # monthly filing is drawn in the form's layout by `_monthly_form`.
    pdf.line_text("Este informe não é o vigente para a sua competência.")


def _quarterly(pdf: _Card, repo: HistoryRepo, filing: Filing) -> None:
    results = series.quarterly_results(repo, filing.fundosnet_id)
    result = next((r for r in results if r["document_id"] == filing.document_id), None)
    if result:
        pdf.section("Resultado do trimestre (regime financeiro)")
        for name, key in (
            ("Receitas de aluguel", "rental_income"),
            ("Resultado líquido de imóveis", "real_estate_result"),
            ("Resultado de ativos financeiros", "securities_result"),
            ("Total de despesas", "expenses_total"),
            ("Resultado trimestral", "quarter_result_financial"),
            ("Rendimentos declarados", "declared_income"),
            ("Rendimentos a distribuir", "income_payable"),
        ):
            pdf.kpi(name, fmt.big_money(result.get(key)))
        if result.get("quarter_result_financial") and result.get("declared_income"):
            pdf.kpi(
                "Declarado / resultado do trimestre",
                fmt.pct(result["declared_income"] / result["quarter_result_financial"], digits=1),
            )

    quarters = series.quarterly_properties(repo, filing.fundosnet_id)
    position = next(
        (i for i, q in enumerate(quarters) if q.document_id == filing.document_id), None
    )
    if position is not None:
        current = quarters[position]
        prior_period = series.shift_month(current.reference_date, -3) or ""
        prior = next((q for q in quarters if q.reference_date[:7] == prior_period), None)
        before = {r["name"]: r for r in (prior.rows if prior else [])}
        pdf.section(f"Imóveis ({len(current.rows)})")
        rows = sorted(current.rows, key=lambda r: -(r["revenue_share_pct"] or 0))
        pdf.table(
            ["Imóvel", "Área (m²)", "Vacância", "Var.", "Inadimpl.", "% receitas"],
            [
                [
                    r["name"] or "",
                    fmt.number(r["area"], digits=0),
                    fmt.pct(r["vacancy_pct"], digits=1),
                    fmt.pp(
                        (r["vacancy_pct"] - before[r["name"]]["vacancy_pct"])
                        if r["name"] in before
                        and r["vacancy_pct"] is not None
                        and before[r["name"]]["vacancy_pct"] is not None
                        else None,
                        digits=1,
                    ),
                    fmt.pct(r["delinquency_pct"], digits=1),
                    fmt.pct(r["revenue_share_pct"], digits=1),
                ]
                for r in rows
            ],
            [68, 22, 22, 24, 22, 24],
        )

    holdings = series.receivables(repo, filing.fundosnet_id, filing.document_id)
    if holdings:
        total = sum(h["value"] or 0 for h in holdings)
        pdf.section(f"Ativos financeiros ({len(holdings)} posições, {fmt.big_money(total)})")
        top = sorted(holdings, key=lambda h: -(h["value"] or 0))[:10]
        pdf.table(
            ["Emissor", "Classe", "Valor", "Part."],
            [
                [
                    h["issuer"] or "",
                    h["asset_class"],
                    fmt.big_money(h["value"]),
                    fmt.pct((h["value"] or 0) / total if total else None, digits=1),
                ]
                for h in top
            ],
            [110, 22, 28, 22],
        )


def _annual(pdf: _Card, repo: HistoryRepo, filing: Filing) -> None:
    rows = series.annual(repo, filing.fundosnet_id)
    row = next((r for r in rows if r["document_id"] == filing.document_id), None)
    if row is None:
        pdf.line_text("Este informe não trouxe o resumo anual.")
        return
    pdf.section("Prestadores de serviços")
    pdf.kpi("Gestor", row["manager"] or fmt.DASH)
    pdf.kpi("Custodiante", row["custodian"] or fmt.DASH)
    pdf.kpi("Auditor independente", row["auditor"] or fmt.DASH)
    pdf.section("Remuneração e cotistas")
    pdf.kpi("Remuneração do administrador no exercício", fmt.big_money(row["admin_fee_paid"]))
    pdf.kpi("... em relação ao patrimônio líquido", fmt.pct(row["admin_fee_pct_equity"]))
    pdf.kpi("Cotistas com até 5% das cotas", fmt.integer(row["holders_up_to_5pct"]))
    pdf.kpi("Cotistas com mais de 5%", fmt.integer(row["holders_above_5pct"]))
    pdf.kpi("Participação de pessoas físicas", fmt.pct(row["individuals_share_pct"], digits=1))
    pdf.kpi("Valor contábil dos ativos", fmt.big_money(row["assets_book_value"]))
    for title, key in (
        ("Análise do administrador: resultados", "result_analysis"),
        ("Análise do administrador: conjuntura econômica", "economic_outlook"),
        ("Análise do administrador: perspectivas", "next_period_outlook"),
    ):
        text = row.get(key)
        if text:
            pdf.section(title)
            pdf.line_text(
                text if len(text) <= 1800 else text[:1800].rstrip() + " [...]", size=8, gap=4
            )


_BODIES = {
    FilingKind.DISTRIBUTION: _distribution,
    FilingKind.MONTHLY: _monthly,
    FilingKind.QUARTERLY: _quarterly,
    FilingKind.ANNUAL: _annual,
}


def _monthly_form(
    repo: HistoryRepo, filing: Filing, label: FundLabel, replaced: list[Filing]
) -> bytes | None:
    """The monthly card in the ANEXO 39-I layout, beside the month before.

    None when the filing is not (or no longer) the one standing for its
    competence, which leaves the summary card to say so.
    """
    from . import evolution  # evolution imports this module for FundLabel

    grid = evolution.build(repo, filing.fundosnet_id)
    index = next(
        (i for i, c in enumerate(grid.columns) if (c.document_id, c.version) == filing.identity),
        None,
    )
    if index is None:
        return None
    notes = tuple(
        f"Reapresentação: substitui o documento {old.document_id} v{old.version:02d}. "
        "Os valores substituídos não aparecem mais em nenhuma ficha ou relatório."
        for old in replaced
    )
    return evolution.render_card(grid, label, index, notes=notes)


def render(repo: HistoryRepo, filing: Filing, label: FundLabel) -> bytes:
    """The card's PDF bytes. Reads only the history database."""
    replaced = [
        f
        for f in repo.filings(filing.fundosnet_id)
        if (f.superseded_by_id, f.superseded_by_version) == filing.identity
    ]
    if filing.kind is FilingKind.MONTHLY:
        monthly = _monthly_form(repo, filing, label, replaced)
        if monthly is not None:
            return monthly
    pdf = _Card()
    pdf.set_title(_t(f"{label.title} - {LABELS[filing.kind]} {filing.reference_date or ''}"))
    pdf.set_creator("fii-docs-watcher")
    _header(pdf, filing, label, replaced)
    _BODIES[filing.kind](pdf, repo, filing)
    pdf.ln(4)
    pdf.line_text(
        f"Gerado pelo fii-docs-watcher em {fmt.date_br(timestamp())} {timestamp()[11:16]} "
        "a partir do informe estruturado (XML), guardado na base histórica.",
        size=7,
    )
    return bytes(pdf.output())


# -------------------------------------------------------------------- writing


def write(
    repo: HistoryRepo,
    config: Config,
    filing: Filing,
    label: FundLabel,
    window: RetentionWindow,
) -> str | None:
    """Render and place a card, returning its path relative to documents_root.

    None when the filing's delivery date is outside the retention window: the
    card would land in a directory purge has removed or is about to.
    """
    delivered = parse_dir_name(filing.delivery_date)
    if delivered is None or not window.contains(delivered):
        return None

    root = config.paths.documents_root
    directory = root / filing.delivery_date
    name = card_filename(filing, label)
    target = directory / name
    content = render(repo, filing, label)

    directory.mkdir(parents=True, exist_ok=True)
    with suppress(OSError):
        directory.chmod(config.files.directory_mode)
    staging = config.paths.tmp_dir
    staging.mkdir(parents=True, exist_ok=True)
    temporary = staging / f"{filing.document_id}_V{filing.version:02d}.ficha.part"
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

    relative = str(target.relative_to(root))
    repo.set_card_path(filing.identity, relative)
    log.info(
        "card written",
        extra={"card": relative, "document_id": filing.document_id, "kind": filing.kind.value},
    )
    return relative


def write_for(
    repo: HistoryRepo,
    config: Config,
    identities: list[tuple[int, int]],
    labels: dict[int, FundLabel],
    window: RetentionWindow,
) -> int:
    """Write cards for the filings a sync stored. Returns how many were written.

    Called after every download of the sync has landed, so a card for this
    month already compares it with the months the same backfill fetched after
    it. A card is a convenience: one that fails is logged and never fails the
    sync.
    """
    written = 0
    for identity in identities:
        filing = repo.get(*identity)
        if filing is None or not filing.live:
            continue
        label = labels.get(filing.fundosnet_id) or FundLabel(
            ticker=None, description=filing.fund_description, cnpj=filing.entity_cnpj
        )
        try:
            if write(repo, config, filing, label, window):
                written += 1
        except Exception as exc:
            log.error(
                "card could not be written",
                extra={"document_id": filing.document_id, "error": str(exc)},
            )
    return written


def retire(repo: HistoryRepo, config: Config, identities: list[tuple[int, int]]) -> int:
    """Delete the cards of filings that stopped being live. Returns how many.

    The same rule A applies to a superseded PDF: the reading queue keeps only
    the live version, and the replacement's card says what it replaced.
    """
    removed = 0
    root = config.paths.documents_root.resolve()
    for identity in identities:
        filing = repo.get(*identity)
        if filing is None or not filing.card_path:
            continue
        target = (root / filing.card_path).resolve()
        if target.parent.parent != root or not target.name.endswith(CARD_SUFFIX):
            log.error("refusing to delete a card outside the archive", extra={"path": str(target)})
            continue
        if target.exists():
            target.unlink()
            removed += 1
            log.info("card of a retired filing removed", extra={"card": filing.card_path})
        repo.set_card_path(identity, None)
    return removed


def cards_in(directory: Path) -> list[Path]:
    """Cards present in one day directory, for the inbox."""
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.name.endswith(CARD_SUFFIX))


def card_day(path: Path) -> date | None:
    return parse_dir_name(path.parent.name)
