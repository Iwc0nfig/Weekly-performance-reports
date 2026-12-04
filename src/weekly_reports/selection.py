"""Decide who gets which report, and build manager team summaries.

Pure functions over the procedure's DataFrame (one row per user).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

# KPIs summed for a team.
SUM_KPIS = ("Checkouts", "Checkins", "UpsellRevenue", "UpsellRentalDays", "WalkIns")
AVG_KPIS = ("AvgCheckoutMinutes",)
ALL_KPIS = SUM_KPIS + AVG_KPIS
# A user is "all zero" when every one of these is 0 (NULL counts as 0). The
# ChangePercent columns don't count, so a -100% week (active last week, idle now) gets no email.
ZERO_RULE_COLS = (
    "Checkouts", 
    "Checkins", 
    "UpsellRevenue", 
    "UpsellRentalDays", 
    "WalkIns",
)


def has_activity(df: pd.DataFrame) -> pd.Series:
    return df[list(ZERO_RULE_COLS)].fillna(0).ne(0).any(axis=1)


def user_reports(df: pd.DataFrame) -> pd.DataFrame:
    """Active users with at least one non-zero KPI, busiest first."""
    mask = df["IsActive"].astype(bool) & has_activity(df)
    return df[mask].sort_values("Checkouts", ascending=False, kind="stable")


@dataclass
class TeamReport:
    manager: pd.Series
    members: pd.DataFrame  # everyone the figures cover, active and inactive (a manager's direct reports)
    breakdown: pd.DataFrame  # members with any activity this week
    active_count: int
    inactive_count: int
    totals: dict[str, float]
    changes: dict[str, float | None] | None  # None when the data has no Previous* columns
    # Only for a manager of managers (a director), whose members are everyone under them: one team per manager
    # under them (that manager and everyone under them), plus their own direct reports who manage nobody (a team
    # whose manager is the director). Empty for a plain manager.
    teams: list[TeamReport] = field(default_factory=list)


def _pct(current: float, previous: float) -> float | None:
    if pd.isna(previous) or previous == 0:
        return None
    return (current - previous) * 100.0 / abs(previous)


def _team_totals(members: pd.DataFrame, prefix: str = "") -> dict[str, float]:
    totals = {k: float(members[prefix + k].fillna(0).sum()) for k in SUM_KPIS}
    for k in AVG_KPIS:
        totals[k] = float(members[prefix + k].mean())  # mean skips NaN; NaN if none
    return totals


def _team(manager: pd.Series, members: pd.DataFrame, teams: list[TeamReport] | None = None) -> TeamReport:
    totals = _team_totals(members)
    changes = None
    if all(f"Previous{k}" in members.columns for k in ALL_KPIS):
        previous = _team_totals(members, prefix="Previous")
        changes = {k: _pct(totals[k], previous[k]) for k in ALL_KPIS}
    active = members["IsActive"].astype(bool)
    return TeamReport(
        manager=manager,
        members=members,
        breakdown=members[has_activity(members)].sort_values("Checkouts", ascending=False, kind="stable"),
        active_count=int(active.sum()),
        inactive_count=int((~active).sum()),
        totals=totals,
        changes=changes,
        teams=teams or [],
    )


def _under(df: pd.DataFrame, manager_id) -> set:
    """Ids of everyone under the manager, at any depth. Ids already seen are skipped, so a loop in the data ends."""
    ids: set = set()
    level = {manager_id}
    while level:
        level = set(df.loc[df["ManagerUserId"].isin(level), "EmployeeUserId"]) - ids - {manager_id}
        ids |= level
    return ids


def _busiest_first(reports: list[TeamReport]) -> list[TeamReport]:
    return sorted(reports, key=lambda t: t.totals["Checkouts"], reverse=True)


def manager_reports(df: pd.DataFrame) -> list[TeamReport]:
    """One report per active manager with any activity below them, busiest first.

    A plain manager's covers their direct reports. A manager of managers (a director) gets one
    over everyone under them, at any depth, split into teams (TeamReport.teams).
    """
    managers = set(df["ManagerUserId"].dropna())
    reports = []
    for manager_id, direct in df.dropna(subset=["ManagerUserId"]).groupby("ManagerUserId"):
        manager_rows = df[df["EmployeeUserId"] == manager_id]
        if manager_rows.empty or not bool(manager_rows.iloc[0]["IsActive"]):
            continue
        manager = manager_rows.iloc[0]
        leads = direct["EmployeeUserId"].isin(managers)
        if leads.any():
            teams = [
                _team(lead, df[df["EmployeeUserId"].isin(_under(df, lead["EmployeeUserId"]) | {lead["EmployeeUserId"]})])
                for _, lead in direct[leads].iterrows()
            ]
            if not leads.all():
                teams.append(_team(manager, direct[~leads]))
            report = _team(manager, df[df["EmployeeUserId"].isin(_under(df, manager_id))], _busiest_first(teams))
        else:
            report = _team(manager, direct)
        if not report.breakdown.empty:
            reports.append(report)
    return _busiest_first(reports)
