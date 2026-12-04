"""One run for one tenant: the SQL Server procedures give the data and record every person's row;
mail goes through Wheels Next."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .config import SETTINGS, Config, path
from .db import connect, fetch_ai_data, fetch_tenant, record_report
from .llm import LlmClient
from .logos import embedded_size, logo_from_url, wheelsys_logo_data_uri
from .pipeline import Outcome, run
from .wheels_api import WheelsClient, data_uri_attachment


DATABASES = SETTINGS["db"]["databases"]  # env -> database: dev -> aidev, prod -> aiprod


class TenantNotFound(LookupError):
    """No report data for the tenant: unknown, inactive, or no users."""


def run_tenant(
    cfg: Config,
    tenant_id: int,
    *,
    env: str = "dev",
    email_to: str | None = None,
    users: int = 0,
    managers: int = 0,
    dry_run: bool = False,
    defer: datetime | None = None,
    out_dir: Path = path(SETTINGS["run"]["out_dir"]),
    cc: str | None = None,
    bcc: str | None = None,
) -> list[Outcome]:
    if env not in DATABASES:
        raise ValueError(f"env must be {' or '.join(DATABASES)}, not {env!r}")
    if not email_to and env == "dev":
        # The dev procedure refuses a run without an email (50002), and dev rows hold '@' instead of real
        # addresses. A prod run without one goes to each employee's own address.
        raise ValueError("dev runs need email_to: every email goes to that address")
    conn = connect(cfg.db_server, DATABASES[env], cfg.db_user, cfg.db_password)
    try:
        df = fetch_ai_data(conn, tenant_id, email_to, dev=env == "dev")
        if df.empty:
            raise TenantNotFound(f"No report data for tenant {tenant_id}: unknown or inactive?")
        logo_url, company_name, currency = fetch_tenant(conn, tenant_id)
        if not currency:
            raise ValueError(f"Tenant {tenant_id} has no CurrencyCode in TenantDataTable")
        logo = logo_from_url(logo_url)
        # TODO: Wheels Next fails a delayed email without attachments, so delayed emails
        # carry the tenant's logo, or ours when it has none. Remove once Wheels Next is fixed.
        attach = (logo or wheelsys_logo_data_uri()) if defer else None
        return run(
            lambda: df,
            llm=LlmClient(SETTINGS["llm"]["base_url"], cfg.llama_api_key, SETTINGS["llm"]["model"]),
            # Both envs send with the Wheels Next doc's QA key for now: a tenant's own key gets a token,
            # but /sys/v1/email never answers with it (2026-12-01).
            mailer=WheelsClient(
                SETTINGS["wheels"]["base_url"],
                cfg.wheels_api_key,
                cfg.wheels_api_secret,
                defer_attachment=data_uri_attachment(attach, "logo") if attach else None,
            ),
            recorder=lambda employee_id, commentary: record_report(conn, tenant_id, employee_id, commentary),
            email_to=email_to,
            currency=currency,
            out_dir=Path(out_dir) / str(tenant_id),  # tenants don't overwrite each other's CSV/HTML
            dry_run=dry_run,
            users=users,
            managers=managers,
            defer=defer,
            logo_url=logo_url if logo else None,  # no image at the URL means no logo
            logo_size=embedded_size(logo),
            brand_name=company_name or "",
            cc=cc,
            bcc=bcc,
        )
    finally:
        conn.close()
