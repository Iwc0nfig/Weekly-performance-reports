"""HTTP endpoint: POST /reports runs the weekly reports for one tenant and returns what happened.

Run: .venv\\Scripts\\python.exe -m weekly_reports.api   (host and port: config.toml [server])
No authentication: anyone who can reach the port can send reports, so company network only.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, field_validator

from .config import SETTINGS, load_config
from .pipeline import valid_email
from .service import TenantNotFound, run_tenant

app = FastAPI(title="Weekly reports")


class ReportRequest(BaseModel):
    tenant_id: int
    env: Literal["dev", "prod"] = "dev"  # dev runs on the aidev database, prod on aiprod
    # Test redirect: every email goes here. Required for dev; left out on prod, each person gets their own email.
    email_to: str | None = None
    # One address each, copied on every email instead of the table's CC/BCC. Left out: the table's,
    # except in a run with email_to, which copies nobody (the table's may be real people).
    cc: str | None = None
    bcc: str | None = None
    users: int = Field(0, ge=0)  # max user reports, 0 = all
    managers: int = Field(0, ge=0)  # max manager reports (managers of managers included), 0 = all
    dry_run: bool = False
    # When Wheels Next delivers the emails, ISO 8601: 2026-12-07T07:00:00Z or 2026-12-07T09:00:00+02:00.
    # Left out: now.
    defer: datetime | None = None

    @field_validator("email_to", "cc", "bcc")
    @classmethod
    def _email(cls, v: str | None) -> str | None:
        if v is not None and not valid_email(v):
            raise ValueError("not a valid email address")
        return v.strip() if v else v

    @field_validator("defer")
    @classmethod
    def _utc(cls, v: datetime | None) -> datetime | None:
        return v.replace(tzinfo=v.tzinfo or timezone.utc) if v else v  # no offset: UTC, as the CLI's --defer


@app.post("/reports")
def reports(req: ReportRequest) -> dict:
    try:
        outcomes = run_tenant(
            load_config(),
            req.tenant_id,
            env=req.env,
            email_to=req.email_to,
            users=req.users,
            managers=req.managers,
            dry_run=req.dry_run,
            defer=req.defer,
            cc=req.cc,
            bcc=req.bcc,
        )
    except TenantNotFound as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:  # a run refused with a reason, e.g. dev without email_to
        raise HTTPException(400, str(e)) from e
    counts = {s: sum(o.status == s for o in outcomes) for s in ("sent", "rendered", "skipped", "failed")}
    return {"counts": counts, "outcomes": [asdict(o) for o in outcomes]}


def main() -> None:
    import uvicorn

    uvicorn.run(app, host=SETTINGS["server"]["host"], port=SETTINGS["server"]["port"])


if __name__ == "__main__":
    main()
