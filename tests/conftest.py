import math

import pandas as pd
import pytest

WEEK = {
    "ReportingWeekStart": "2026-11-16",
    "ReportingWeekEnd": "2026-11-22",
    "PreviousWeekStart": "2026-11-09",
    "PreviousWeekEnd": "2026-11-15",
}

NAN = math.nan


def _row(uid, mgr, active, kpis, first=None, pct=NAN, station=None):
    first = first or f"User{uid}"
    co, ci, rev, days, walk, avg = kpis
    return {
        "EmployeeUserId": uid,
        "ManagerUserId": mgr,
        "EmployeeEmail": f"user{uid}@example.com",
        "EmployeeFirstName": first,
        "EmployeeFullName": f"{first} Last{uid}",
        "workingstation": station,  # WorkingStation: may be NULL
        "IsActive": active,
        "Checkouts": co,
        "CheckoutsChangePercent": pct,
        "Checkins": ci,
        "CheckinsChangePercent": pct,
        "UpsellRevenue": rev,
        "UpsellRevenueChangePercent": pct,
        "UpsellRentalDays": days,
        "UpsellRentalDaysChangePercent": pct,
        "WalkIns": walk,
        "WalkInsChangePercent": pct,
        "AvgCheckoutMinutes": avg,
        "AvgCheckoutMinutesChangePercent": pct,
        **WEEK,
    }


ZERO = (0, 0, 0.0, 0.0, 0, NAN)


@pytest.fixture
def report_df():
    """Small stand-in for the procedure result (as db.fetch_ai_data returns it).

    1  active manager with own KPIs, team = 2, 3, 4
    2  active, non-zero, reports to 1, works at station ATH01
    3  inactive, non-zero, reports to 1, no station
    4  active, all zero, reports to 1
    5  active manager, no own KPIs, team = 6 (all zero) -> no manager email
    6  active, all zero, reports to 5
    7  active, non-zero, no manager
    8  inactive manager, team = 9 (non-zero) -> no manager email
    9  active, non-zero, reports to 8
    """
    rows = [
        _row(1, NAN, True, (10, 8, 500.0, 4.0, 2, 3.0), first="Maria", pct=20.0),
        _row(2, 1, True, (140, 90, 14120.0, 220.0, 50, 2.5), first="Nikos", pct=-26.0, station="ATH01"),
        _row(3, 1, False, (5, 5, 100.0, 0.0, 1, 4.0)),
        _row(4, 1, True, ZERO),
        _row(5, NAN, True, ZERO),
        _row(6, 5, True, ZERO),
        _row(7, NAN, True, (3, 2, 10.0, 0.0, 0, 1.0)),
        _row(8, NAN, False, ZERO),
        _row(9, 8, True, (1, 1, 0.0, 0.0, 1, 2.0)),
    ]
    df = pd.DataFrame(rows)
    df["ManagerUserId"] = df["ManagerUserId"].astype("Int64")
    return df


@pytest.fixture
def org_df(report_df):
    """report_df under two levels of managers of managers (directors): 12 -> 10 -> 1 -> 2, 3, 4.

    10  active director, no own KPIs, reports to 12: direct reports 1 and 5 (managers) and 11
    11  active, non-zero, reports to 10, manages nobody, works at station HER03
    12  active director, no own KPIs: direct reports 10 (a director) and 13
    13  active, all zero, reports to 12, manages nobody
    1 and 5 report to 10; 7, 8 and 9 are as in report_df.
    """
    df = report_df.copy()
    df.loc[df["EmployeeUserId"].isin([1, 5]), "ManagerUserId"] = 10
    extra = pd.DataFrame(
        [
            _row(10, 12, True, ZERO, first="Eleni"),
            _row(11, 10, True, (7, 3, 50.0, 1.0, 1, 2.0), station="HER03"),
            _row(12, NAN, True, ZERO, first="Kostas"),
            _row(13, 12, True, ZERO),
        ]
    )
    df = pd.concat([df, extra], ignore_index=True)
    df["ManagerUserId"] = df["ManagerUserId"].astype("Int64")
    return df
