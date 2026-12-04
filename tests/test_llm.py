import json

import httpx
import pytest

from weekly_reports import llm
from weekly_reports.llm import SYSTEM_PROMPTS, CommentaryError, LlmClient

GOOD = {"Observations": "Revenue rose.", "Recommendations": ["Do A.", "Do B."]}


def _reply(content: str, tokens: int | None = None) -> httpx.Response:
    body = {"choices": [{"message": {"role": "assistant", "content": content}}]}
    if tokens is not None:  # llama.cpp reports usage like the OpenAI API
        body["usage"] = {"prompt_tokens": tokens - 10, "completion_tokens": 10, "total_tokens": tokens}
    return httpx.Response(200, json=body)


def _client(contents, seen=None, api_key=""):
    """contents: one reply per request, as text or (text, total_tokens)."""
    contents = list(contents)

    def handler(request):
        if seen is not None:
            seen.append(request)
        item = contents.pop(0)
        return _reply(*item) if isinstance(item, tuple) else _reply(item)

    return LlmClient("http://llm:8081/", api_key, "m1", client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_request_shape_and_the_two_sections_back():
    seen = []
    result = _client([json.dumps(GOOD, ensure_ascii=False)], seen).commentary(
        {"Checkouts": 140, "UpsellRevenue": 14120.0}, role="user"
    )
    (req,) = seen
    assert str(req.url) == "http://llm:8081/v1/chat/completions"
    assert "authorization" not in req.headers  # empty key -> no header
    body = json.loads(req.content)
    assert body["model"] == "m1"
    assert "response_format" in body
    assert "14120" in body["messages"][-1]["content"]  # the figures go only in the user message
    assert (result.observations, result.recommendations) == ("Revenue rose.", ["Do A.", "Do B."])
    assert result.tokens == 0  # the reply had no usage


def test_api_key_sent_as_bearer_when_set():
    seen = []
    _client([json.dumps(GOOD)], seen, api_key="k").commentary({}, role="user")
    assert seen[0].headers["authorization"] == "Bearer k"


def test_strips_think_block_and_code_fence():
    raw = json.dumps(GOOD)
    result = _client([f"<think>hmm</think>\n```json\n{raw}\n```"]).commentary({}, role="manager")
    assert (result.observations, result.recommendations) == ("Revenue rose.", ["Do A.", "Do B."])


def test_retries_invalid_replies_and_counts_every_try(monkeypatch):
    # Stored as TokensUsed / TimeTakenSecs: what the report cost, failed tries included.
    ticks = iter([100.0, 104.5])
    monkeypatch.setattr(llm, "monotonic", lambda: next(ticks))
    seen = []
    replies = [("not json", 300), (json.dumps({"Observations": "x"}), 50), (json.dumps(GOOD), 450)]
    result = _client(replies, seen).commentary({}, role="user")
    assert len(seen) == 3
    assert result.observations == "Revenue rose."
    assert result.tokens == 800
    assert result.seconds == 4.5


def test_gives_up_after_retries():
    with pytest.raises(CommentaryError):
        _client(["nope", "nope", "nope"]).commentary({}, role="user")


def test_each_role_has_its_prompt():
    # sproc_get_ai_data returns last week's commentary (pw* columns); the pipeline passes it as PreviousWeek.
    assert "PreviousWeek" in SYSTEM_PROMPTS["user"]
    # A manager of managers: the commentary compares teams, not employees.
    assert "teams" in SYSTEM_PROMPTS["director"]
    assert _client([json.dumps(GOOD)]).commentary({}, role="director").observations == "Revenue rose."


@pytest.mark.parametrize(
    "bad",
    [
        {"Observations": "", "Recommendations": ["a"]},
        {"Observations": "x", "Recommendations": []},
        {"Observations": "x", "Recommendations": "a"},
        {"Observations": "x", "Recommendations": ["a"], "Extra": 1},
    ],
)
def test_rejects_wrong_shape(bad):
    with pytest.raises(CommentaryError):
        _client([json.dumps(bad)] * 3).commentary({}, role="user")
