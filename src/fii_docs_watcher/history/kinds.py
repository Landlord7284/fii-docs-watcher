"""Which listing rows are structured filings, and what each one is called.

Matching is on `tipoDocumento` after stripping, and it is exact. The source
pads the field with stray spaces but has spelled these four names the same way
for as long as they have been measured; a fuzzy match would let a new,
unrelated type ("Informe Mensal Estruturado - Retificação", say) drift into a
table whose columns it does not share. The live contract test pins the names,
so a rename fails loudly rather than emptying the history.
"""

from __future__ import annotations

from enum import StrEnum


class FilingKind(StrEnum):
    DISTRIBUTION = "distribution"
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    ANNUAL = "annual"


# `tipoDocumento`, stripped, exactly as the source spells it.
DOC_TYPES: dict[str, FilingKind] = {
    "Rendimentos e Amortizações": FilingKind.DISTRIBUTION,
    "Informe Mensal Estruturado": FilingKind.MONTHLY,
    "Informe Trimestral Estruturado": FilingKind.QUARTERLY,
    "Informe Anual Estruturado": FilingKind.ANNUAL,
}

# Short human labels, used on cards and in reports.
LABELS: dict[FilingKind, str] = {
    FilingKind.DISTRIBUTION: "Rendimentos e Amortizações",
    FilingKind.MONTHLY: "Informe Mensal",
    FilingKind.QUARTERLY: "Informe Trimestral",
    FilingKind.ANNUAL: "Informe Anual",
}

# Filename component for a card, kept ASCII and short.
FILE_LABELS: dict[FilingKind, str] = {
    FilingKind.DISTRIBUTION: "Rendimentos",
    FilingKind.MONTHLY: "Informe-Mensal",
    FilingKind.QUARTERLY: "Informe-Trimestral",
    FilingKind.ANNUAL: "Informe-Anual",
}


def kind_of(doc_type: str | None) -> FilingKind | None:
    """The filing kind for a listing row's `tipoDocumento`, or None."""
    return DOC_TYPES.get((doc_type or "").strip())
