"""Wheels Next API: auth token + HTML email."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx

from .config import SETTINGS


class WheelsApiError(RuntimeError):
    """The API answered, but with Success = false."""


def _result(response: httpx.Response):
    """Responses come as {Success, Errors, Warnings, Result}; HTTP 200 can still be a failure."""
    response.raise_for_status()
    data = response.json() if response.content else {}
    if isinstance(data, dict) and data.get("Success") is False:
        raise WheelsApiError(f"{response.request.url.path}: {data.get('Errors') or 'Success = false'}")
    return data.get("Result") if isinstance(data, dict) else None


def data_uri_attachment(uri: str, name: str) -> dict:
    """A data: URI (an embedded logo) as a Wheels Next base64 attachment, named name.<image subtype>."""
    meta, data = uri.split(",", 1)  # "data:image/jpeg;base64", "<base64>"
    return {"filename": f"{name}.{meta.split('/')[1].split(';')[0]}", "attachmentType": "base64", "source": data}


class WheelsClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        secret: str,
        client: httpx.Client | None = None,
        defer_attachment: dict | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.secret = secret
        self.http = client or httpx.Client(timeout=SETTINGS["wheels"]["timeout_s"])
        self._token: str | None = None
        # TODO: remove once Wheels Next is fixed. Its delayed sender fails with a 500 on an email
        # without attachments, so delayed emails carry this.
        self.defer_attachment = defer_attachment

    def _fetch_token(self) -> str:
        # No Authorization header on this call, by spec.
        response = self.http.post(f"{self.base_url}/sys/v1/auth/token", json={"apiKey": self.api_key, "secret": self.secret})
        result = _result(response)
        if not isinstance(result, dict) or not result.get("Token"):
            raise WheelsApiError("Token response has no Result.Token")
        return result["Token"]

    def send_email(
        self, to: str, subject: str, html: str, defer: datetime | None = None, cc: list[str] = (), bcc: list[str] = ()
    ) -> None:
        body = {
            "to": [to],
            "subject": subject,
            "body": html,
            "bodyFormat": "html",
            "priority": SETTINGS["wheels"]["priority"],
            "settingsProvider": SETTINGS["wheels"]["settings_provider"],
            "attachments": [],
        }
        if cc:
            body["cc"] = list(cc)
        if bcc:
            body["bcc"] = list(bcc)
        if defer is not None:
            body["deferDate"] = defer.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if self.defer_attachment:
                body["attachments"] = [self.defer_attachment]
        # Tokens live a few minutes: fetch lazily, refresh once if the server says it expired.
        for attempt in range(2):
            if self._token is None:
                self._token = self._fetch_token()
            response = self.http.post(f"{self.base_url}/sys/v1/email", json=body, headers={"X-Wheels-Api-Token": self._token})
            if response.status_code == 401 and attempt == 0:
                self._token = None
                continue
            _result(response)
            return
