"""Render the user and manager emails. Every figure comes from the DataFrame."""

from __future__ import annotations

import re

import pandas as pd
from jinja2 import Environment, PackageLoader, select_autoescape

from .llm import Commentary
from .logos import FOOTER_LOGO_SIZE, FOOTER_LOGO_URL
from .money import fmt_change, fmt_money, fmt_number
from .selection import TeamReport

_env = Environment(loader=PackageLoader("weekly_reports", "templates"), autoescape=select_autoescape(["html"]))
# On every cell: Outlook desktop doesn't inherit font-family into nested tables.
_env.globals["F"] = "Segoe UI,Arial,Helvetica,sans-serif"
_env.globals["footer_logo"] = (FOOTER_LOGO_URL, FOOTER_LOGO_SIZE)  # our own logo, the same in every email

# (column, tile label, table header, kind). For check-out time, lower is better.
KPIS = [
    ("Checkouts", "Check-outs", "Check-outs", "count"),
    ("Checkins", "Check-ins", "Check-ins", "count"),
    ("UpsellRevenue", "Upsell revenue", "Upsell revenue", "money"),
    ("UpsellRentalDays", "Upsell rental days", "Upsell days", "days"),
    ("WalkIns", "Walk-ins", "Walk-ins", "count"),
    ("AvgCheckoutMinutes", "Avg. check-out time", "Avg. check-out", "minutes"),
]
_LOWER_IS_BETTER = {"AvgCheckoutMinutes"}
_COLORS = {"good": "#1a7f4b", "bad": "#b3261e", "flat": "#4b5563"}
_TINTS = {"good": "#e6f4ec", "bad": "#fbe9e7", "flat": "#eef0f3"}
_ACCENTS = {"good": "#1a7f4b", "bad": "#b3261e", "flat": "#cbd2dc"}
_RENTALS_ONLY = "It covers rental activity only."
_ARROWS = {"up": "▲", "down": "▼", "flat": ""}

_TAG = re.compile(r"<([a-z]+)\b([^>]*)>")
_TEXT_COLOR = re.compile(r"(?<![-\w])color:\s*#([0-9a-fA-F]{6})\b")
_BG_COLOR = re.compile(r'(?:background(?:-color)?:\s*|bgcolor=")#([0-9a-fA-F]{6})\b')


def _lock_colors(html: str) -> str:
    """Keep the light look in Outlook's phone apps, which recolor emails in dark mode and ignore color-scheme.

    Outlook marks recolored elements with data-ogsc (text) / data-ogsb (background); a class per original
    color plus rules on those marks puts the template's own colors back.
    """
    texts: set[str] = set()
    backgrounds: set[str] = set()

    def tag(m: re.Match) -> str:
        attrs = m.group(2)
        cs = {h.lower() for h in _TEXT_COLOR.findall(attrs)}
        bs = {h.lower() for h in _BG_COLOR.findall(attrs)}
        if not cs and not bs:
            return m.group(0)
        texts.update(cs)
        backgrounds.update(bs)
        classes = " ".join([f"lc-c-{h}" for h in sorted(cs)] + [f"lc-b-{h}" for h in sorted(bs)])
        return f'<{m.group(1)}{attrs} class="{classes}">'

    head, sep, body = html.partition("<body")
    body = _TAG.sub(tag, sep + body)
    rules = [f"[data-ogsc] .lc-c-{h},.lc-c-{h}[data-ogsc]{{color:#{h} !important;}}" for h in sorted(texts)]
    # Same mechanism for text and background, so both come back or neither does: a background-image
    # trick would keep the card white even where the text restore fails, leaving light text on white.
    rules += [f"[data-ogsb] .lc-b-{h},.lc-b-{h}[data-ogsb]{{background-color:#{h} !important;}}" for h in sorted(backgrounds)]
    # Own <style> block: a client that rejects these selectors drops only this block.
    head = head.replace("</head>", f"<style>{''.join(rules)}</style>\n</head>")
    return head + body


def _fmt_date(value) -> str:
    return pd.Timestamp(value).strftime("%d/%m/%Y")


def _value(kind: str, value, currency: str) -> str:
    if kind == "money":
        return fmt_money(0 if pd.isna(value) else value, currency)
    if kind == "minutes":
        return "–" if pd.isna(value) else f"{fmt_number(value, 1)} min"
    return fmt_number(0 if pd.isna(value) else value, 1 if kind == "days" else 0)


def _cell(column: str, kind: str, value, pct, currency: str, with_change: bool) -> dict:
    cell = {"value": _value(kind, value, currency), "change": None, "accent": _ACCENTS["flat"]}
    if with_change:
        cell.update(_change(column, pct, value))
    return cell


def _change(column: str, pct, value=None) -> dict:
    label, direction = fmt_change(pct, current=value)
    good = direction == ("down" if column in _LOWER_IS_BETTER else "up")
    tone = "flat" if direction == "flat" else ("good" if good else "bad")
    return {"change": label, "arrow": _ARROWS[direction], "color": _COLORS[tone], "bg": _TINTS[tone], "accent": _ACCENTS[tone]}


def _highlights(changes) -> list[dict]:
    """The biggest improvement and the biggest decline this week (lower check-out time is an improvement)."""
    if changes is None:
        return []
    scored = [
        (-pct if col in _LOWER_IS_BETTER else pct, col, label)
        for col, label, _, _ in KPIS
        if not pd.isna(pct := changes.get(col)) and round(float(pct), 2) != 0
    ]
    out = []
    best = max(scored, key=lambda s: s[0], default=None)
    worst = min(scored, key=lambda s: s[0], default=None)
    if best and best[0] > 0:
        out.append({"title": "Top gain", "label": best[2], **_change(best[1], changes[best[1]])})
    if worst and worst[0] < 0:
        out.append({"title": "To watch", "label": worst[2], **_change(worst[1], changes[worst[1]])})
    return out


def _tiles(values, changes, currency: str) -> list[dict]:
    """values/changes are mappings by KPI column; changes=None hides the change line."""
    return [
        {"label": label, **_cell(col, kind, values[col], (changes or {}).get(col), currency, changes is not None)}
        for col, label, _, kind in KPIS
    ]


def _week(row) -> dict:
    return {
        "week_start": _fmt_date(row["ReportingWeekStart"]),
        "week_end": _fmt_date(row["ReportingWeekEnd"]),
        "prev_start": _fmt_date(row["PreviousWeekStart"]),
        "prev_end": _fmt_date(row["PreviousWeekEnd"]),
    }


def _preheader(tiles: list[dict]) -> str:
    """Inbox preview line: check-outs and upsell revenue, as shown on the tiles."""
    return " · ".join(f"{t['value']} {t['label'].lower()}" for t in (tiles[0], tiles[2]))


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _cells(values, changes, currency: str) -> list[dict]:
    """A table row's KPI cells, like _tiles. A change with nothing to compare ("–") is left out: in a table of many
    rows those dashes are only noise."""
    cells = [_cell(col, kind, values[col], (changes or {}).get(col), currency, changes is not None) for col, *_, kind in KPIS]
    for c in cells:
        if c["change"] == "–":
            c["change"] = None
    return cells


def _station(row) -> str | None:
    """The employee's station (WorkingStation), or None when the procedure gives none."""
    value = row.get("workingstation")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _employees(team: TeamReport, currency: str) -> list[dict]:
    """Rows of a team's employee table: the members with activity, busiest first."""
    return [
        {
            "name": e["EmployeeFullName"],
            "active": bool(e["IsActive"]),
            "station": _station(e),
            "cells": _cells(e, {col: e[f"{col}ChangePercent"] for col, *_ in KPIS}, currency),
        }
        for _, e in team.breakdown.iterrows()
    ]


def _idle_teams(names: list[str]) -> str | None:
    """One line naming the teams without activity, instead of a table row of zeros each."""
    if not names:
        return None
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return f"No recorded activity this week in the team{'' if len(names) == 1 else 's'} of {listed}."


OWN_TEAM = "Your direct reports"


def team_label(director: TeamReport, team: TeamReport) -> str:
    """One of a director's teams: the name of the manager it's under, or OWN_TEAM for the director's own direct
    reports who manage nobody."""
    if team.manager["EmployeeUserId"] == director.manager["EmployeeUserId"]:
        return OWN_TEAM
    return team.manager["EmployeeFullName"]


def user_email(
    row: pd.Series,
    commentary: Commentary,
    currency: str,
    test_recipient: str | None = None,
    logo_url: str | None = None,
    logo_size: tuple[int, int] | None = None,
    brand_name: str = "",
) -> tuple[str, str]:
    week = _week(row)
    subject = f"Your Weekly Rental Performance Statistics {week['week_start']} - {week['week_end']}"
    changes = {col: row[f"{col}ChangePercent"] for col, *_ in KPIS}
    tiles = _tiles(row, changes, currency)
    html = _env.get_template("user.html").render(
        subject=subject,
        first_name=row["EmployeeFirstName"] or row["EmployeeFullName"],
        intro=f"Here is your summary for the week {week['week_start']} – {week['week_end']}. {_RENTALS_ONLY}",
        preheader=_preheader(tiles),
        highlights=_highlights(changes),
        tiles=tiles,
        show_change_note=True,
        commentary=commentary,
        test_recipient=test_recipient,
        logo_url=logo_url,
        logo_size=logo_size,
        brand_name=brand_name,
        **week,
    )
    return subject, _lock_colors(html)


def manager_email(
    team: TeamReport,
    commentary: Commentary,
    currency: str,
    test_recipient: str | None = None,
    logo_url: str | None = None,
    logo_size: tuple[int, int] | None = None,
    brand_name: str = "",
) -> tuple[str, str]:
    mgr = team.manager
    week = _week(mgr)
    subject = f"Your Team's Weekly Rental Performance {week['week_start']} - {week['week_end']}"
    headcount = (
        f"Your team has {_plural(team.active_count, 'active employee')} "
        f"and {_plural(team.inactive_count, 'inactive employee')}."
    )
    employees = _employees(team, currency)
    tiles = _tiles(team.totals, team.changes, currency)
    html = _env.get_template("manager.html").render(
        subject=subject,
        first_name=mgr["EmployeeFirstName"] or mgr["EmployeeFullName"],
        intro=f"Here is your team's summary for the week {week['week_start']} – {week['week_end']}. {_RENTALS_ONLY} {headcount}",
        preheader=f"{_preheader(tiles)} · {team.active_count} active, {team.inactive_count} inactive",
        highlights=_highlights(team.changes),
        tiles=tiles,
        show_change_note=team.changes is not None,
        columns=["Employee"] + [header for _, _, header, _ in KPIS],
        employees=employees,
        idle_count=len(team.members) - len(team.breakdown),
        commentary=commentary,
        test_recipient=test_recipient,
        logo_url=logo_url,
        logo_size=logo_size,
        brand_name=brand_name,
        **week,
    )
    return subject, _lock_colors(html)


def director_email(
    team: TeamReport,
    commentary: Commentary,
    currency: str,
    test_recipient: str | None = None,
    logo_url: str | None = None,
    logo_size: tuple[int, int] | None = None,
    brand_name: str = "",
) -> tuple[str, str]:
    """A manager of managers: totals for everyone under them, their own direct reports, then a row per team of the
    managers under them and each of those teams' employees."""
    mgr = team.manager
    week = _week(mgr)
    subject = f"Your Teams' Weekly Rental Performance {week['week_start']} - {week['week_end']}"
    headcount = (
        f"Your teams have {_plural(team.active_count, 'active employee')} "
        f"and {_plural(team.inactive_count, 'inactive employee')}."
    )
    # Their own direct reports aren't a team: they get a section of their own, outside the team table.
    own, rows, idle, sections = None, [], [], []
    for t in team.teams:  # busiest first
        name = team_label(team, t)
        if name == OWN_TEAM:
            # Their totals end the table: the LLM gets them as a team and may quote them.
            own = {
                "employees": _employees(t, currency),
                "total": {"name": "Total", "active": True, "cells": _cells(t.totals, t.changes, currency)},
                "idle_count": len(t.members) - len(t.breakdown),
            }
        elif t.breakdown.empty:
            idle.append(name)
        else:
            rows.append({"name": name, "active": bool(t.manager["IsActive"]), "cells": _cells(t.totals, t.changes, currency)})
            sections.append(
                {
                    "title": f"Team of {name}",
                    "employees": _employees(t, currency),
                    "idle_count": len(t.members) - len(t.breakdown),
                }
            )
    tiles = _tiles(team.totals, team.changes, currency)
    headers = [header for _, _, header, _ in KPIS]
    html = _env.get_template("director.html").render(
        subject=subject,
        first_name=mgr["EmployeeFirstName"] or mgr["EmployeeFullName"],
        intro=f"Here is the summary of your teams for the week {week['week_start']} – {week['week_end']}. {_RENTALS_ONLY} {headcount}",
        preheader=f"{_preheader(tiles)} · {_plural(len(rows) + len(idle), 'team')}",
        highlights=_highlights(team.changes),
        tiles=tiles,
        show_change_note=team.changes is not None,
        own=own,
        team_columns=["Team"] + headers,
        team_rows=rows,
        idle_teams=_idle_teams(idle),
        columns=["Employee"] + headers,
        sections=sections,
        commentary=commentary,
        test_recipient=test_recipient,
        logo_url=logo_url,
        logo_size=logo_size,
        brand_name=brand_name,
        **week,
    )
    return subject, _lock_colors(html)
