import base64
import struct
from datetime import datetime, timezone

import pandas as pd
import pytest

from weekly_reports import service
from weekly_reports.config import ROOT, SETTINGS, Config

CFG = Config(
    db_server="dbserver",
    db_user="sa",
    db_password="pw",
    wheels_api_key="test-key",
    wheels_api_secret="SomeSecret",
    llama_api_key="",
)
DATA = pd.DataFrame({"EmployeeUserId": [11]})
# What logo_from_url gives for the tenant's LogoUrl: the shrunk image, here just a 72x48 PNG header.
PNG_72X48 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 72, 48)).decode()
TENANT_LOGO = f"data:image/png;base64,{PNG_72X48}"
OUR_LOGO = "data:image/png;base64,V0hFRUxTWVM="  # logos/wheelsys.png
LATER = datetime(2026, 12, 7, 7, 0, tzinfo=timezone.utc)


class FakeConn:
    closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def wired(monkeypatch):
    """run_tenant with the DB, the logo download, the LLM, Wheels Next and the pipeline replaced; returns what each got."""
    seen = {"conn": FakeConn(), "data": DATA, "tenant": ("https://cdn.example/logo.png", "ACME S.A.", "EUR"), "recorded": []}

    def fake_connect(*args):
        seen["connect"] = args
        return seen["conn"]

    def fake_fetch(conn, tenant_id, email_to, dev):
        seen["fetch"] = (conn, tenant_id, email_to, dev)
        return seen["data"]

    def fake_run(fetch, **kw):
        seen["run"] = kw
        seen["df"] = fetch()
        kw["recorder"](11, "commentary")
        return []

    monkeypatch.setattr(service, "connect", fake_connect)
    monkeypatch.setattr(service, "fetch_ai_data", fake_fetch)
    monkeypatch.setattr(service, "fetch_tenant", lambda conn, tenant_id: seen["tenant"])
    monkeypatch.setattr(service, "logo_from_url", lambda url: TENANT_LOGO if url else None)
    monkeypatch.setattr(service, "wheelsys_logo_data_uri", lambda: OUR_LOGO)
    monkeypatch.setattr(service, "record_report", lambda *args: seen["recorded"].append(args))
    monkeypatch.setattr(service, "WheelsClient", lambda *args, **kw: seen.update(wheels=args, wheels_kw=kw))
    monkeypatch.setattr(service, "LlmClient", lambda *args: seen.setdefault("llm", args))
    monkeypatch.setattr(service, "run", fake_run)
    return seen


def test_dev_reads_and_records_on_aidev_and_sends_with_the_env_wheels_key(wired, tmp_path):
    # env defaults to dev
    service.run_tenant(CFG, 1234, email_to="me@example.com", out_dir=tmp_path, cc="c@example.com", bcc="b@example.com")

    assert wired["connect"] == ("dbserver", "aidev", "sa", "pw")  # TEST_DB_* login
    assert wired["fetch"] == (wired["conn"], 1234, "me@example.com", True)  # @dev = 1
    assert wired["df"] is DATA
    run = wired["run"]
    assert (run["currency"], run["brand_name"]) == ("EUR", "ACME S.A.")
    # The email links the tenant's URL; the downloaded copy only gives the display size.
    assert (run["logo_url"], run["logo_size"]) == ("https://cdn.example/logo.png", (72, 48))
    assert wired["recorded"] == [(wired["conn"], 1234, 11, "commentary")]
    # On QA the tenant's own key gets a token but /sys/v1/email never answers (2026-12-01);
    # the QA key from the env file sends in seconds.
    assert wired["wheels"] == (SETTINGS["wheels"]["base_url"], "test-key", "SomeSecret")
    assert wired["wheels_kw"] == {"defer_attachment": None}  # emails sent now carry no attachment
    assert wired["llm"] == (SETTINGS["llm"]["base_url"], "", SETTINGS["llm"]["model"])
    assert (run["email_to"], run["cc"], run["bcc"]) == ("me@example.com", "c@example.com", "b@example.com")
    assert run["out_dir"] == tmp_path / "1234"
    assert wired["conn"].closed


def test_delayed_emails_carry_the_tenant_logo(wired):
    # Workaround for a Wheels Next bug: its delayed sender crashes on an email without attachments.
    service.run_tenant(CFG, 1234, email_to="me@example.com", defer=LATER)
    assert wired["wheels_kw"]["defer_attachment"] == {"filename": "logo.png", "attachmentType": "base64", "source": PNG_72X48}
    assert wired["run"]["defer"] == LATER


def test_delayed_emails_carry_our_logo_when_the_tenant_has_none(wired):
    wired["tenant"] = (None, "ACME S.A.", "EUR")
    service.run_tenant(CFG, 1234, email_to="me@example.com", defer=LATER)
    assert wired["wheels_kw"]["defer_attachment"]["source"] == "V0hFRUxTWVM="


def test_no_logo_when_there_is_no_image_at_the_url(wired, monkeypatch):
    monkeypatch.setattr(service, "logo_from_url", lambda url: None)
    service.run_tenant(CFG, 1234, email_to="me@example.com")
    assert (wired["run"]["logo_url"], wired["run"]["logo_size"]) == (None, None)


def test_default_output_folder_comes_from_config(wired):
    service.run_tenant(CFG, 1234, email_to="me@example.com", dry_run=True)
    assert wired["run"]["out_dir"] == ROOT / SETTINGS["run"]["out_dir"] / "1234"


def test_prod_runs_on_aiprod(wired):
    service.run_tenant(CFG, 1234, env="prod", email_to="me@example.com")
    assert wired["connect"] == ("dbserver", "aiprod", "sa", "pw")
    assert wired["fetch"][3] is False  # @dev = 0: the production tenant list


def test_unknown_env_is_refused_before_connecting(monkeypatch):
    monkeypatch.setattr(service, "connect", lambda *a: pytest.fail("must not reach the DB"))
    with pytest.raises(ValueError, match="dev or prod"):
        service.run_tenant(CFG, 1234, env="qa", email_to="me@example.com")


def test_dev_needs_a_redirect_before_connecting(monkeypatch):
    # The dev procedure refuses a run without an email (50002), and dev rows hold '@' instead of real addresses.
    monkeypatch.setattr(service, "connect", lambda *a: pytest.fail("must not reach the DB"))
    with pytest.raises(ValueError, match="email_to"):
        service.run_tenant(CFG, 1234, env="dev")


def test_prod_without_redirect_sends_to_each_persons_own_address(wired):
    # The real run: with @email NULL the procedure keeps each employee's own address.
    service.run_tenant(CFG, 1234, env="prod")
    assert wired["fetch"][2:] == (None, False)
    assert wired["run"]["email_to"] is None


def test_no_data_means_unknown_or_inactive_tenant(wired):
    wired["data"] = DATA.iloc[0:0]
    with pytest.raises(service.TenantNotFound, match="1234"):
        service.run_tenant(CFG, 1234, email_to="me@example.com")
    assert "run" not in wired and wired["conn"].closed


def test_no_currency_is_refused_not_guessed(wired):
    wired["tenant"] = ("https://cdn.example/logo.png", "ACME S.A.", None)
    with pytest.raises(ValueError, match="CurrencyCode"):
        service.run_tenant(CFG, 1234, email_to="me@example.com")
    assert "run" not in wired and wired["conn"].closed
