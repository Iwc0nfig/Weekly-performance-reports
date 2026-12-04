from weekly_reports import __main__ as cli
from weekly_reports.pipeline import Outcome


def test_cc_and_bcc_reach_the_run(monkeypatch, capsys):
    calls = []

    def fake_run_tenant(cfg, tenant_id, **kw):
        calls.append((tenant_id, kw))
        return [Outcome("user", 2, "Nikos", "sent")]

    monkeypatch.setattr(cli, "load_config", lambda: "cfg")
    monkeypatch.setattr(cli, "run_tenant", fake_run_tenant)
    code = cli.main(["--tenant", "1234", "--to", "me@example.com", "--cc", "c@example.com", "--bcc", "b@example.com", "--users", "2"])
    assert code == 0
    ((tenant_id, kw),) = calls
    assert (tenant_id, kw["email_to"], kw["cc"], kw["bcc"], kw["users"]) == (1234, "me@example.com", "c@example.com", "b@example.com", 2)
    assert "1 sent" in capsys.readouterr().out
