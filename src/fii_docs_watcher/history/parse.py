"""Turning a structured filing into facts and curated rows, tolerantly.

The four filings share a root, `<DadosEconomicoFinanceiros>`, and a layout that
drifts. Between KNRI11's 2024 and 2026 filings: `Autorregulacao/Mandato` became
`Classificacao` + `Subclassificacao`; new liability fields appeared; the
quarterly gained `Alienacoes` and lost `LciLca/Emissor`; and the monthly's
per-class holder counts went `xsi:nil` while the total moved into an
**attribute** -- `<Cotistas data_informacao="2026-10-30" total="311413">`.

Three rules follow, and every function here obeys them:

1. **Attributes are data.** `flatten` records `path@name` for every attribute.
   A parser that reads only element text would have lost the holder count
   without a single error.
2. **Absence is NULL, never zero.** A missing or nil field maps to None. A
   fund that stopped reporting something must not look like a fund whose
   value fell to nothing.
3. **Nothing here is fatal.** An unknown section is logged and survives in
   `facts`; a curated column the filing does not carry stays empty. The raw
   XML is kept regardless, so a better parser can always re-read it --
   `PARSER_VERSION` is what triggers that.

The XML is parsed with expat driven directly, with DTDs, entity declarations
and external entities refused -- the same posture as `fnet.download`, for the
same reason: the source is external and untrusted.
"""

from __future__ import annotations

import logging
import re
import xml.parsers.expat
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ..errors import ContentValidationError
from .kinds import FilingKind
from .store import Filing, HistoryRepo

log = logging.getLogger(__name__)

# Bump whenever extraction changes. Every stored filing whose `parsed_version`
# differs is re-parsed from its raw XML on the next sync.
PARSER_VERSION = 3

ROOT = "DadosEconomicoFinanceiros"

# Body sections each kind is known to carry. Anything else under the body is
# new to this parser: kept in `facts`, and logged so drift is noticed.
KNOWN_SECTIONS: dict[FilingKind, tuple[str, frozenset[str]]] = {
    # `Rendimento`/`Amortizacao` directly under the body are the pre-2023 layout.
    FilingKind.DISTRIBUTION: (
        "InformeRendimentos",
        frozenset({"Provento", "Rendimento", "Amortizacao"}),
    ),
    FilingKind.MONTHLY: (
        "InformeMensal",
        frozenset({"Cotistas", "Resumo", "InformacoesAtivo", "InformacoesPassivo"}),
    ),
    FilingKind.QUARTERLY: (
        "InformeTrimestral",
        frozenset(
            {
                "InfoTipoAtivo",
                "AquisicoesAlienacoes",
                "OutrasInfo",
                "DemonstracoesContabilFinanc",
                "DistrResultadoAcumulado",
            }
        ),
    ),
    FilingKind.ANNUAL: (
        "InformeAnual",
        frozenset(
            {
                "PrestadoresServicos",
                "InvestimentosFII",
                "ProgramaInvestimentos",
                "AnaliseAdministrador",
                "ValorContabilAtivos",
                "CriteriosAvaliacao",
                "ProcessosJudiciais",
                "ProcessosJudiciaisSemelhantes",
                "AnaliseImpactos",
                "AssembleiaGeral",
                "RemuneracaoAdministrador",
                "Governanca",
                "DistribuicaoCotistas",
                "TransacoesInstrucaoCVM",
                "PoliticaDivulgacao",
                "RegrasPrazosChamadaCapital",
            }
        ),
    ),
}

# Monthly `TotalInvestido` children summed into `real_estate_securities`.
REAL_ESTATE_SECURITIES = ("CriCra", "LciLca", "LetrasHipotecarias", "LIG")

_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


# ------------------------------------------------------------------- the tree


@dataclass
class Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[Node] = field(default_factory=list)
    text: str = ""
    nil: bool = False

    def child(self, tag: str) -> Node | None:
        for child in self.children:
            if child.tag == tag:
                return child
        return None

    def find(self, path: str) -> Node | None:
        node: Node | None = self
        for part in path.split("/"):
            if node is None:
                return None
            node = node.child(part)
        return node

    def findall(self, path: str) -> list[Node]:
        """Every node at `path`, where each step may match several children."""
        nodes = [self]
        for part in path.split("/"):
            nodes = [child for node in nodes for child in node.children if child.tag == part]
        return nodes

    def iter(self) -> Iterator[Node]:
        yield self
        for child in self.children:
            yield from child.iter()

    def value(self) -> str | None:
        if self.nil:
            return None
        text = self.text.strip()
        return text or None


def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


def parse_tree(content: bytes) -> Node:
    """Parse a structured filing into a `Node` tree, refusing DTD tricks."""
    stack: list[Node] = []
    root: list[Node] = []

    parser = xml.parsers.expat.ParserCreate()

    def start(name: str, attrs: dict[str, str]) -> None:
        node = Node(tag=_local(name))
        for key, value in attrs.items():
            local = _local(key)
            if key.startswith("xmlns"):
                continue
            if local == "nil" and value.strip().lower() == "true":
                node.nil = True
                continue
            node.attrs[local] = value
        if stack:
            stack[-1].children.append(node)
        else:
            root.append(node)
        stack.append(node)

    def end(_name: str) -> None:
        stack.pop()

    def chars(data: str) -> None:
        if stack:
            stack[-1].text += data

    def external_entity_ref(*_args: object) -> int:
        return 0

    def entity_decl(*_args: object) -> None:
        raise ContentValidationError("XML declares entities, which this pipeline refuses to parse")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chars
    parser.ExternalEntityRefHandler = external_entity_ref
    parser.EntityDeclHandler = entity_decl
    parser.SetParamEntityParsing(xml.parsers.expat.XML_PARAM_ENTITY_PARSING_NEVER)

    try:
        parser.Parse(content, True)
    except xml.parsers.expat.ExpatError as exc:
        raise ContentValidationError(f"structured filing is not well-formed XML: {exc}") from exc
    if not root:
        raise ContentValidationError("structured filing has no root element")
    if root[0].tag != ROOT:
        raise ContentValidationError(
            f"structured filing root is {root[0].tag!r}, expected {ROOT!r}",
            context={"root": root[0].tag},
        )
    return root[0]


# ------------------------------------------------------------------- facts


def _num(text: str | None) -> float | None:
    if text is None:
        return None
    candidate = text.strip()
    if not _NUMBER.match(candidate):
        return None
    try:
        return float(candidate)
    except ValueError:  # pragma: no cover - the regex already admits only floats
        return None


def flatten(root: Node) -> list[tuple[str, int, str | None, float | None]]:
    """Every leaf and every attribute, as `(path, ordinal, text, number)`.

    Paths start below the root. Container elements contribute only their
    attributes; a leaf contributes its text (None when nil or empty), and so
    does an empty container that is explicitly nil, because "reported as
    nothing" is itself a fact.
    """
    counters: dict[str, int] = {}
    out: list[tuple[str, int, str | None, float | None]] = []

    def emit(path: str, text: str | None) -> None:
        ordinal = counters.get(path, 0)
        counters[path] = ordinal + 1
        out.append((path, ordinal, text, _num(text)))

    def walk(node: Node, prefix: str) -> None:
        for child in node.children:
            path = f"{prefix}/{child.tag}" if prefix else child.tag
            for name, value in child.attrs.items():
                emit(f"{path}@{name}", value.strip() or None)
            if not child.children:
                emit(path, child.value())
            else:
                walk(child, path)

    walk(root, "")
    return out


# ------------------------------------------------------------- small helpers


def _text(node: Node | None, path: str | None = None) -> str | None:
    target = node.find(path) if (node is not None and path) else node
    return target.value() if target is not None else None


def _number(node: Node | None, path: str | None = None) -> float | None:
    return _num(_text(node, path))


def _attr(node: Node | None, path: str, name: str) -> float | None:
    target = node.find(path) if node is not None else None
    if target is None:
        return None
    return _num(target.attrs.get(name))


def _int(value: float | None) -> int | None:
    return int(value) if value is not None else None


def _sum(values: list[float | None]) -> float | None:
    present = [value for value in values if value is not None]
    return sum(present) if present else None


def _flag(text: str | None) -> int | None:
    folded = (text or "").strip().casefold()
    if folded in {"sim", "s", "true", "yes"}:
        return 1
    if folded in {"não", "nao", "n", "false", "no"}:
        return 0
    return None


def _month(text: str | None) -> str | None:
    """`2026-10-01` -> `2026-10`. Anything else passes through unchanged."""
    if text and re.match(r"^\d{4}-\d{2}-\d{2}", text):
        return text[:7]
    return text


# ------------------------------------------------------------------ curation


_DISTRIBUTION_EVENTS = frozenset({"Rendimento", "Amortizacao"})


def _distribution_events(root: Node) -> Iterator[tuple[Node, str | None, str | None]]:
    """`(event, isin, ticker)` for every event of a distribution notice, in order.

    Two layouts are measured (RBIR11, 2022 and 2023 onwards). The current one
    wraps each security in a `<Provento>` carrying `CodISIN`/`CodNegociacao`,
    with the events inside. The older one puts `<Rendimento>`/`<Amortizacao>`
    straight under `<InformeRendimentos>` and names no security at all.
    """
    body = root.find("InformeRendimentos")
    if body is None:
        return
    for node in body.children:
        if node.tag == "Provento":
            isin = _text(node, "CodISIN")
            ticker = _text(node, "CodNegociacao")
            for event in node.children:
                if event.tag not in {"CodISIN", "CodNegociacao"}:
                    yield event, isin, ticker
        elif node.tag in _DISTRIBUTION_EVENTS:
            yield node, None, None


def _event_amount(event: Node) -> float | None:
    # `ValorProvento` today, `ValorProventoCota` in the older layout; failing
    # both, the first numeric `Valor*` rather than dropping the event.
    for path in ("ValorProvento", "ValorProventoCota"):
        amount = _number(event, path)
        if amount is not None:
            return amount
    for child in event.children:
        if child.tag.startswith("Valor") and _number(child) is not None:
            return _number(child)
    return None


def _event_period(event: Node) -> str | None:
    # The older layout splits the period from its year (`1º Semestre` + `Ano`).
    period = _text(event, "PeriodoReferencia")
    year = _text(event, "Ano")
    if period and year and year not in period:
        return f"{period} {year}"
    return period or year


def distributions(root: Node, filing: Filing) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for event, isin, ticker in _distribution_events(root):
        # An empty element is the form's way of saying "none": the older
        # layout files `<Amortizacao tipo=""/>` on every notice without one.
        if not event.children:
            continue
        amortization_type = (
            (event.attrs.get("tipo") or "").strip() or None
            if event.tag == "Amortizacao"
            else None
        )
        rows.append(
            {
                "document_id": filing.document_id,
                "version": filing.version,
                "ordinal": len(rows),
                "fundosnet_id": filing.fundosnet_id,
                "kind": event.tag,
                "amortization_type": amortization_type,
                "isin": isin,
                "ticker": ticker,
                "base_date": _text(event, "DataBase"),
                "payment_date": _text(event, "DataPagamento"),
                "amount": _event_amount(event),
                "reference_period": _event_period(event),
                "tax_exempt": _flag(_text(event, "RendimentoIsentoIR")),
                "approval_act": _text(event, "AtoSocietarioAprovacao"),
            }
        )
    return rows


def monthly(root: Node, filing: Filing) -> list[dict[str, Any]]:
    body = root.find("InformeMensal")
    if body is None:
        return []
    assets = body.find("InformacoesAtivo")
    invested = assets.find("TotalInvestido") if assets else None
    liquidity_node = assets.find("TotalNecessidadesLiq") if assets else None
    real_estate_node = invested.find("DireitosBensImoveis") if invested else None
    holders = body.find("Cotistas")

    return [
        {
            "document_id": filing.document_id,
            "version": filing.version,
            "fundosnet_id": filing.fundosnet_id,
            "competence": _month(_text(root, "DadosGerais/Competencia")) or filing.reference_date,
            "total_assets": _number(body, "Resumo/Ativo"),
            "net_equity": _number(body, "Resumo/PatrimonioLiquido"),
            "units": _number(body, "Resumo/NumCotasEmitidas"),
            "nav_per_unit": _number(body, "Resumo/ValorPatrCotas"),
            "admin_fee_pct": _number(body, "Resumo/DespesasTxAdministracao"),
            "custodian_fee_pct": _number(body, "Resumo/DespesasAgCustodiante"),
            "effective_return_pct": _attr(body, "Resumo/RentEfetivaMensal", "total"),
            "patrimonial_return_pct": _number(body, "Resumo/RentEfetivaMensal/RentPatrimonialMes"),
            "dividend_yield_pct": _number(body, "Resumo/RentEfetivaMensal/DividendYieldMes"),
            "amortization_pct": _number(body, "Resumo/AmortizAcoesCotas"),
            "holders_total": _int(_num(holders.attrs.get("total"))) if holders else None,
            "holders_date": holders.attrs.get("data_informacao") if holders else None,
            "holders_individuals": _int(_number(holders, "PessoaFisica")) if holders else None,
            "liquidity": _sum([_number(c) for c in liquidity_node.children])
            if liquidity_node
            else None,
            "real_estate": _sum([_number(c) for c in real_estate_node.children])
            if real_estate_node
            else None,
            "real_estate_securities": _sum(
                [_number(invested, tag) for tag in REAL_ESTATE_SECURITIES]
            )
            if invested
            else None,
            "fii_shares": _number(invested, "FII") if invested else None,
            "receivables_rent": _number(assets, "ValoresReceber/Alugueis") if assets else None,
            "income_to_distribute": _number(body, "InformacoesPassivo/RendimentosDistribuir"),
            "total_liabilities": _number(body, "InformacoesPassivo/TotalPassivo"),
        }
    ]


def quarterly_properties(root: Node, filing: Filing) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    holdings = root.find("InformeTrimestral/InfoTipoAtivo/DireitosReaisImoveis/Imoveis")
    if holdings is None:
        return rows
    for category in holdings.children:
        for listing in category.children:
            if not listing.tag.startswith("Lst"):
                continue
            for item in listing.children:
                rows.append(
                    {
                        "document_id": filing.document_id,
                        "version": filing.version,
                        "ordinal": len(rows),
                        "fundosnet_id": filing.fundosnet_id,
                        "reference_date": filing.reference_date,
                        "category": category.tag,
                        "name": _text(item, "Nome"),
                        "address": _text(item, "Endereco"),
                        "area": _number(item, "Area"),
                        "units": _number(item, "NumUnidades"),
                        "vacancy_pct": _number(item, "PercentVacancia"),
                        "delinquency_pct": _number(item, "PercentInadimplencia"),
                        "revenue_share_pct": _number(item, "PercentReceitasFII"),
                    }
                )
    return rows


def quarterly_receivables(root: Node, filing: Filing) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    financial = root.find("InformeTrimestral/InfoTipoAtivo/AtivosFinanceiros")
    if financial is None:
        return rows
    for asset_class in financial.children:
        for entry in asset_class.children:
            if not entry.children:
                continue
            issuer = next(
                (
                    _text(entry, tag)
                    for tag in ("Companhia", "Nome", "Sociedade", "Fundo", "Emissor")
                    if _text(entry, tag)
                ),
                None,
            )
            rows.append(
                {
                    "document_id": filing.document_id,
                    "version": filing.version,
                    "ordinal": len(rows),
                    "fundosnet_id": filing.fundosnet_id,
                    "reference_date": filing.reference_date,
                    "asset_class": asset_class.tag,
                    "issuer": issuer,
                    "issuer_cnpj": _text(entry, "CNPJ"),
                    "issue": _text(entry, "Emissao"),
                    "series": _text(entry, "Serie"),
                    "quantity": _number(entry, "Quantidade"),
                    "value": _number(entry, "Valor"),
                }
            )
    return rows


def quarterly_result(root: Node, filing: Filing) -> list[dict[str, Any]]:
    body = root.find("InformeTrimestral")
    if body is None:
        return []
    statements = body.find("DemonstracoesContabilFinanc")
    distribution = body.find("DistrResultadoAcumulado")
    if statements is None and distribution is None:
        return []
    real_estate = "AtivosImobiliarios"
    expenses = "OutrasReceitasDespesas"
    quarter = "ResultadoTrimestralLiquido"
    financial = "financeiro"
    return [
        {
            "document_id": filing.document_id,
            "version": filing.version,
            "fundosnet_id": filing.fundosnet_id,
            "reference_date": filing.reference_date,
            "rental_income": _attr(
                statements, f"{real_estate}/PropriedadesInvest/ReceitasAlugueis", "financeiro"
            ),
            "real_estate_result": _attr(
                statements, f"{real_estate}/ResultadoLiquidoTotal", "financeiro"
            ),
            "securities_result": _attr(
                statements, f"{real_estate}/TVM/ResultadoLiquido", "financeiro"
            ),
            "liquidity_result": _attr(statements, "RecursosLiquidez/ResultadoLiquido", financial),
            "expenses_total": _attr(statements, f"{expenses}/Total", financial),
            "admin_fee": _attr(statements, f"{expenses}/TaxaAdministracao", financial),
            "quarter_result_accounting": _attr(statements, quarter, "contabil"),
            "quarter_result_financial": _attr(statements, quarter, financial),
            "accumulated_financial_result": _number(distribution, "ResultadoFinanLiqAcumulado"),
            "distributable_minimum": _number(distribution, "PercentResultFinanLiqAcumulado"),
            "declared_income": _number(distribution, "RendimentosDeclarados"),
            "income_paid_in_advance": _number(distribution, "RendimentosPagosAntec"),
            "income_payable": _number(distribution, "RendimentoPagar"),
            # H: a list of parcels, each carrying its amount in an attribute.
            "retained_income": _sum(
                [
                    _num(parcel.attrs.get("valor"))
                    for parcel in distribution.findall("ParcelasRendimentosRetidos/Parcela")
                ]
            )
            if distribution is not None
            else None,
        }
    ]


def annual(root: Node, filing: Filing) -> list[dict[str, Any]]:
    body = root.find("InformeAnual")
    if body is None:
        return []
    fees = "RemuneracaoAdministrador"
    bands = body.find("DistribuicaoCotistas")
    up_to_5 = None
    above_5 = None
    individuals = None
    if bands is not None and bands.children:
        first, *rest = bands.children
        up_to_5 = _int(_num(first.attrs.get("numCotistas")))
        above_5 = _int(_sum([_num(band.attrs.get("numCotistas")) for band in rest]))
        weighted = [
            (_num(band.attrs.get("percDetidoRelTotal")), _num(band.attrs.get("percDetidoPF")))
            for band in bands.children
        ]
        individuals = _sum(
            [share * pf for share, pf in weighted if share is not None and pf is not None]
        )
    return [
        {
            "document_id": filing.document_id,
            "version": filing.version,
            "fundosnet_id": filing.fundosnet_id,
            "reference_date": filing.reference_date,
            "manager": _text(body, "PrestadoresServicos/Gestor/Nome"),
            "custodian": _text(body, "PrestadoresServicos/Custodiante/Nome"),
            "auditor": _text(body, "PrestadoresServicos/AuditorIndependente/Nome"),
            "admin_fee_paid": _number(body, f"{fees}/ValorPagoAno"),
            "admin_fee_pct_equity": _number(body, f"{fees}/PercentPatrimonioContabil"),
            "admin_fee_pct_market": _number(body, f"{fees}/PercentPatrimonioValorMercado"),
            "holders_up_to_5pct": up_to_5,
            "holders_above_5pct": above_5,
            "individuals_share_pct": individuals,
            "assets_book_value": _sum(
                [_number(asset, "Valor") for asset in body.findall("ValorContabilAtivos/Ativo")]
            ),
            "result_analysis": _text(body, "AnaliseAdministrador/ResultadoFundo"),
            "economic_outlook": _text(body, "AnaliseAdministrador/ConjunturaEconomica"),
            "next_period_outlook": _text(body, "AnaliseAdministrador/PerspectivaPeriodoSeguinte"),
        }
    ]


CURATORS: dict[FilingKind, tuple[tuple[str, Any], ...]] = {
    FilingKind.DISTRIBUTION: (("distributions", distributions),),
    FilingKind.MONTHLY: (("monthly", monthly),),
    FilingKind.QUARTERLY: (
        ("quarterly_properties", quarterly_properties),
        ("quarterly_result", quarterly_result),
        ("quarterly_receivables", quarterly_receivables),
    ),
    FilingKind.ANNUAL: (("annual", annual),),
}


def curate(root: Node, filing: Filing) -> dict[str, list[dict[str, Any]]]:
    """The curated rows one filing contributes, keyed by table. Pure."""
    return {table: extract(root, filing) for table, extract in CURATORS[filing.kind]}


def unknown_sections(root: Node, kind: FilingKind) -> list[str]:
    body_tag, known = KNOWN_SECTIONS[kind]
    body = root.find(body_tag)
    if body is None:
        return [f"<missing {body_tag}>"]
    return sorted({child.tag for child in body.children} - known)


def distribution_codes(root: Node) -> list[tuple[str | None, str | None]]:
    """`(CodISIN, CodNegociacao)` for every Provento in a distribution notice."""
    return [
        (_text(provento, "CodISIN"), _text(provento, "CodNegociacao"))
        for provento in root.findall("InformeRendimentos/Provento")
    ]


# ------------------------------------------------------------------- applying


def apply(repo: HistoryRepo, filing: Filing, content: bytes) -> Node:
    """Re-derive one filing's facts and curated rows from its raw XML.

    Curated rows are written only for a live filing; a retired one keeps its
    facts (they are what the raw XML said) but contributes nothing to the
    series. The caller owns the transaction.
    """
    root = parse_tree(content)
    unknown = unknown_sections(root, filing.kind)
    if unknown:
        log.info(
            "structured filing carries sections this parser does not curate; kept as facts",
            extra={
                "document_id": filing.document_id,
                "kind": filing.kind.value,
                "sections": unknown,
            },
        )
    repo.replace_facts(filing.identity, flatten(root))
    repo.clear_curated(filing.identity)
    if filing.live:
        for table, rows in curate(root, filing).items():
            repo.insert_curated(table, rows)
    repo.set_parsed(filing.identity, PARSER_VERSION)
    return root
