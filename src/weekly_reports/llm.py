"""Observations and Recommendations from the LLM (llama.cpp, OpenAI-compatible API).

The LLM writes only these two sections. Every figure in the email comes from the
database; the KPIs are passed in only so the commentary can refer to them.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from time import monotonic

import httpx

from .config import SETTINGS

SCHEMA = {
    "type": "object",
    "properties": {
        "Observations": {"type": "string"},
        "Recommendations": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 4},
    },
    "required": ["Observations", "Recommendations"],
    "additionalProperties": False,
}

_RULES = """Reply with JSON only: {"Observations": "<2-4 sentences>", "Recommendations": ["<short action>", ...]} with 2-4 recommendations.
Rules:
- Use only the figures in the data. Never invent numbers, names or dates.
- A change percent of null means there was no activity in the previous week to compare with.
- Money values are in the given currency.
- PreviousWeek, when given, is your commentary from last week: follow up on its recommendations where this week's figures show the effect. Don't repeat it.
- Address the reader as "you". No greeting, no sign-off, no markdown.
- Be specific, constructive and professional. English only."""

SYSTEM_PROMPTS = {
    "user": "You review a car-rental counter agent's weekly performance (check-outs, check-ins, "
    "upsell revenue, upsell rental days, walk-ins, average check-out time) against the previous week.\n" + _RULES,
    "manager": "You review a car-rental team's weekly performance for its manager: team totals, "
    "week-over-week changes and the per-employee figures. Point out notable differences between "
    "employees and what the manager can do about them.\n" + _RULES,
    "director": "You review the weekly performance of the car-rental teams under a manager of managers: totals for "
    "everyone under them, week-over-week changes and each team's figures (a team is a manager below them with "
    "everyone under that manager, or their own direct reports). Point out notable differences between teams "
    "and what the reader can do about them.\n" + _RULES,
}

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


class CommentaryError(RuntimeError):
    pass


@dataclass(frozen=True)
class Commentary:
    observations: str
    recommendations: list[str]
    tokens: int = 0  # all tries, failed ones included: stored as TokensUsed
    seconds: float = 0.0  # stored as TimeTakenSecs


def _clean(content: str) -> str:
    text = _THINK.sub("", content).strip()
    match = _FENCE.match(text)
    return match.group(1).strip() if match else text


def _parse(raw: str) -> Commentary:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise CommentaryError(f"not JSON: {e}") from None
    if not isinstance(data, dict) or set(data) != {"Observations", "Recommendations"}:
        raise CommentaryError("expected exactly Observations and Recommendations")
    obs, recs = data["Observations"], data["Recommendations"]
    if not isinstance(obs, str) or not obs.strip():
        raise CommentaryError("empty Observations")
    if not isinstance(recs, list) or not recs or not all(isinstance(r, str) and r.strip() for r in recs):
        raise CommentaryError("Recommendations must be a non-empty list of strings")
    return Commentary(observations=obs.strip(), recommendations=[r.strip() for r in recs])


class LlmClient:
    def __init__(
        self, base_url: str, api_key: str, model: str, client: httpx.Client | None = None, retries: int = SETTINGS["llm"]["retries"]
    ):
        self.url = base_url.rstrip("/") + "/v1/chat/completions"
        self.model = model
        self.retries = retries
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.http = client or httpx.Client(timeout=SETTINGS["llm"]["timeout_s"])
        self.http.headers.update(headers)

    def commentary(self, data: dict, role: str) -> Commentary:
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPTS[role]},
                {"role": "user", "content": json.dumps(data, ensure_ascii=False, default=str)},
            ],
            "temperature": SETTINGS["llm"]["temperature"],
            "response_format": {"type": "json_schema", "json_schema": {"name": "commentary", "schema": SCHEMA}},
            "chat_template_kwargs": {"enable_thinking": False},
        }
        last_error: Exception | None = None
        start, tokens = monotonic(), 0
        for _ in range(self.retries + 1):
            response = self.http.post(self.url, json=body)
            response.raise_for_status()
            reply = response.json()
            tokens += (reply.get("usage") or {}).get("total_tokens", 0)
            content = reply["choices"][0]["message"]["content"] or ""
            try:
                return replace(_parse(_clean(content)), tokens=tokens, seconds=monotonic() - start)
            except CommentaryError as e:
                last_error = e
        raise CommentaryError(f"LLM gave no valid commentary after {self.retries + 1} tries: {last_error}")
