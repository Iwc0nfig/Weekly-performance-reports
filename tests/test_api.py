from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from weekly_reports import api
from weekly_reports.pipeline import Outcome
from weekly_reports.service import TenantNotFound


@pytest.fixture
def client(monkeypatch):
    calls = []

    def fake_run_tenant(cfg, tenant_id, **kw):
        calls.append((tenant_id, kw))
        if tenant_id == 404:
            raise TenantNotFound("No report data for tenant 404")
        if not kw["email_to"]:
            raise ValueError("QA runs need email_to")
        return [Outcome("manager", 1, "Maria", "sent"), Outcome("user", 2, "Nikos", "skipped", "no valid email")]

    monkeypatch.setattr(api, "run_tenant", fake_run_tenant)
    monkeypatch.setattr(api, "load_config", lambda: "cfg")
    c = TestClient(api.app)
    c.calls = calls
    return c


def test_args_passed_through_and_outcomes_returned(client):
    r = client.post("/reports", json={"tenant_id": 1234, "email_to": "me@example.com", "users": 2, "managers": 1})
    assert r.status_code == 200
    assert client.calls == [
        (1234, {"env": "dev", "email_to": "me@example.com", "users": 2, "managers": 1, "dry_run": False, "defer": None,
                "cc": None, "bcc": None})
    ]
    body = r.json()
    assert body["counts"] == {"sent": 1, "rendered": 0, "skipped": 1, "failed": 0}
    assert body["outcomes"][1] == {"kind": "user", "employee_id": 2, "name": "Nikos", "status": "skipped", "detail": "no valid email"}


def test_env_cc_and_bcc_are_passed_through(client):
    # dev (the default) runs on aidev, prod on aiprod: the service picks the database.
    r = client.post("/reports", json={"tenant_id": 1234, "env": "prod", "email_to": "me@example.com",
                                      "cc": "c@example.com", "bcc": " b@example.com "})
    assert r.status_code == 200
    kw = client.calls[0][1]
    assert (kw["env"], kw["cc"], kw["bcc"]) == ("prod", "c@example.com", "b@example.com")


@pytest.mark.parametrize(
    "defer",
    [
        "2026-12-07T07:00:00Z",  # what WeeklyReports.exe sends: the PC's time converted to UTC
        "2026-12-07T09:00:00+02:00",  # any offset
        "2026-12-07T07:00",  # no offset means UTC, as the CLI's --defer
    ],
)
def test_send_time_reaches_the_run_in_utc(client, defer):
    r = client.post("/reports", json={"tenant_id": 1234, "email_to": "me@example.com", "defer": defer})
    assert r.status_code == 200
    sent_at = client.calls[0][1]["defer"]
    assert sent_at == datetime(2026, 12, 7, 7, 0, tzinfo=timezone.utc) and sent_at.tzinfo is not None


def test_unknown_tenant_is_404(client):
    assert client.post("/reports", json={"tenant_id": 404, "email_to": "me@example.com"}).status_code == 404


def test_refused_run_is_400_with_the_reason(client):
    # e.g. QA without email_to: the reason reaches the caller (the CEO's console prints it).
    r = client.post("/reports", json={"tenant_id": 1234})
    assert r.status_code == 400 and "email_to" in r.json()["detail"]


@pytest.mark.parametrize(
    "body",
    [
        {"tenant_id": 1, "email_to": "@"},  # email_to, cc and bcc share one check
        {"tenant_id": 1, "bcc": "a@b.co; c@d.co"},  # one address each
        {"tenant_id": 1, "env": "qa"},
        {"tenant_id": 1, "users": -1},
    ],
)
def test_bad_input_is_422(client, body):
    assert client.post("/reports", json=body).status_code == 422
    assert client.calls == []


def test_server_listens_where_config_toml_says(monkeypatch):
    # Called from other machines on the company network: host and port come from config.toml [server].
    import uvicorn

    from weekly_reports.config import SETTINGS

    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw, app=app))
    api.main()
    assert seen == {"app": api.app, "host": SETTINGS["server"]["host"], "port": SETTINGS["server"]["port"]}
