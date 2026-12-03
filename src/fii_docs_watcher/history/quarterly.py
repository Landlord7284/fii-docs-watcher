"""The parts of ANEXO 39-II that are a snapshot, drawn under the form on a card.

The quarterly's fixed lines (lease maturities, indices, the result statement,
the distribution of the result) are a series and live in `forms.QUARTERLY`.
Everything here is a *list*: the properties and their tenants, land, every
class of financial asset, acquisitions and disposals, guaranteed yield, and
the free-text items. None of it has an identity that survives from one quarter
to the next -- property names are free text, repeated within one filing and
rewritten between filings -- so it is shown as the filing states it and never
compared with another quarter.

The lists are read from the stored raw XML, not from `facts`: flattening loses
which tenant belongs to which property, since ordinals count across the whole
document. The raw XML is in the history database, so a card still reads
nothing else.

Columns follow whatever leaves the filing's items carry, in their order, under
the form's label where one is known and the XML tag otherwise. A layout that
adds a field shows it rather than dropping it.
"""

from __future__ import annotations

from collections.abc import Callable

from . import evolution, fmt
from .parse import Node, parse_tree

# The form's section for each list, and where its items are.
_IMOVEIS = "InformeTrimestral/InfoTipoAtivo/DireitosReaisImoveis/"
_FIN = "InformeTrimestral/InfoTipoAtivo/AtivosFinanceiros/"
_AQ = "InformeTrimestral/AquisicoesAlienacoes/"
_GAR = "InformeTrimestral/OutrasInfo/RentabilidadeGarantida/"
_RENDA = _IMOVEIS + "Imoveis/ImoveisRendaAcabados/"

LISTS: tuple[tuple[str, str], ...] = (
    ("1.1.1 Terrenos", _IMOVEIS + "Terrenos/*"),
    ("1.1.2.1.1 Relação de Imóveis para renda acabados", _RENDA + "Lst*/*"),
    (
        "1.1.2.1.3 Outros indexadores",
        _RENDA + "DistrContratosIndexador/OutrosIndicadores/*",
    ),
    (
        "1.1.2.1.5 Características contratuais individualizadas por imóvel relevante",
        _RENDA + "CaractContratuaisIndividual/*",
    ),
    (
        "1.1.2.2 Imóveis para renda em construção",
        _IMOVEIS + "Imoveis/ImoveisRendaConstrucao/Lst*/*",
    ),
    ("1.1.2.3 Imóveis para Venda Acabados", _IMOVEIS + "Imoveis/ImoveisVendaAcabados/Lst*/*"),
    (
        "1.1.2.4 Imóveis para Venda em Construção",
        _IMOVEIS + "Imoveis/ImoveisVendaConstrucao/Lst*/*",
    ),
    ("1.1.3 Outros Direitos reais Sobre Bens Imóveis", _IMOVEIS + "OutrosDireitosReais/*"),
    ("1.2.1 Fundos de Investimento Imobiliário - FII", _FIN + "FII/*"),
    (
        "1.2.2 Certificado de Recebíveis Imobiliários (CRI) / Certificado de Recebíveis do "
        "Agronegócio (CRA)",
        _FIN + "CriCra/*",
    ),
    ("1.2.3 Letras de Crédito Imobiliário (LCI)", _FIN + "LciLca/*"),
    ("1.2.4 Letra Imobiliária Garantida (LIG)", _FIN + "LIG/*"),
    ("1.2.5 Certificado de Potencial Adicional de Construção (CEPAC)", _FIN + "CEPAC/*"),
    ("1.2.6 Ações", _FIN + "Acoes/*"),
    (
        "1.2.7 Ações de Sociedades cujo o único propósito se enquadra entre as atividades "
        "permitidas aos FII",
        _FIN + "AcoesSocFII/*",
    ),
    (
        "1.2.8 Cotas de Sociedades que se enquadre entre as atividades permitidas aos FII",
        _FIN + "CotasSocFII/*",
    ),
    ("1.2.9 Fundo de Investimento em Ações (FIA)", _FIN + "FIA/*"),
    ("1.2.10 Fundo de Investimento em Participações (FIP)", _FIN + "FIP/*"),
    ("1.2.11 Fundo de Investimento em Direitos Creditórios (FIDC)", _FIN + "FIDC/*"),
    ("1.2.12 Outras cotas de Fundos de Investimento", _FIN + "OutrasCotasFI/*"),
    ("1.2.13 Outros Ativos Financeiros", _FIN + "OutrosAtivosFinanceiros/*"),
    ("2.1.1 Terrenos: aquisições realizadas no trimestre", _AQ + "Terrenos/Aquisicoes/*"),
    ("2.1.2 Terrenos: alienações realizadas no trimestre", _AQ + "Terrenos/Alienacoes/*"),
    ("2.2.1 Imóveis: aquisições realizadas no trimestre", _AQ + "Imoveis/Aquisicoes/*"),
    ("2.2.2 Imóveis: alienações realizadas no trimestre", _AQ + "Imoveis/Alienacoes/*"),
    ("3.1.1 Relação de Ativos sujeitos à garantia de rentabilidade", _GAR + "AtivosGarantiaRent/*"),
    (
        "3.1.2 Rentabilidade efetiva no período sob a vigência de garantia",
        _GAR + "RentEfetivaVigGarantia/*",
    ),
    (
        "H Parcelas de rendimentos retidos",
        "InformeTrimestral/DistrResultadoAcumulado/ParcelasRendimentosRetidos/*",
    ),
)

TEXTS: tuple[tuple[str, str], ...] = (
    (
        "1.1.2.1.4 Principais características contratuais comuns",
        _RENDA + "CaractContratuaisComuns",
    ),
    (
        "1.1.2.1.6 Políticas de contratação de seguros (imóveis para renda acabados)",
        _RENDA + "PoliticaContratacaoSeguro",
    ),
    (
        "1.1.2.2 Justificativa do desempenho (imóveis para renda em construção)",
        _IMOVEIS + "Imoveis/ImoveisRendaConstrucao/JustificativaDesempenho",
    ),
    (
        "1.1.2.2 Políticas de contratação de seguros (imóveis para renda em construção)",
        _IMOVEIS + "Imoveis/ImoveisRendaConstrucao/PoliticaContratacaoSeguro",
    ),
    (
        "1.1.2.3 Políticas de contratação de seguros (imóveis para venda acabados)",
        _IMOVEIS + "Imoveis/ImoveisVendaAcabados/PoliticaContratacaoSeguro",
    ),
    (
        "1.1.2.4 Justificativa do desempenho (imóveis para venda em construção)",
        _IMOVEIS + "Imoveis/ImoveisVendaConstrucao/JustificativaDesempenho",
    ),
    (
        "1.1.2.4 Políticas de contratação de seguros (imóveis para venda em construção)",
        _IMOVEIS + "Imoveis/ImoveisVendaConstrucao/PoliticaContratacaoSeguro",
    ),
)

# The form's column headers, where the XML tag is not self-explanatory.
LABELS = {
    "Nome": "Nome",
    "Endereco": "Endereço",
    "Area": "Área (m²)",
    "NumUnidades": "Nº de unidades ou lojas",
    "OutrasCaractRelevantes": "Outras características relevantes",
    "PercentVacancia": "% de Vacância",
    "PercentInadimplencia": "% de Inadimplência (a partir de 90 dias de atraso)",
    "PercentReceitasFII": "% em relação às receitas do FII",
    "Inquilinos": "Setores dos inquilinos com mais de 10% das receitas do imóvel "
    "(% receitas do imóvel / % receitas do FII)",
    "Companhia": "Companhia",
    "Sociedade": "Sociedade",
    "Fundo": "Fundo",
    "Emissor": "Emissor",
    "NomeAtivo": "Ativo",
    "CNPJ": "CNPJ",
    "Emissao": "Emissão",
    "Serie": "Série",
    "Quantidade": "Quantidade",
    "Valor": "Valor (R$)",
    "valor": "Valor (R$)",
    "DataAquisicao": "Data de aquisição",
    "DataAlienacao": "Data de alienação",
    "PercentTotalInvestido": "% em relação ao total investido",
    "PercentPL": "% em relação ao PL",
    "Categoria": "Categoria (Renda ou Venda)",
    "Garantidor": "Garantidor",
    "PercentGarantidoRel": "% garantido relativo",
    "PrincipaisCaractGarantia": "Principais características da garantia",
    "MesReferencia": "Mês de Referência",
    "RentEfetivaFIIMes": "Rentabilidade efetiva do FII no mês (%)",
    "RentAufAusenciaGarantia": "Rentabilidade auferida na hipótese de ausência de garantia (%)",
    "NomeOuEndereco": "Imóvel (nome, ou endereço, caso não possua um nome)",
    "CaractContratuais": "Características contratuais",
    "nome": "Indexador",
    "percentReceitaImovel": "% em relação às receitas de imóveis para renda acabados",
    "percentReceitasFII": "% em relação às receitas do FII",
}

# Free text: wide columns.
_WIDE = {
    "Nome",
    "Endereco",
    "OutrasCaractRelevantes",
    "Inquilinos",
    "Companhia",
    "Sociedade",
    "Fundo",
    "Emissor",
    "NomeAtivo",
    "PrincipaisCaractGarantia",
    "NomeOuEndereco",
    "CaractContratuais",
}


def _matches(node: Node, pattern: str) -> list[Node]:
    """Nodes at a `/`-path where a step may end in `*` (a prefix) or be `*`."""
    nodes = [node]
    for part in pattern.split("/"):
        if part.endswith("*"):
            prefix = part[:-1]
            nodes = [c for n in nodes for c in n.children if c.tag.startswith(prefix)]
        else:
            nodes = [c for n in nodes for c in n.children if c.tag == part]
    return nodes


def _number(text: str | None) -> float | None:
    try:
        return float(text) if text is not None else None
    except ValueError:
        return None


def _format(tag: str, text: str | None) -> str:
    if text is None:
        return ""
    folded = tag.lower()
    number = _number(text)
    if folded == "cnpj":
        return fmt.cnpj(text)
    if folded.startswith("data"):
        return fmt.date_br(text)
    if number is not None and (folded.startswith("percent") or folded.startswith("rent")):
        return fmt.pct(number, digits=4)
    if number is not None and tag == "NumUnidades":
        return fmt.integer(number)
    if number is not None and tag in {"Area", "Quantidade", "Valor", "valor"}:
        return fmt.br(number, 2)
    return text


def _tenants(node: Node) -> str:
    lines = []
    for tenant in node.children:
        sector = tenant.find("SetorAtuacao")
        own = tenant.find("PercentReceitaImovel")
        fund = tenant.find("PercentReceitasFII")
        lines.append(
            f"{(sector.value() if sector else None) or fmt.DASH}: "
            f"{_format('Percent', own.value() if own else None) or fmt.DASH} / "
            f"{_format('Percent', fund.value() if fund else None) or fmt.DASH}"
        )
    return "\n".join(lines)


def _fields(item: Node) -> list[tuple[str, str]]:
    """`(tag, shown value)` for an item's attributes and children, in order."""
    out = [(name, _format(name, value.strip() or None)) for name, value in item.attrs.items()]
    for child in item.children:
        if child.tag == "Inquilinos":
            out.append((child.tag, _tenants(child)))
        elif child.children:
            out.append(
                (
                    child.tag,
                    "; ".join(
                        f"{LABELS.get(g.tag, g.tag)}: {_format(g.tag, g.value())}"
                        for g in child.children
                        if g.value()
                    ),
                )
            )
        else:
            out.append((child.tag, _format(child.tag, child.value())))
    if not out and item.value():
        out.append((item.tag, item.value() or ""))
    return out


def snapshot(root: Node) -> list[tuple[str, list[str], list[list[str]], list[bool]]]:
    """Every non-empty position list: title, headers, rows, which columns are numbers."""
    tables = []
    for title, pattern in LISTS:
        items = [item for item in _matches(root, pattern) if item.children or item.attrs]
        if not items:
            continue
        records = [_fields(item) for item in items]
        tags: list[str] = []
        for record in records:
            for tag, _ in record:
                if tag not in tags:
                    tags.append(tag)
        rows = [[dict(record).get(tag, "") for tag in tags] for record in records]
        if not any(any(cell for cell in row) for row in rows):
            continue
        numeric = [
            tag not in _WIDE and tag.lower() not in {"cnpj", "serie", "emissao"} for tag in tags
        ]
        if "Valor" in tags and len(rows) > 1:
            column = tags.index("Valor")
            total = sum(_number(item_value(item, "Valor")) or 0.0 for item in items)
            rows.append(
                [
                    "Total" if i == 0 else (fmt.br(total, 2) if i == column else "")
                    for i in range(len(tags))
                ]
            )
        tables.append((title, [LABELS.get(tag, tag) for tag in tags], rows, numeric))
    return tables


def item_value(item: Node, tag: str) -> str | None:
    child = item.find(tag)
    return child.value() if child is not None else None


def texts(root: Node) -> list[tuple[str, str]]:
    out = []
    for title, path in TEXTS:
        node = root.find(path)
        value = node.value() if node is not None else None
        if value:
            out.append((title, value))
    return out


def appendix(content: bytes) -> Callable[[evolution._Report], None]:
    """What a quarterly card draws under the form: lists, then free text."""
    root = parse_tree(content)
    tables = snapshot(root)
    blocks = texts(root)

    def draw(pdf: evolution._Report) -> None:
        for title, headers, rows, numeric in tables:
            weights = [3.0 if not right else 1.0 for right in numeric]
            evolution.table(pdf, title, headers, rows, weights, numeric)
        for title, text in blocks:
            evolution.text_block(pdf, title, text)

    return draw
