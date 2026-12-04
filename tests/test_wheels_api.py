import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from weekly_reports.wheels_api import WheelsApiError, WheelsClient, data_uri_attachment

LOGO = {"filename": "logo.jpeg", "attachmentType": "base64", "source": "TE9HTw=="}


def envelope(result=None, success=True, errors=()):
    return {"Success": success, "Errors": list(errors), "Warnings": [], "Result": result}


class FakeServer:
    def __init__(self, token_bodies=None, email_statuses=None):
        self.token_bodies = list(token_bodies or [envelope({"Token": "t1"}), envelope({"Token": "t2"})])
        self.email_statuses = list(email_statuses or [])
        self.email_bodies = []
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if request.url.path == "/sys/v1/auth/token":
            return httpx.Response(200, json=self.token_bodies.pop(0))
        if request.url.path == "/sys/v1/email":
            status = self.email_statuses.pop(0) if self.email_statuses else 200
            return httpx.Response(status, json=self.email_bodies.pop(0) if self.email_bodies else envelope())
        return httpx.Response(404)

    def of(self, path):
        return [r for r in self.requests if r.url.path == path]


def _client(server, base="https://wn.example.dev/", **kw):
    return WheelsClient(base, "key", "sec", client=httpx.Client(transport=httpx.MockTransport(server)), **kw)


def test_token_and_email_request_shapes():
    server = FakeServer()
    _client(server).send_email("a@x.com", "S", "<p>b</p>")
    (tok,) = server.of("/sys/v1/auth/token")
    assert str(tok.url) == "https://wn.example.dev/sys/v1/auth/token"
    assert json.loads(tok.content) == {"apiKey": "key", "secret": "sec"}
    assert "authorization" not in tok.headers
    (mail,) = server.of("/sys/v1/email")
    assert mail.headers["x-wheels-api-token"] == "t1"
    assert "authorization" not in mail.headers
    assert json.loads(mail.content) == {
        "to": ["a@x.com"],
        "subject": "S",
        "body": "<p>b</p>",
        "bodyFormat": "html",
        "priority": "normal",
        "settingsProvider": "public",
        "attachments": [],
    }


def test_cc_and_bcc_go_as_lists():
    # Wheels Next takes "cc"/"bcc" as lists of addresses, like "to". Without them the body is as above.
    server = FakeServer()
    _client(server).send_email("a@x.com", "S", "b", cc=["c@x.com", "d@x.com"], bcc=["e@x.com"])
    body = json.loads(server.of("/sys/v1/email")[0].content)
    assert (body["to"], body["cc"], body["bcc"]) == (["a@x.com"], ["c@x.com", "d@x.com"], ["e@x.com"])


def test_delayed_email_has_a_utc_date_and_the_defer_attachment():
    # Wheels Next's delayed sender crashes with a 500 on an email without attachments
    # (2026-12-01): until that's fixed, delayed emails carry one. Emails sent now don't.
    server = FakeServer()
    c = _client(server, defer_attachment=LOGO)
    c.send_email("a@x.com", "S", "b", defer=datetime(2026, 12, 7, 9, 0, tzinfo=timezone(timedelta(hours=2))))
    c.send_email("a@x.com", "S", "b")
    delayed, now = (json.loads(m.content) for m in server.of("/sys/v1/email"))
    assert delayed["deferDate"] == "2026-12-07T07:00:00Z"
    assert delayed["attachments"] == [LOGO]
    assert now["attachments"] == [] and "deferDate" not in now


def test_data_uri_becomes_a_base64_attachment():
    assert data_uri_attachment("data:image/jpeg;base64,TE9HTw==", "logo") == LOGO


def test_token_reused_across_sends():
    server = FakeServer()
    c = _client(server)
    c.send_email("a@x.com", "S", "b")
    c.send_email("a@x.com", "S", "b")
    assert len(server.of("/sys/v1/auth/token")) == 1


def test_expired_token_is_refreshed_once():
    server = FakeServer(email_statuses=[401, 200])
    _client(server).send_email("a@x.com", "S", "b")
    mails = server.of("/sys/v1/email")
    assert [m.headers["x-wheels-api-token"] for m in mails] == ["t1", "t2"]


def test_send_failure_raises():
    server = FakeServer(email_statuses=[500])
    with pytest.raises(httpx.HTTPStatusError):
        _client(server).send_email("a@x.com", "S", "b")


def test_failure_envelope_raises_with_its_errors():
    # HTTP 200 can still be a failure ({"Success": false, "Errors": [...]}), from either call.
    server = FakeServer(token_bodies=[envelope(None, success=False, errors=["Invalid secret"])])
    with pytest.raises(WheelsApiError, match="Invalid secret"):
        _client(server).send_email("a@x.com", "S", "b")
    server = FakeServer()
    server.email_bodies = [envelope(None, success=False, errors=["Bad recipient"])]
    with pytest.raises(WheelsApiError, match="Bad recipient"):
        _client(server).send_email("a@x.com", "S", "b")
