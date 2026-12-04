"""Number formatting for the emails. The currency is the tenant's (TenantDataTable.CurrencyCode)."""

from __future__ import annotations

import math


def _missing(value) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value))


def fmt_number(value, decimals: int = 0) -> str:
    """Format like the reference email: '.' for thousands, ',' for decimals."""
    if _missing(value):
        return "–"
    text = f"{float(value):,.{decimals}f}"
    if decimals:
        text = text.rstrip("0").rstrip(".")
    return text.replace(",", "\0").replace(".", ",").replace("\0", ".")


def fmt_money(value, currency: str) -> str:
    return f"{fmt_number(value, 0)} {currency}"


def fmt_change(pct, current=None) -> tuple[str, str]:
    """Return (label, direction) for a week-over-week percent change.

    The procedure returns NULL when the previous week was 0: that's "new" activity,
    unless this week is also 0 or has no value (e.g. no check-outs, so no average),
    in which case there's nothing to compare.
    """
    if _missing(pct):
        if current is not None and (_missing(current) or float(current) == 0):
            return "–", "flat"
        return "new", "flat"
    # :.2f, the same rounding and decimal point the LLM sees, so tiles and commentary agree.
    pct = round(float(pct), 2)
    if pct == 0:
        return "0.00%", "flat"
    sign = "+" if pct > 0 else "-"
    return f"{sign}{abs(pct):.2f}%", "up" if pct > 0 else "down"
