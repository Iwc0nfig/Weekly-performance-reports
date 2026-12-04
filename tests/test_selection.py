import pytest

from weekly_reports.selection import ZERO_RULE_COLS, manager_reports, user_reports


def test_user_reports_only_active_and_non_zero_busiest_first(report_df):
    ids = list(user_reports(report_df)["EmployeeUserId"])
    # 3 is inactive, 4/5/6/8 are all-zero (8 also inactive); order is check-outs 140, 10, 3, 1
    assert ids == [2, 1, 7, 9]


def test_manager_reports_skip_inactive_manager_and_all_zero_team(report_df):
    teams = manager_reports(report_df)
    # 5 has an all-zero team, 8 is inactive
    assert [t.manager["EmployeeUserId"] for t in teams] == [1]


def test_team_report_covers_all_direct_reports(report_df):
    (team,) = manager_reports(report_df)
    # The headcount includes inactive direct reports: 2 and 4 active, 3 inactive.
    assert (team.active_count, team.inactive_count) == (2, 1)
    # Totals sum every direct report, the manager's own row excluded.
    assert team.totals["Checkouts"] == 145  # 140 + 5 + 0
    assert team.totals["UpsellRevenue"] == pytest.approx(14220.0)
    assert team.totals["AvgCheckoutMinutes"] == pytest.approx((2.5 + 4.0) / 2)
    # The breakdown lists only the members with activity.
    assert list(team.breakdown["EmployeeUserId"]) == [2, 3]
    assert team.changes is None  # the fixture has no Previous* columns


def test_team_changes_from_previous_columns(report_df):
    df = report_df.copy()
    for k in ("Checkouts", "Checkins", "UpsellRevenue", "UpsellRentalDays", "WalkIns", "AvgCheckoutMinutes"):
        df[f"Previous{k}"] = df[k] / 2
    df.loc[df["EmployeeUserId"] == 2, "PreviousWalkIns"] = 0
    df.loc[df["EmployeeUserId"] == 3, "PreviousWalkIns"] = 0
    (team,) = manager_reports(df)
    assert team.changes["Checkouts"] == pytest.approx(100.0)
    assert team.changes["WalkIns"] is None  # previous team total was 0


def test_only_the_five_kpi_values_count_for_all_zero(report_df):
    # Only the 5 KPI values in selection.ZERO_RULE_COLS count, not the
    # ChangePercent columns or AvgCheckoutMinutes. A user with activity last week (-100%) and none this
    # week gets no email, and a team whose only activity was that change gets no manager email.
    df = report_df.copy()
    sel = df["EmployeeUserId"] == 6  # reports to manager 5
    df.loc[sel, ["CheckoutsChangePercent", "AvgCheckoutMinutesChangePercent", "AvgCheckoutMinutes"]] = [-100.0, -100.0, 3.0]
    assert 6 not in set(user_reports(df)["EmployeeUserId"])
    assert [int(t.manager["EmployeeUserId"]) for t in manager_reports(df)] == [1]


# --- Managers of managers (directors) ---


def _by_manager(reports):
    return {int(t.manager["EmployeeUserId"]): t for t in reports}


def _ids(frame):
    return sorted(int(u) for u in frame["EmployeeUserId"])


def test_directors_and_managers_busiest_first(org_df):
    # 10 and 12 both cover 162 check-outs (a tie keeps id order), then plain manager 1 with 145.
    assert [int(t.manager["EmployeeUserId"]) for t in manager_reports(org_df)] == [10, 12, 1]


def test_director_report_is_split_into_teams(org_df):
    reports = _by_manager(manager_reports(org_df))
    d = reports[10]
    # Busiest first: 1 and everyone under her, 10's own direct reports who manage nobody (the team's
    # manager is 10 itself), 5 and everyone under him (no activity, still a team).
    assert [int(t.manager["EmployeeUserId"]) for t in d.teams] == [1, 10, 5]
    assert [_ids(t.members) for t in d.teams] == [[1, 2, 3, 4], [11], [5, 6]]
    assert d.teams[0].totals["Checkouts"] == 155  # a team includes its manager: 1's own 10 + 140 + 5 + 0
    # The director's figures cover everyone below: 1, 2, 4, 5, 6, 11 active; 3 inactive.
    assert d.totals["Checkouts"] == 162 == sum(t.totals["Checkouts"] for t in d.teams)
    assert (d.active_count, d.inactive_count) == (6, 1)
    # 1's own report is unchanged: her direct reports only, no teams.
    assert reports[1].totals["Checkouts"] == 145
    assert reports[1].teams == []


def test_director_above_a_director_sees_everyone_below(org_df):
    # Four levels: 12's team for 10 covers 10 and everyone under 10, at any depth.
    d = _by_manager(manager_reports(org_df))[12]
    assert [int(t.manager["EmployeeUserId"]) for t in d.teams] == [10, 12]
    assert [_ids(t.members) for t in d.teams] == [[1, 2, 3, 4, 5, 6, 10, 11], [13]]
    assert d.totals["Checkouts"] == 162
    assert list(d.breakdown["EmployeeUserId"]) == [2, 1, 11, 3]


def test_director_report_needs_activity_somewhere_below(org_df):
    df = org_df.copy()
    df.loc[df["EmployeeUserId"].isin([1, 3, 11]), list(ZERO_RULE_COLS)] = 0
    # Only 2 had activity, two levels under 10 and three under 12: both directors still get a report.
    assert {int(t.manager["EmployeeUserId"]) for t in manager_reports(df)} == {1, 10, 12}
    df.loc[df["EmployeeUserId"] == 2, list(ZERO_RULE_COLS)] = 0
    assert manager_reports(df) == []  # 7 has no manager; 9's manager 8 is inactive


def test_reporting_loop_does_not_hang(org_df):
    df = org_df.copy()
    df.loc[df["EmployeeUserId"] == 12, "ManagerUserId"] = 1  # a data error: 12 -> 10 -> 1 -> 12
    assert {int(t.manager["EmployeeUserId"]) for t in manager_reports(df)} == {1, 10, 12}
