"""SQL Server access: the report procedures give the week's data and store each sent report."""

from __future__ import annotations

import json

import pandas as pd

from .config import SETTINGS
from .llm import Commentary
from .selection import ALL_KPIS

DATA_PROC = SETTINGS["db"]["data_proc"]
RECORD_PROC = SETTINGS["db"]["record_proc"]
# DATA_PROC refreshes the tenant's row on every run.
TENANT_SQL = "SELECT LogoUrl, CompanyName, CurrencyCode FROM dbo.TenantDataTable WHERE Id = ?"
# DATA_PROC's columns -> the names the rest of the code uses.
_NAMES = {
    "userid": "EmployeeUserId",
    "firstname": "EmployeeFirstName",
    "fullname": "EmployeeFullName",
    "email": "EmployeeEmail",
    "reportsto": "ManagerUserId",
}


def odbc_driver(configured: str = SETTINGS["db"]["driver"]) -> str:
    """The configured driver, or with "auto" the newest SQL Server ODBC driver installed."""
    if configured.lower() != "auto":
        return configured
    import pyodbc

    installed = pyodbc.drivers()
    for driver in ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server"):
        if driver in installed:
            return driver
    raise RuntimeError(f"No ODBC Driver 17/18 for SQL Server installed (found: {installed})")


def connection_string(server: str, database: str, user: str, password: str, driver: str) -> str:
    pwd = password.replace("}", "}}")
    # Driver 18 encrypts by default and checks the certificate; the DB servers use their own certificates.
    encrypt = "Encrypt=optional;" if "18" in driver else "Encrypt=no;"
    return (
        f"DRIVER={{{driver}}};"
        f"SERVER={server};DATABASE={database};UID={user};PWD={{{pwd}}};"
        f"TrustServerCertificate=yes;{encrypt}"
    )


def connect(server: str, database: str, user: str, password: str):
    import pyodbc

    cs = connection_string(server, database, user, password, odbc_driver())
    return pyodbc.connect(cs, autocommit=False, timeout=SETTINGS["db"]["connect_timeout_s"])


def _query(conn, sql: str, *params) -> pd.DataFrame:
    cur = conn.cursor()
    cur.execute(sql, *params)
    while cur.description is None and cur.nextset():  # skip row counts ahead of the result set
        pass
    cols = [d[0] for d in cur.description]
    return pd.DataFrame.from_records([tuple(r) for r in cur.fetchall()], columns=cols)


def fetch_ai_data(conn, tenant_id: int, email_to: str | None, dev: bool) -> pd.DataFrame:
    """The tenant's report rows for the week, one per employee; empty if the tenant has none.

    dev: the procedure's @dev (aidev: 1, the dev tenant list; aiprod: 0, the production one).
    email_to None (@email NULL, prod only): each employee's own address. CC and BCC come back as cc / bcc.
    The procedure first rebuilds the week's rows (with email_to as everyone's Email), so commit at once:
    that keeps them and releases its locks before the slow LLM calls.
    """
    df = _query(conn, f"SET NOCOUNT ON; EXEC {DATA_PROC} @tenantid = ?, @email = ?, @dev = ?;", tenant_id, email_to, dev)
    conn.commit()
    if df.empty:
        return df
    df.columns = [c.lower() for c in df.columns]
    # Rows nobody sent in an earlier week stay unprocessed and come back too: report only the newest week.
    df = df[df["datefrom"] == df["datefrom"].max()].reset_index(drop=True)
    figures = pd.DataFrame([json.loads(d) for d in df["data"]])  # IsActive, week dates, KPIs, Previous*, ChangePercent
    df = df.rename(columns=_NAMES).drop(columns=["data", "datefrom", "dateto"]).join(figures)
    numeric = [c for k in ALL_KPIS for c in (k, f"{k}ChangePercent", f"Previous{k}") if c in df.columns]
    df[numeric] = df[numeric].astype(float)  # None -> NaN
    df["ManagerUserId"] = df["ManagerUserId"].astype("Int64")
    df["IsActive"] = df["IsActive"].astype(bool)
    return df


def fetch_tenant(conn, tenant_id: int) -> tuple[str | None, str | None, str | None]:
    """(LogoUrl, CompanyName, CurrencyCode) of the tenant, or Nones if it has no row."""
    row = conn.cursor().execute(TENANT_SQL, tenant_id).fetchone()
    return tuple(row) if row else (None, None, None)


def record_report(conn, tenant_id: int, user_id: int, commentary: Commentary | None) -> None:
    """Fill the person's unprocessed row (the procedure marks it processed): Commentary = Observations,
    Recommendations = a JSON list. None = no email this run: TimeTakenSecs and TokensUsed 0, both texts NULL."""
    if commentary is None:
        values = (0, 0, None, None)
    else:
        values = (
            round(commentary.seconds),
            commentary.tokens,
            commentary.observations,
            json.dumps(commentary.recommendations, ensure_ascii=False),
        )
    conn.cursor().execute(f"{{CALL {RECORD_PROC} (?, ?, ?, ?, ?, ?)}}", tenant_id, user_id, *values)
    conn.commit()
