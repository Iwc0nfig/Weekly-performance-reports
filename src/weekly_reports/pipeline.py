"""One weekly run: data -> CSV -> per-report LLM commentary -> HTML -> send -> record."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx
import pandas as pd

from .llm import CommentaryError
from .render import director_email, manager_email, team_label, user_email
from .selection import ALL_KPIS, TeamReport, manager_reports, user_reports
from .wheels_api import WheelsApiError


@dataclass
class Outcome:
    kind: str  # "user" | "manager" | "director" (a manager of managers)
    employee_id: int
    name: str
    status: str  # "sent" | "rendered" | "skipped" | "failed"
    detail: str = ""


_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def valid_email(addr) -> bool:
    """Shape check only. The source DB can hold placeholders such as '@'."""
    return isinstance(addr, str) and bool(_EMAIL.match(addr.strip()))


def addresses(value) -> list[str]:
    """A CC/BCC field: addresses separated by ; or , (NULL = none). Invalid parts are dropped, because Wheels Next
    would fail the whole email on one."""
    if not isinstance(value, str):
        return []
    return [a.strip() for a in re.split(r"[;,]", value) if valid_email(a)]


def _num(value) -> float | None:
    if value is None or pd.isna(value):
        return None
    return round(float(value), 2)


def _day(value):
    return pd.Timestamp(value).date()


def _week(row) -> dict:
    return {"Start": str(_day(row["ReportingWeekStart"])), "End": str(_day(row["ReportingWeekEnd"]))}


def _figures(row) -> dict:
    return {
        "KPIs": {k: _num(row[k]) for k in ALL_KPIS},
        "ChangePercent": {k: _num(row[f"{k}ChangePercent"]) for k in ALL_KPIS},
    }


def _previous_week(row) -> dict | None:
    """Last week's commentary for this person (sproc_get_ai_data's pw* columns), or None before there is one."""
    observations = row.get("pwcommentary")
    if not isinstance(observations, str):  # NULL until a week of theirs has been processed
        return None
    try:
        recommendations = json.loads(row["pwrecommendations"])  # record_report stores a JSON list
    except (TypeError, ValueError):
        recommendations = row["pwrecommendations"]
    return {
        "Start": str(_day(row["pwdatefrom"])),
        "End": str(_day(row["pwdateto"])),
        "Observations": observations,
        "Recommendations": recommendations,
    }


def user_payload(row: pd.Series, currency: str) -> dict:
    """What the LLM sees. No contact details."""
    payload = {"ReportType": "user", "Week": _week(row), "Currency": currency, **_figures(row)}
    previous = _previous_week(row)
    if previous:
        payload["PreviousWeek"] = previous
    return payload


def manager_payload(team: TeamReport, currency: str) -> dict:
    return {
        "ReportType": "manager",
        "Week": _week(team.manager),
        "Currency": currency,
        "ActiveEmployees": team.active_count,
        "InactiveEmployees": team.inactive_count,
        "TeamTotals": {k: _num(v) for k, v in team.totals.items()},
        "TeamChangePercent": None if team.changes is None else {k: _num(v) for k, v in team.changes.items()},
        "Employees": [
            {"Name": e["EmployeeFullName"], "Active": bool(e["IsActive"]), **_figures(e)}
            for _, e in team.breakdown.iterrows()
        ],
    }


def _team_figures(team: TeamReport) -> dict:
    return {
        "ActiveEmployees": team.active_count,
        "InactiveEmployees": team.inactive_count,
        "Totals": {k: _num(v) for k, v in team.totals.items()},
        "ChangePercent": None if team.changes is None else {k: _num(v) for k, v in team.changes.items()},
    }


def director_payload(team: TeamReport, currency: str) -> dict:
    """A manager of managers: the figures of everyone under them and of each team. No per-employee list: the
    commentary compares teams."""
    return {
        "ReportType": "director",
        "Week": _week(team.manager),
        "Currency": currency,
        **_team_figures(team),
        "Teams": [{"Team": team_label(team, t), **_team_figures(t)} for t in team.teams],
    }


def run(
    fetch: Callable[[], pd.DataFrame],
    *,
    llm,
    mailer,
    recorder: Callable[..., None],
    email_to: str | None,
    currency: str,
    out_dir: Path,
    dry_run: bool,
    users: int = 0,
    managers: int = 0,
    defer: datetime | None = None,
    logo_url: str | None = None,
    logo_size: tuple[int, int] | None = None,
    brand_name: str = "",
    cc: str | None = None,
    bcc: str | None = None,
) -> list[Outcome]:
    """users / managers = max reports of each kind (0 = all); managers counts the director reports too.

    email_to: a test redirect; every email goes there with a "Test copy" banner. None = each person's own address.

    cc / bcc: copied on every email instead of the table's. Without them, a run with email_to copies nobody, and one
    without copies the CC/BCC of each person's row (the manager's own row for a manager report).

    currency: the tenant's (TenantDataTable.CurrencyCode); the revenue figures are already in it.

    logo_url / logo_size / brand_name: the tenant's logo (its link and display size) and company name, shown in
    every email.

    recorder(employee_id, commentary): fills the person's row with the report sent to them, or with commentary None
    when they got no email. A real run records every row; a dry run records none.
    """
    df = fetch()
    week_start = _day(df["ReportingWeekStart"].iloc[0])
    out_dir = Path(out_dir)
    html_dir = out_dir / "html"
    html_dir.mkdir(parents=True, exist_ok=True)
    # Same DataFrame feeds the CSV and the emails; the CSV is for people, not re-read here.
    df.to_csv(out_dir / f"weekly_performance_{week_start}.csv", index=False, encoding="utf-8-sig")

    teams = manager_reports(df)
    people = user_reports(df)
    if managers:
        teams = teams[:managers]
    if users:
        people = people.head(users)

    # Each person has one row to record in: a manager who also gets a user report this run has that one stored.
    user_ids = {int(uid) for uid in people["EmployeeUserId"]}
    jobs = [("director" if t.teams else "manager", t.manager, t) for t in teams]
    jobs += [("user", row, None) for _, row in people.iterrows()]
    outcomes = []
    recorded = set()  # people whose row this run has already tried to record
    for kind, person, team in jobs:
        outcome = Outcome(kind, int(person["EmployeeUserId"]), person["EmployeeFullName"], "")
        outcomes.append(outcome)
        intended = person["EmployeeEmail"]
        if not email_to and not valid_email(intended):
            outcome.status, outcome.detail = "skipped", "no valid email"
            continue
        to = email_to or intended.strip()
        if kind == "director":
            payload = director_payload(team, currency)
        else:
            payload = manager_payload(team, currency) if team else user_payload(person, currency)
        try:
            commentary = llm.commentary(payload, role=kind)
        except (CommentaryError, httpx.HTTPError) as e:
            outcome.status, outcome.detail = "failed", f"LLM: {e}"
            continue
        # The source holds '@' instead of real addresses (GDPR), so that is expected, not an error. The
        # address may also be the redirect itself (the procedure writes it into every row): then leave it out.
        banner = None
        if email_to:
            shown = valid_email(intended) and intended.strip() != email_to
            banner = person["EmployeeFullName"] + (f" <{intended.strip()}>" if shown else "")
        brand = {"test_recipient": banner, "logo_url": logo_url, "logo_size": logo_size, "brand_name": brand_name}
        if kind == "director":
            subject, html = director_email(team, commentary, currency, **brand)
        elif team:
            subject, html = manager_email(team, commentary, currency, **brand)
        else:
            subject, html = user_email(person, commentary, currency, **brand)
        (html_dir / f"{outcome.employee_id}_{kind}.html").write_text(html, encoding="utf-8")
        if dry_run:
            outcome.status = "rendered"
            continue
        # The table's CC/BCC may be real people, so a test run (email_to) copies only the cc/bcc it was given.
        row_cc, row_bcc = (None, None) if email_to else (person.get("cc"), person.get("bcc"))
        try:
            mailer.send_email(to, subject, html, defer=defer, cc=addresses(cc or row_cc), bcc=addresses(bcc or row_bcc))
        except (httpx.HTTPError, WheelsApiError) as e:
            outcome.status, outcome.detail = "failed", f"send: {e}"
            continue
        outcome.status = "sent"
        if kind != "user" and outcome.employee_id in user_ids:
            outcome.detail = "not recorded: their row holds their user report"
            continue
        recorded.add(outcome.employee_id)
        try:
            recorder(outcome.employee_id, commentary)
        except Exception as e:  # the email is out; report the missing record rather than abort the run
            outcome.detail = f"sent but not recorded: {e}"
    if dry_run:
        return outcomes
    # sproc_update_aiuserdatatable fills a row only while it's the person's one unprocessed row, so a row left
    # unprocessed blocks their record next week. Everyone who got no email (the rules, the limits, a failure) is
    # recorded too, without commentary and without asking the LLM.
    for _, person in df.iterrows():
        employee_id = int(person["EmployeeUserId"])
        if employee_id in recorded:
            continue
        try:
            recorder(employee_id, None)
        except Exception as e:
            outcomes.append(Outcome("user", employee_id, person["EmployeeFullName"], "failed", f"no email; not recorded: {e}"))
    return outcomes
