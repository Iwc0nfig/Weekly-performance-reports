import json
from datetime import date

import pytest

from weekly_reports.config import SETTINGS, Config
from weekly_reports.db import connection_string, fetch_ai_data, fetch_tenant, odbc_driver, record_report
from weekly_reports.llm import Commentary

# Credentials and the SQL Server host (TEST_DB_* keys): every other setting lives in config.toml.
ENV = {
    "TEST_DB_SERVER": "dbserver",
    "TEST_DB_USER": "u",
    "TEST_DB_PASSWORD": "p;w}d",
    "WHEELS_NEXT_API_KEY": "k",
    "WHEELS_NEXT_API_SECRET": "s",
}


def test_config_holds_the_credentials():
    cfg = Config.from_env(ENV)
    assert (cfg.db_server, cfg.db_user, cfg.db_password) == ("dbserver", "u", "p;w}d")
    assert (cfg.wheels_api_key, cfg.wheels_api_secret) == ("k", "s")
    assert cfg.llama_api_key == ""  # optional


def test_config_missing_keys_are_named():
    env = {k: v for k, v in ENV.items() if k not in ("TEST_DB_SERVER", "WHEELS_NEXT_API_KEY")}
    with pytest.raises(ValueError, match="TEST_DB_SERVER.*WHEELS_NEXT_API_KEY"):
        Config.from_env(env)


@pytest.mark.parametrize(
    "driver,encrypt",
    [("ODBC Driver 17 for SQL Server", "Encrypt=no;"), ("ODBC Driver 18 for SQL Server", "Encrypt=optional;")],
)
def test_connection_string(driver, encrypt):
    cs = connection_string("srv", "db", "u", "p;w}d", driver)
    assert cs.startswith(f"DRIVER={{{driver}}};")
    assert "PWD={p;w}}d};" in cs
    assert "SERVER=srv;" in cs and "DATABASE=db;" in cs
    # Driver 18 encrypts by default; trust the DB servers' own certificates.
    assert "TrustServerCertificate=yes;" in cs and encrypt in cs


def test_odbc_driver_auto_picks_the_newest_installed(monkeypatch):
    import pyodbc

    monkeypatch.setattr(pyodbc, "drivers", lambda: ["SQL Server", "ODBC Driver 17 for SQL Server", "ODBC Driver 18 for SQL Server"])
    assert odbc_driver("auto") == "ODBC Driver 18 for SQL Server"
    assert odbc_driver("ODBC Driver 17 for SQL Server") == "ODBC Driver 17 for SQL Server"  # a named driver is used as is
    monkeypatch.setattr(pyodbc, "drivers", lambda: ["SQL Server"])
    with pytest.raises(RuntimeError, match="17/18"):
        odbc_driver("auto")


class FakeCursor:
    """pyodbc-like: each execute() serves the result sets queued for that kind of statement (None = no rows, e.g. a row count)."""

    def __init__(self, conn):
        self.conn = conn
        self.description = None
        self._rows = []
        self._sets = []

    def execute(self, sql, *params):
        self.conn.executed.append((sql, params))
        key = "CALL" if "{CALL" in sql else "EXEC" if "EXEC" in sql else "TENANT"
        self._sets = list(self.conn.results.get(key, [None]))
        self._load()
        return self

    def _load(self):
        current = self._sets.pop(0)
        self.description = None if current is None else [(c,) for c in current[0]]
        self._rows = [] if current is None else current[1]

    def nextset(self):
        if not self._sets:
            return False
        self._load()
        return True

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConn:
    def __init__(self, **results):
        self.results = results
        self.executed = []
        self.commits = 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1


# sproc_get_ai_data's columns, as it returns them (aidev and aiprod).
COLUMNS = ["id", "tenantid", "userid", "firstname", "fullname", "email", "CC", "BCC", "datefrom", "dateto",
           "WorkingStation", "reportsto", "data", "pwdatefrom", "pwdateto", "pwcommentary", "pwrecommendations"]
WEEK = ("2026-11-23", "2026-11-29")


def _row(row_id, uid, week=WEEK, mgr=None, active=True, checkouts=10, cc=None, pw=(None, None, None, None)):
    data = {  # FOR JSON: bit -> true/false, decimal -> number, date -> "yyyy-mm-dd", NULL kept
        "IsActive": active,
        "ReportingWeekStart": week[0],
        "ReportingWeekEnd": week[1],
        "PreviousWeekStart": "2026-11-16",
        "PreviousWeekEnd": "2026-11-22",
        "Checkouts": checkouts,
        "PreviousCheckouts": 8,
        "CheckoutsChangePercent": 25.0,
        "UpsellRevenue": 500.5,
        "PreviousUpsellRevenue": 0,
        "UpsellRevenueChangePercent": None,
    }
    return (row_id, 1234, uid, f"First{uid}", f"First{uid} Last", "me@example.com", cc, None,
            date.fromisoformat(week[0]), date.fromisoformat(week[1]), "ATH01", mgr, json.dumps(data), *pw)


def test_fetch_ai_data_runs_the_procedure_then_commits():
    conn = FakeConn(EXEC=[None, (COLUMNS, [_row(1, 11)])])  # a row count before the result set
    df = fetch_ai_data(conn, 1234, "me@example.com", dev=True)
    ((sql, params),) = conn.executed
    assert f"EXEC {SETTINGS['db']['data_proc']} @tenantid = ?, @email = ?, @dev = ?" in sql
    assert params == (1234, "me@example.com", True)  # @dev = 1 on aidev, 0 on aiprod
    assert conn.commits == 1  # keep the refreshed rows; don't hold the procedure's locks during the LLM calls
    assert len(df) == 1


def test_fetch_ai_data_maps_columns_and_expands_the_json():
    pw = (date(2026, 11, 16), date(2026, 11, 22), "Good week.", '["Keep it up."]')
    rows = [_row(1, 11, cc="boss@example.com", pw=pw), _row(2, 12, mgr=11, active=False, checkouts=0)]
    conn = FakeConn(EXEC=[(COLUMNS, rows)])
    df = fetch_ai_data(conn, 1234, None, dev=False)  # prod without a redirect: @email NULL
    assert conn.executed[0][1] == (1234, None, False)
    assert df["EmployeeUserId"].tolist() == [11, 12]
    assert df["EmployeeEmail"].tolist() == ["me@example.com"] * 2
    assert (df["EmployeeFirstName"].iloc[0], df["EmployeeFullName"].iloc[0]) == ("First11", "First11 Last")
    assert (df["cc"].iloc[0], df["bcc"].iloc[0]) == ("boss@example.com", None)  # CC and BCC come back as cc / bcc
    assert df["workingstation"].iloc[0] == "ATH01"  # WorkingStation: the Station column of the managers' tables
    assert str(df["ManagerUserId"].dtype) == "Int64" and df["ManagerUserId"].iloc[1] == 11
    assert df["IsActive"].tolist() == [True, False]
    assert df["Checkouts"].dtype == float and df["UpsellRevenue"].iloc[0] == 500.5
    assert df["UpsellRevenueChangePercent"].isna().all()
    assert (df["ReportingWeekStart"].iloc[0], df["PreviousWeekEnd"].iloc[0]) == ("2026-11-23", "2026-11-22")
    assert "data" not in df.columns
    # Last week's commentary, for the LLM.
    assert (df["pwcommentary"].iloc[0], df["pwrecommendations"].iloc[0]) == ("Good week.", '["Keep it up."]')


def test_fetch_ai_data_keeps_only_the_newest_week():
    # Rows nobody sent last week stay unprocessed, and the procedure returns them again with this week's.
    old = _row(1, 11, week=("2026-11-16", "2026-11-22"))
    df = fetch_ai_data(FakeConn(EXEC=[(COLUMNS, [old, _row(2, 11), _row(3, 12)])]), 1234, "me@example.com", dev=True)
    assert df["EmployeeUserId"].tolist() == [11, 12]
    assert set(df["ReportingWeekStart"]) == {"2026-11-23"}


def test_fetch_ai_data_without_rows_is_empty():
    assert fetch_ai_data(FakeConn(EXEC=[(COLUMNS, [])]), 1234, "me@example.com", dev=True).empty


TENANT_COLUMNS = ["LogoUrl", "CompanyName", "CurrencyCode"]


def test_fetch_tenant_reads_logo_name_and_currency():
    conn = FakeConn(TENANT=[(TENANT_COLUMNS, [("https://cdn.example/logo.png", "ACME S.A.", "EUR")])])
    assert fetch_tenant(conn, 1234) == ("https://cdn.example/logo.png", "ACME S.A.", "EUR")
    ((sql, params),) = conn.executed
    assert "TenantDataTable" in sql and params == (1234,)
    assert fetch_tenant(FakeConn(TENANT=[(TENANT_COLUMNS, [])]), 1) == (None, None, None)  # no row


def test_record_report_stores_the_sent_report_or_zeros_and_nulls():
    conn = FakeConn()
    commentary = Commentary(observations="Revenue rose.", recommendations=["Do A.", "Κάνε B."], tokens=812, seconds=6.6)
    record_report(conn, 1234, 11, commentary)
    # The procedure marks the row processed either way; a person who got no email has no commentary and used no LLM.
    record_report(conn, 1234, 12, None)
    proc = f"{{CALL {SETTINGS['db']['record_proc']} (?, ?, ?, ?, ?, ?)}}"
    # tenant, user, TimeTakenSecs, TokensUsed, Commentary, Recommendations (a JSON list)
    assert conn.executed == [
        (proc, (1234, 11, 7, 812, "Revenue rose.", '["Do A.", "Κάνε B."]')),
        (proc, (1234, 12, 0, 0, None, None)),
    ]
    assert conn.commits == 2
