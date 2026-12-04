import math

import pytest

from weekly_reports.money import fmt_change, fmt_money, fmt_number


def test_fmt_money_matches_reference_style():
    assert fmt_money(14120.4, "CHF") == "14.120 CHF"
    assert fmt_money(0, "EUR") == "0 EUR"


@pytest.mark.parametrize(
    "value,decimals,expected",
    [(1234567, 0, "1.234.567"), (2.83, 1, "2,8"), (220.0, 1, "220"), (math.nan, 1, "–")],
)
def test_fmt_number(value, decimals, expected):
    assert fmt_number(value, decimals) == expected


@pytest.mark.parametrize(
    "pct,expected",
    [
        (17.07, ("+17.07%", "up")),  # same text as the LLM sees (payload rounds to 2 decimals)
        (-7.34, ("-7.34%", "down")),
        (1234.5, ("+1234.50%", "up")),
        (0.001, ("0.00%", "flat")),
        (None, ("new", "flat")),
        (math.nan, ("new", "flat")),
    ],
)
def test_fmt_change(pct, expected):
    assert fmt_change(pct) == expected


def test_fmt_change_without_a_previous_week():
    # The procedure gives NULL when the previous week was 0: "new", unless this week has nothing either.
    assert fmt_change(None, current=5) == ("new", "flat")
    assert fmt_change(None, current=0) == ("–", "flat")
    # Avg. check-out time is NULL when there were no check-outs: nothing to compare, not "new".
    assert fmt_change(math.nan, current=math.nan) == ("–", "flat")
