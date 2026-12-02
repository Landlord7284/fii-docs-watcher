"""The regulatory forms, line by line, as the source renders them.

A reader of these filings knows them by the form Fundos.NET shows -- ANEXO
39-I for the Informe Mensal -- so the evolution reports reproduce that form:
the same numbered lines, in the same order, under the same labels, in
Portuguese. Each line names the XML path its value comes from, as stored in
the `facts` table.

The labels below are Portuguese by the project's standard: what the reader
reads follows the source, while the engine stays English. They are the
source's own form vocabulary, quoted verbatim, never identifiers.

The form is the reading order, not the boundary of what is shown. A value the
XML carries that no line below maps (a field from an older or newer layout)
still reaches the report under its raw path, and a `legacy` line is shown only
for the competences whose layout still had it -- so a layout change is visible
and never silently drops a number.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Fmt(StrEnum):
    MONEY = "money"  # 5.044.065.551,18
    UNITS = "units"  # 28.204.047,0000
    NAV = "nav"  # 163,177960
    PCT = "pct"  # a fraction, shown as 0,0905%
    INT = "int"  # 311.413
    DATE = "date"  # 30/10/2026
    TEXT = "text"
    BOOL = "bool"  # Sim / Não


@dataclass(frozen=True)
class Line:
    code: str
    label: str
    path: str | None
    fmt: Fmt = Fmt.MONEY
    level: int = 0
    bold: bool = False
    legacy: bool = False


@dataclass(frozen=True)
class Section:
    title: str
    lines: tuple[Line, ...]
    value_header: str = ""


_G = "DadosGerais/"
_C = "InformeMensal/Cotistas/"
_R = "InformeMensal/Resumo/"
_A = "InformeMensal/InformacoesAtivo/"
_I = _A + "TotalInvestido/"
_P = "InformeMensal/InformacoesPassivo/"

# The identification block, for the most recent competence. Its lines also go
# to the CSV per competence, since a classification can change over time.
MONTHLY_HEADER: tuple[Line, ...] = (
    Line("", "Nome do Fundo/Classe", _G + "NomeFundo", Fmt.TEXT),
    Line("", "CNPJ do Fundo/Classe", _G + "CNPJFundo", Fmt.TEXT),
    Line("", "Data de Funcionamento", _G + "DataFuncionamento", Fmt.DATE),
    Line("", "Público Alvo", _G + "PublicoAlvo", Fmt.TEXT),
    Line("", "Código ISIN", _G + "CodigoISIN", Fmt.TEXT),
    Line("", "Quantidade de cotas emitidas", _G + "QtdCotasEmitidas", Fmt.UNITS),
    Line("", "Fundo/Classe Exclusivo?", _G + "FundoExclusivo", Fmt.BOOL),
    Line(
        "",
        "Cotistas possuem vínculo familiar ou societário familiar?",
        _G + "VinculoFamiliarCotistas",
        Fmt.BOOL,
    ),
    Line("", "Classificação", _G + "Autorregulacao/Classificacao", Fmt.TEXT),
    Line("", "Subclassificação", _G + "Autorregulacao/Subclassificacao", Fmt.TEXT),
    Line("", "Mandato", _G + "Autorregulacao/Mandato", Fmt.TEXT, legacy=True),
    Line("", "Gestão", _G + "Autorregulacao/TipoGestao", Fmt.TEXT),
    Line("", "Segmento de Atuação", _G + "Autorregulacao/SegmentoAtuacao", Fmt.TEXT),
    Line("", "Prazo de Duração", _G + "PrazoDuracao", Fmt.TEXT),
    Line("", "Data do Prazo de Duração", _G + "DataPrazoDuracao", Fmt.DATE),
    Line("", "Encerramento do exercício social", _G + "EncerramentoExercicio", Fmt.TEXT),
    Line("", "Nome do Administrador", _G + "NomeAdministrador", Fmt.TEXT),
    Line("", "CNPJ do Administrador", _G + "CNPJAdministrador", Fmt.TEXT),
    Line("", "Site", _G + "Site", Fmt.TEXT),
    Line("", "E-mail", _G + "Email", Fmt.TEXT),
)

# Derived header values: the form shows one word where the XML has flags.
MARKET_FLAGS = {"Bolsa": "Bolsa", "MBO": "MBO", "MB": "MB"}
ADMIN_ENTITY_FLAGS = {"BVMF": "BM&FBOVESPA", "CETIP": "CETIP"}

_HOLDER_TYPES = (
    ("Pessoa física", "PessoaFisica"),
    ("Pessoa jurídica não financeira", "PJNaoFinanceira"),
    ("Banco comercial", "BancoComercial"),
    ("Corretora ou distribuidora", "CorretoraDistribuidora"),
    ("Outras pessoas jurídicas financeiras", "OutrasPJFinanceiras"),
    ("Investidores não residentes", "InvestidoresNaoResidentes"),
    ("Entidade aberta de previdência complementar", "EntidadeAbertaPrevCompl"),
    ("Entidade fechada de previdência complementar", "EntidadeFechadaPrevCompl"),
    ("Regime próprio de previdência dos servidores públicos", "RegimeProprioPrev"),
    ("Sociedade seguradora ou resseguradora", "SociedadeSeguradora"),
    ("Sociedade de capitalização e de arrendamento mercantil", "SociedadeCapArrendMercantil"),
    ("Fundos de investimento imobiliário", "FundosInvImobiliario"),
    ("Outros fundos de investimento", "OutrosFundosInv"),
    (
        "Cotistas de distribuidores do fundo (distribuição por conta e ordem)",
        "CotistasDistFundo",
    ),
    ("Outros tipos de cotistas não relacionados", "OutrosTiposCotistas"),
)

MONTHLY: tuple[Section, ...] = (
    Section(
        "Cotistas",
        (
            Line(
                "",
                "Data da Informação sobre detalhamento do número de cotistas",
                "InformeMensal/Cotistas@data_informacao",
                Fmt.DATE,
                bold=True,
            ),
            Line("", "Número de cotistas", "InformeMensal/Cotistas@total", Fmt.INT, bold=True),
            *(Line("", label, _C + tag, Fmt.INT, level=1) for label, tag in _HOLDER_TYPES),
        ),
    ),
    Section(
        "Resumo",
        (
            Line("1", "Ativo \u2013 R$", _R + "Ativo", bold=True),
            Line("2", "Patrimônio Líquido \u2013 R$", _R + "PatrimonioLiquido", bold=True),
            Line("3", "Número de Cotas Emitidas", _R + "NumCotasEmitidas", Fmt.UNITS, bold=True),
            Line(
                "4",
                "Valor Patrimonial das Cotas \u2013 R$",
                _R + "ValorPatrCotas",
                Fmt.NAV,
                bold=True,
            ),
            Line(
                "5",
                "Despesas com a taxa de administração em relação ao patrimônio líquido do mês (%)",
                _R + "DespesasTxAdministracao",
                Fmt.PCT,
                bold=True,
            ),
            Line(
                "6",
                "Despesas com o agente custodiante em relação ao patrimônio líquido do mês (%)",
                _R + "DespesasAgCustodiante",
                Fmt.PCT,
                bold=True,
            ),
            Line(
                "7",
                "Rentabilidade Efetiva Mensal (%)",
                _R + "RentEfetivaMensal@total",
                Fmt.PCT,
                bold=True,
            ),
            Line(
                "7.1",
                "Rentabilidade Patrimonial do Mês de Referência (%)",
                _R + "RentEfetivaMensal/RentPatrimonialMes",
                Fmt.PCT,
                level=1,
            ),
            Line(
                "7.2",
                "Dividend Yield do Mês de Referência (%)",
                _R + "RentEfetivaMensal/DividendYieldMes",
                Fmt.PCT,
                level=1,
            ),
            Line(
                "8",
                "Amortizações de cotas do Mês de Referência (%)",
                _R + "AmortizAcoesCotas",
                Fmt.PCT,
                bold=True,
            ),
        ),
    ),
    Section(
        "Informações do Ativo",
        (
            Line(
                "9",
                "Total mantido para as Necessidades de Liquidez (art. 46, § único, ICVM 472/08)",
                _A + "TotalNecessidadesLiq@total",
                bold=True,
            ),
            Line("9.1", "Disponibilidades", _A + "TotalNecessidadesLiq/Disponibilidades", level=1),
            Line("9.2", "Títulos Públicos", _A + "TotalNecessidadesLiq/TitulosPublicos", level=1),
            Line("9.3", "Títulos Privados", _A + "TotalNecessidadesLiq/TitulosPrivados", level=1),
            Line(
                "9.4", "Fundos de Renda Fixa", _A + "TotalNecessidadesLiq/FundosRendaFixa", level=1
            ),
            Line("10", "Total investido", _A + "TotalInvestido@total", bold=True),
            Line(
                "10.1",
                "Direitos reais sobre bens imóveis",
                _I + "DireitosBensImoveis@total",
                level=1,
                bold=True,
            ),
            Line("10.1.1", "Terrenos", _I + "DireitosBensImoveis/Terrenos", level=2),
            Line(
                "10.1.2",
                "Imóveis para Renda Acabados",
                _I + "DireitosBensImoveis/ImoveisRendaAcabados",
                level=2,
            ),
            Line(
                "10.1.3",
                "Imóveis para Renda em Construção",
                _I + "DireitosBensImoveis/ImoveisRendaConstrucao",
                level=2,
            ),
            Line(
                "10.1.4",
                "Imóveis para Venda Acabados",
                _I + "DireitosBensImoveis/ImoveisVendaAcabados",
                level=2,
            ),
            Line(
                "10.1.5",
                "Imóveis para Venda em Construção",
                _I + "DireitosBensImoveis/ImoveisVendaConstrucao",
                level=2,
            ),
            Line(
                "10.1.6",
                "Outros direitos reais",
                _I + "DireitosBensImoveis/OutrosDireitosReais",
                level=2,
            ),
            Line("10.2", "Ações", _I + "Acoes", level=1),
            Line("10.3", "Debêntures", _I + "Debentures", level=1),
            Line(
                "10.4",
                "Bônus de Subscrição, seus cupons, direitos, recibos de subscrição e "
                "certificados de desdobramentos",
                _I + "BonusSubscricao",
                level=1,
            ),
            Line(
                "10.5",
                "Certificados de Depósitos de Valores Mobiliários",
                _I + "CertificadosDepositoValMob",
                level=1,
            ),
            Line(
                "",
                "Cédulas de Debêntures (layout anterior)",
                _I + "CedulasDebentures",
                level=1,
                legacy=True,
            ),
            Line("10.6", "Fundo de Ações (FIA)", _I + "FIA", level=1),
            Line("10.7", "Fundo de Investimento em Participações (FIP)", _I + "FIP", level=1),
            Line("10.8", "Fundo de Investimento Imobiliário (FII)", _I + "FII", level=1),
            # The source's tag is spelled FDIC; the form's line is FIDC.
            Line(
                "10.9", "Fundo de Investimento em Direitos Creditórios (FIDC)", _I + "FDIC", level=1
            ),
            Line("10.10", "Outras cotas de Fundos de Investimento", _I + "OutrasCotasFI", level=1),
            Line("10.11", "Notas Promissórias", _I + "NotasPromissorias", level=1),
            Line("10.12", "Notas Comerciais", _I + "NotasComerciais", level=1),
            Line(
                "10.13",
                "Ações de Sociedades cujo único propósito se enquadra entre as atividades "
                "permitidas aos FII",
                _I + "AcoesSociedadesAtivFII",
                level=1,
            ),
            Line(
                "10.14",
                "Cotas de Sociedades que se enquadre entre as atividades permitidas aos FII",
                _I + "CotasSociedadesAtivFII",
                level=1,
            ),
            Line(
                "10.15",
                "Certificados de Potencial Adicional de Construção (CEPAC)",
                _I + "CEPAC",
                level=1,
            ),
            Line(
                "10.16",
                'Certificado de Recebíveis Imobiliários "CRI" (se FIAGRO, Certificado de '
                'Recebíveis do Agronegócio "CRA")',
                _I + "CriCra",
                level=1,
            ),
            Line("10.17", "Letras Hipotecárias", _I + "LetrasHipotecarias", level=1),
            Line(
                "10.18",
                'Letras de Crédito Imobiliário "LCI" (se FIAGRO, Letras de Crédito do '
                'Agronegócio "LCA")',
                _I + "LciLca",
                level=1,
            ),
            Line("10.19", "Letra Imobiliária Garantida (LIG)", _I + "LIG", level=1),
            Line("10.20", "Outros Valores Mobiliários", _I + "OutrosValoresMobliarios", level=1),
            Line("11", "Valores a Receber", _A + "ValoresReceber@total", bold=True),
            Line("11.1", "Contas a Receber por Aluguéis", _A + "ValoresReceber/Alugueis", level=1),
            Line(
                "11.2",
                "Contas a Receber por Venda de Imóveis",
                _A + "ValoresReceber/VendaImoveis",
                level=1,
            ),
            Line("11.3", "Outros Valores a Receber", _A + "ValoresReceber/OutrosValores", level=1),
        ),
        value_header="Valor (R$)",
    ),
    Section(
        "Informações do Passivo",
        (
            Line("12", "Rendimentos a distribuir", _P + "RendimentosDistribuir", bold=True),
            Line("13", "Taxa de administração a pagar", _P + "TxAdministracaoPagar", bold=True),
            Line("14", "Taxa de performance a pagar", _P + "TxPerformancePagar", bold=True),
            Line(
                "15",
                "Obrigações por aquisição de imóveis",
                _P + "ObrigacoesAquisicaoImov",
                bold=True,
            ),
            Line(
                "16", "Adiantamento por venda de imóveis", _P + "AdiantamentoVendaImov", bold=True
            ),
            Line(
                "17", "Adiantamento de valores de aluguéis", _P + "AdiantamentoAlugueis", bold=True
            ),
            Line(
                "18",
                "Obrigações por securitização de recebíveis",
                _P + "ObrigacoesSecRecebiveis",
                bold=True,
            ),
            Line(
                "19",
                "Instrumentos financeiros derivativos",
                _P + "InstrumentosFinanceirosDeriv",
                bold=True,
            ),
            Line("20", "Provisões para contingências", _P + "ProvisoesContigencias", bold=True),
            Line("21", "Outros valores a pagar", _P + "OutrosValoresPagar", bold=True),
            Line(
                "22",
                "Provisões por garantias prestadas (fiança, aval, aceite ou outra coobrigação)",
                _P + "ProvisoesGarantias",
                bold=True,
            ),
            Line("", "Total dos Passivos", _P + "TotalPassivo", bold=True),
        ),
        value_header="Valor (R$)",
    ),
    Section(
        "Informações adicionais",
        (
            Line(
                "23",
                "Valor total dos imóveis objeto de ônus reais",
                _P + "TotalImoveisOnus",
                bold=True,
            ),
            Line(
                "24",
                "Valor total das garantias prestadas com operacões da classe",
                _P + "TotalGarantiasClasse",
                bold=True,
            ),
            Line(
                "25",
                "Valor total das garantias prestadas com operações de cotistas "
                "(art. 32, § 3º, Anexo normativo III)",
                _P + "TotalGarantiasCotistas",
                bold=True,
            ),
        ),
    ),
)

# The body below which unmapped values are looked for. Identification fields
# outside the header list are not numbers anyone tracks, and are left out.
MONTHLY_BODY = "InformeMensal/"


def mapped_paths(sections: tuple[Section, ...], header: tuple[Line, ...] = ()) -> set[str]:
    paths = {line.path for line in header if line.path}
    for section in sections:
        paths.update(line.path for line in section.lines if line.path)
    return paths
