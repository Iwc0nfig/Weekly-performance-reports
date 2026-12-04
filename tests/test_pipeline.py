import json

import httpx
import pandas as pd
import pytest

from weekly_reports.llm import Commentary, CommentaryError
from weekly_reports.pipeline import addresses, run, valid_email
from weekly_reports.wheels_api import WheelsApiError

TEST_EMAIL = "tester@example.com"


class FakeLlm:
    def __init__(self, fail_roles=()):
        self.calls = []
        self.fail_roles = fail_roles

    def commentary(self, data, role):
        self.calls.append((role, data))
        if role in self.fail_roles:
            raise CommentaryError("bad")
        return Commentary(observations=f"obs {role}", recommendations=["rec"], tokens=100, seconds=2.0)


class FakeMailer:
    def __init__(self, fail_on=(), error=None):
        self.sent = []
        self.fail_on = fail_on
        self.error = error or httpx.HTTPStatusError("boom", request=None, response=None)

    def send_email(self, to, subject, html, defer=None, cc=(), bcc=()):
        if len(self.sent) in self.fail_on:
            self.sent.append(None)
            raise self.error
        self.sent.append((to, subject, html, list(cc), list(bcc)))


class Recorder:
    def __init__(self):
        self.rows = []

    def __call__(self, *args):
        self.rows.append(args)


def _run(df, tmp_path, **kw):
    llm, mailer, rec = kw.pop("llm", FakeLlm()), kw.pop("mailer", FakeMailer()), Recorder()
    kw.setdefault("email_to", TEST_EMAIL)
    kw.setdefault("currency", "EUR")
    outcomes = run(lambda: df, llm=llm, mailer=mailer, recorder=rec, out_dir=tmp_path, **kw)
    return outcomes, llm, mailer, rec


def _recorded(rec):
    """(user id, Observations) per record, in order; None = recorded without commentary (no email)."""
    return [(uid, c.observations if c else None) for uid, c in rec.rows]


def test_csv_written_once_and_never_read_back(report_df, tmp_path, monkeypatch):
    monkeypatch.setattr(pd, "read_csv", lambda *a, **k: pytest.fail("CSV must not be read back"))
    _run(report_df, tmp_path, dry_run=True)
    (csv,) = tmp_path.glob("*.csv")
    assert csv.name == "weekly_performance_2026-11-16.csv"
    assert len(csv.read_text(encoding="utf-8-sig").strip().splitlines()) == len(report_df) + 1


def test_all_mail_goes_to_test_address_manager_first(report_df, tmp_path):
    outcomes, _, mailer, _ = _run(report_df, tmp_path, dry_run=False)
    assert {to for to, *_ in mailer.sent} == {TEST_EMAIL}
    sent = [(o.kind, o.employee_id) for o in outcomes if o.status == "sent"]
    assert sent == [("manager", 1), ("user", 2), ("user", 1), ("user", 7), ("user", 9)]


def test_record_after_send_one_row_per_person(report_df, tmp_path):
    outcomes, llm, mailer, rec = _run(report_df, tmp_path, dry_run=False)
    assert len(mailer.sent) == 5
    # Person 1 gets a manager and a user report but has one row in AIUserDataTable: it holds the user report.
    # sproc_update_aiuserdatatable fills a row only when it's the person's one unprocessed row, so a run records
    # every row: the inactive (3, 8) and all-zero (4, 5, 6) people too, without commentary and without the LLM.
    assert _recorded(rec) == [
        (2, "obs user"), (1, "obs user"), (7, "obs user"), (9, "obs user"),  # each sent report, as it goes out
        (3, None), (4, None), (5, None), (6, None), (8, None),  # then everyone who got no email
    ]
    assert len(llm.calls) == 5  # the 5 reports sent
    assert {c.tokens for _, c in rec.rows if c} == {100}
    (manager,) = [o for o in outcomes if o.kind == "manager"]
    assert manager.status == "sent" and "user report" in manager.detail


def test_manager_report_is_recorded_when_the_person_gets_no_user_report(report_df, tmp_path):
    _, _, _, rec = _run(report_df, tmp_path, dry_run=False, users=1)  # only user 2's report this run
    assert _recorded(rec) == [
        (1, "obs manager"), (2, "obs user"),
        (3, None), (4, None), (5, None), (6, None), (7, None), (8, None), (9, None),  # 7 and 9: beyond --users 1
    ]


def test_dry_run_renders_without_sending_or_recording(report_df, tmp_path):
    outcomes, _, mailer, rec = _run(report_df, tmp_path, dry_run=True)
    assert mailer.sent == [] and rec.rows == []
    assert {o.status for o in outcomes} == {"rendered"}
    assert (tmp_path / "html" / "1_manager.html").exists()
    assert (tmp_path / "html" / "2_user.html").exists()


@pytest.mark.parametrize(
    "error,detail",
    [(None, "boom"), (WheelsApiError("Bad recipient"), "Bad recipient")],  # HTTP error, API error envelope
)
def test_failed_send_is_recorded_without_commentary(report_df, tmp_path, error, detail):
    mailer = FakeMailer(fail_on=(1,), error=error)  # the second email: user 2's report
    outcomes, _, _, rec = _run(report_df, tmp_path, dry_run=False, mailer=mailer)
    (o,) = [o for o in outcomes if o.kind == "user" and o.employee_id == 2]
    assert o.status == "failed" and detail in o.detail
    # The commentary never reached user 2, so their row gets none, like everyone else without an email.
    assert _recorded(rec) == [
        (1, "obs user"), (7, "obs user"), (9, "obs user"), (2, None), (3, None), (4, None), (5, None), (6, None), (8, None)
    ]


def test_record_failure_is_reported_not_fatal(report_df, tmp_path):
    def recorder(*args):
        raise RuntimeError("Expected exactly one unprocessed report")

    outcomes = run(lambda: report_df, llm=FakeLlm(), mailer=FakeMailer(), recorder=recorder, out_dir=tmp_path,
                   email_to=TEST_EMAIL, currency="EUR", dry_run=False, users=1)
    sent = [o for o in outcomes if o.status == "sent"]
    assert [(o.kind, o.employee_id) for o in sent] == [("manager", 1), ("user", 2)]
    assert all("not recorded: Expected exactly one" in o.detail for o in sent)
    # The rows of the people without an email fail the same way: each is reported, and the run goes on.
    failed = [o for o in outcomes if o.status == "failed"]
    assert [(o.kind, o.employee_id, o.name) for o in failed][:2] == [("user", 3, "User3 Last3"), ("user", 4, "User4 Last4")]
    assert [o.employee_id for o in failed] == [3, 4, 5, 6, 7, 8, 9]
    assert {o.detail for o in failed} == {"no email; not recorded: Expected exactly one unprocessed report"}


def test_llm_failure_skips_send(report_df, tmp_path):
    outcomes, _, mailer, _ = _run(report_df, tmp_path, dry_run=False, llm=FakeLlm(fail_roles=("manager",)))
    assert outcomes[0].status == "failed" and "bad" in outcomes[0].detail
    assert len(mailer.sent) == 4


def test_llm_gets_figures_and_the_tenants_currency_but_no_emails(report_df, tmp_path):
    # One currency per tenant (TenantDataTable.CurrencyCode): revenue is already in its base currency.
    _, llm, *_ = _run(report_df, tmp_path, dry_run=True, currency="GBP")
    assert "@example.com" not in json.dumps([d for _, d in llm.calls])
    assert {d["Currency"] for _, d in llm.calls} == {"GBP"}
    user_payload = next(d for role, d in llm.calls if role == "user")
    assert user_payload["KPIs"]["Checkouts"] == 140
    assert "GBP" in (tmp_path / "html" / "2_user.html").read_text(encoding="utf-8")


def test_user_llm_gets_last_weeks_commentary_when_there_is_one(report_df, tmp_path):
    df = report_df.copy()
    pw = ["pwdatefrom", "pwdateto", "pwcommentary", "pwrecommendations"]
    for col in pw:
        df[col] = None  # NULL until a week has been processed (all of them today)
    df.loc[df["EmployeeUserId"] == 2, pw] = ["2026-11-09", "2026-11-15", "Strong week.", '["Push upsells."]']
    _, llm, *_ = _run(df, tmp_path, dry_run=True)
    users = {d["KPIs"]["Checkouts"]: d for role, d in llm.calls if role == "user"}
    assert users[140]["PreviousWeek"] == {
        "Start": "2026-11-09", "End": "2026-11-15", "Observations": "Strong week.", "Recommendations": ["Push upsells."]
    }
    assert "PreviousWeek" not in users[10]  # user 1: nothing processed last week
    # The row holds the person's user report, so last week's commentary never goes to a manager report.
    assert all("PreviousWeek" not in d for role, d in llm.calls if role == "manager")


@pytest.mark.parametrize("addr,ok", [(" a@b.co ", True), ("first.last+x@sub.example.gr", True),
                                     ("@", False), (None, False), ("a@b", False), ("a b@c.com", False)])
def test_valid_email(addr, ok):
    assert valid_email(addr) is ok


def test_banner_names_the_intended_person(report_df, tmp_path):
    # A redirect run sends every email to the test address, with a banner saying who it was meant for. The source
    # may hold '@' instead of a real address (GDPR), or the redirect itself (sproc_get_ai_data writes it into every
    # row): then the banner gives only the name, and neither is an error.
    df = report_df.copy()
    df.loc[df["EmployeeUserId"] == 2, "EmployeeEmail"] = "@"
    df.loc[df["EmployeeUserId"] == 7, "EmployeeEmail"] = TEST_EMAIL
    outcomes, _, mailer, _ = _run(df, tmp_path, dry_run=False)
    assert all(to == TEST_EMAIL for to, *_ in mailer.sent)
    (o,) = [o for o in outcomes if o.employee_id == 2]
    assert o.status == "sent" and o.detail == ""
    html = {uid: (tmp_path / "html" / f"{uid}_user.html").read_text(encoding="utf-8") for uid in (2, 7, 9)}
    assert "intended for Nikos Last2</td>" in html[2] and "&lt;@&gt;" not in html[2]
    assert "intended for User7 Last7</td>" in html[7]
    assert "intended for User9 Last9 &lt;user9@example.com&gt;" in html[9]


def test_tenant_logo_in_every_email(report_df, tmp_path):
    logo = "https://cdn.example/acme.png"
    _run(report_df, tmp_path, dry_run=True, logo_url=logo, logo_size=(72, 48), brand_name="ACME S.A.")
    for f in (tmp_path / "html").glob("*.html"):
        html = f.read_text(encoding="utf-8")
        assert f'<img src="{logo}" alt="ACME S.A." width="72" height="48"' in html, f.name


def test_without_redirect_each_person_gets_their_own_address_and_no_banner(report_df, tmp_path):
    outcomes, _, mailer, rec = _run(report_df, tmp_path, dry_run=False, email_to=None)
    assert [to for to, *_ in mailer.sent] == [
        "user1@example.com", "user2@example.com", "user1@example.com", "user7@example.com", "user9@example.com"
    ]
    assert [uid for uid, c in rec.rows if c] == [2, 1, 7, 9]  # person 1's manager report isn't recorded: their row holds the user report
    assert "Test copy" not in (tmp_path / "html" / "2_user.html").read_text(encoding="utf-8")


def _with_copies(df):
    """CC/BCC as sproc_get_ai_data returns them (fetch_ai_data lowercases the names): NULL for most people."""
    df = df.copy()
    df["cc"] = None
    df["bcc"] = None
    df.loc[df["EmployeeUserId"] == 1, ["cc", "bcc"]] = ["boss@example.com", "audit@example.com"]
    df.loc[df["EmployeeUserId"] == 2, "cc"] = " team@example.com; hr@example.com,@"
    return df


def test_without_redirect_cc_and_bcc_come_from_each_persons_row(report_df, tmp_path):
    # A field may hold several addresses (; or ,). Invalid ones are dropped: Wheels Next would fail the whole email.
    _, _, mailer, _ = _run(_with_copies(report_df), tmp_path, dry_run=False, email_to=None)
    assert [(to, cc, bcc) for to, _, _, cc, bcc in mailer.sent] == [
        ("user1@example.com", ["boss@example.com"], ["audit@example.com"]),  # manager report: the manager's own row
        ("user2@example.com", ["team@example.com", "hr@example.com"], []),
        ("user1@example.com", ["boss@example.com"], ["audit@example.com"]),
        ("user7@example.com", [], []),
        ("user9@example.com", [], []),
    ]


def test_redirect_run_never_copies_the_tables_cc_and_bcc(report_df, tmp_path):
    # In a test run the table's CC/BCC may be real people: only the cc/bcc given to the run go out.
    _, _, mailer, _ = _run(_with_copies(report_df), tmp_path, dry_run=False)
    assert {(to, tuple(cc), tuple(bcc)) for to, _, _, cc, bcc in mailer.sent} == {(TEST_EMAIL, (), ())}


@pytest.mark.parametrize("email_to", [TEST_EMAIL, None])
def test_given_cc_and_bcc_go_on_every_email_instead_of_the_tables(report_df, tmp_path, email_to):
    _, _, mailer, _ = _run(
        _with_copies(report_df), tmp_path, dry_run=False, email_to=email_to, cc="c@example.com", bcc="b@example.com"
    )
    assert len(mailer.sent) == 5
    assert {(tuple(cc), tuple(bcc)) for *_, cc, bcc in mailer.sent} == {(("c@example.com",), ("b@example.com",))}


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, []),  # NULL
        (" a@b.co ; c@d.co,e@f.gr ", ["a@b.co", "c@d.co", "e@f.gr"]),
        ("a@b.co;;@", ["a@b.co"]),  # empty and placeholder parts are dropped
    ],
)
def test_addresses(value, expected):
    assert addresses(value) == expected


# --- Managers of managers (directors) ---


def test_director_reports_go_out_with_the_manager_reports_and_are_recorded(org_df, tmp_path):
    outcomes, _, _, rec = _run(org_df, tmp_path, dry_run=False)
    sent = [(o.kind, o.employee_id) for o in outcomes if o.status == "sent"]
    assert sent == [
        ("director", 10), ("director", 12), ("manager", 1), ("user", 2), ("user", 1), ("user", 11), ("user", 7), ("user", 9)
    ]
    assert (tmp_path / "html" / "10_director.html").exists()
    # 10 and 12 get no user report, so their rows hold the director report; 1's holds her user report.
    assert _recorded(rec) == [
        (10, "obs director"), (12, "obs director"),
        (2, "obs user"), (1, "obs user"), (11, "obs user"), (7, "obs user"), (9, "obs user"),
        (3, None), (4, None), (5, None), (6, None), (8, None), (13, None),
    ]


def test_managers_limit_counts_director_reports(org_df, tmp_path):
    # The test sends use --managers 2 --users 1: both director reports and the busiest user.
    outcomes, *_ = _run(org_df, tmp_path, dry_run=True, managers=2, users=1)
    assert [(o.kind, o.employee_id) for o in outcomes] == [("director", 10), ("director", 12), ("user", 2)]


def test_director_llm_gets_team_figures_but_no_emails(org_df, tmp_path):
    _, llm, *_ = _run(org_df, tmp_path, dry_run=True)
    assert "@example.com" not in json.dumps([d for _, d in llm.calls])
    d = next(d for role, d in llm.calls if role == "director")
    assert d["ReportType"] == "director" and d["Currency"] == "EUR"
    assert (d["ActiveEmployees"], d["InactiveEmployees"], d["Totals"]["Checkouts"]) == (6, 1, 162)
    assert [(t["Team"], t["Totals"]["Checkouts"]) for t in d["Teams"]] == [
        ("Maria Last1", 155), ("Your direct reports", 7), ("User5 Last5", 0)
    ]
    assert "PreviousWeek" not in d


def test_without_redirect_invalid_address_is_skipped_before_the_llm(report_df, tmp_path):
    df = report_df.copy()
    df.loc[df["EmployeeUserId"] == 2, "EmployeeEmail"] = "@"
    outcomes, llm, mailer, rec = _run(df, tmp_path, dry_run=False, email_to=None)
    (o,) = [o for o in outcomes if o.employee_id == 2]
    assert o.status == "skipped" and o.detail == "no valid email"
    assert not any(d.get("KPIs", {}).get("Checkouts") == 140 for _, d in llm.calls)
    assert "user2@example.com" not in [to for to, *_ in mailer.sent]
    assert dict(rec.rows)[2] is None  # no email: their row is recorded without commentary
