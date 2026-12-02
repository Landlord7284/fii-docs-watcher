"""Number and date formatting for cards and reports, in the source's convention.

Everything a reader sees in a card or report follows the Brazilian forms it
mirrors: `1.234,56`, `0,0905%`, `14/12/2026`, `10/2026`. Machine output (the
CSV) uses the same decimal comma, because its reader is a Brazilian
spreadsheet, but never a thousands separator.

Missing values print as an em dash rather than zero, for the same reason the
parser stores NULL rather than 0: "not reported" and "nothing" are different
statements, and a reader must be able to tell them apart.
"""

from __future__ import annotations

DASH = "—"


def br(value: float | None, digits: int = 2) -> str:
    """`1234567.891` -> `1.234.567,89`."""
    if value is None:
        return DASH
    text = f"{value:,.{digits}f}"
    return text.replace(",", "\0").replace(".", ",").replace("\0", ".")


def money(value: float | None, *, digits: int = 2) -> str:
    return DASH if value is None else f"R$ {br(value, digits)}"


def big_money(value: float | None) -> str:
    """Large amounts at a readable scale: R$ 4,60 bi, R$ 31,0 mi, R$ 12,5 mil."""
    if value is None:
        return DASH
    magnitude = abs(value)
    if magnitude >= 1e9:
        return f"R$ {br(value / 1e9, 2)} bi"
    if magnitude >= 1e6:
        return f"R$ {br(value / 1e6, 1)} mi"
    if magnitude >= 1e3:
        return f"R$ {br(value / 1e3, 1)} mil"
    return money(value)


def pct(value: float | None, *, digits: int = 2) -> str:
    """A fraction as a percentage: 0.000905 -> 0,09% (digits=4: 0,0905%)."""
    return DASH if value is None else f"{br(value * 100, digits)}%"


def pp(value: float | None, *, digits: int = 2) -> str:
    """A change in a fraction, in percentage points, signed."""
    if value is None:
        return DASH
    sign = "+" if value >= 0 else ""
    return f"{sign}{br(value * 100, digits)} p.p."


def integer(value: float | None) -> str:
    return DASH if value is None else br(round(value), 0)


def number(value: float | None, *, digits: int = 2) -> str:
    return br(value, digits)


def change(current: float | None, previous: float | None) -> str:
    """Relative change between two values, signed: +1,23%."""
    if current is None or previous in (None, 0):
        return DASH
    assert previous is not None
    delta = (current / previous - 1) * 100
    return f"{'+' if delta >= 0 else ''}{br(delta, 2)}%"


def date_br(value: str | None) -> str:
    """`2026-12-14` (or a datetime prefix) -> `14/12/2026`; `2026-10` -> `10/2026`."""
    if not value:
        return DASH
    text = value.strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return f"{text[8:10]}/{text[5:7]}/{text[:4]}"
    if len(text) == 7 and text[4] == "-":
        return f"{text[5:7]}/{text[:4]}"
    return text


def cnpj(value: str | None) -> str:
    digits = "".join(c for c in (value or "") if c.isdigit())
    if len(digits) != 14:
        return value or DASH
    return f"{digits[:2]}.{digits[2:5]}.{digits[5:8]}/{digits[8:12]}-{digits[12:]}"


def yes_no(value: str | None) -> str:
    text = (value or "").strip().lower()
    return {"true": "Sim", "false": "Não", "s": "Sim", "n": "Não"}.get(text, value or DASH)
