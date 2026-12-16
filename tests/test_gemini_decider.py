"""Gemini Decisions wire contract and safety failures, entirely offline."""

import asyncio
import json

import httpx
import pytest

from freefall.decide import gemini_decisions, get_decider
from freefall.decide.base import Frame, MalformedDecision, risk, step_done, target

SPEC = "gemini:gemini-decision-2"


def run(monkeypatch, handler, questions, **inputs):
    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            monkeypatch.setattr(gemini_decisions, "client", lambda url: http)
            return await get_decider(SPEC).decide(questions, **inputs)

    monkeypatch.setenv("GEMINI_API_KEY", "placeholder")
    monkeypatch.delenv("FREEFALL_GEMINI_BASE_URL", raising=False)
    return asyncio.run(main())


def test_mixed_batch(monkeypatch):
    def handler(request):
        assert request.method == "POST"
        assert str(request.url) == "https://generativelanguage.googleapis.com/v1beta/decisions"
        assert request.headers["x-goog-api-key"] == "placeholder"
        body = json.loads(request.content)
        assert body["model"] == "gemini-decision-2"
        assert body["input"] == [
            {"type": "text", "text": "Save draft"},
            {"type": "text", "text": '{"app": "Mail"}'},
            {"type": "image", "mime_type": "image/jpeg", "data": "YWJj"},
        ]
        questions = body["questions"]
        assert questions["step_done"] == {"type": "noul", "instructions": step_done().instructions}
        assert questions["target"]["criteria"] == {"Send": "", "Save": ""}
        assert len(questions["risk"]["criteria"]) == 3
        return httpx.Response(
            200,
            json={
                "answers": {
                    "risk": {"type": "score", "score": 1.2, "probabilities": {"0": 0, "1": 0.8, "2": 0.2}},
                    "target": {
                        "type": "choice",
                        "choice": "Save",
                        "probabilities": {"Save": 0.9, "Send": 0.1},
                        "confidence": 0.8,
                    },
                    "step_done": {"type": "noul", "noul": 0.25},
                }
            },
        )

    done, choice, score = run(
        monkeypatch,
        handler,
        [step_done(), target(["Send", "Save"]), risk(3)],
        text="Save draft",
        state={"app": "Mail"},
        images=[Frame(b"abc", 1, 1, 0)],
    )
    assert done.probability == 0.25 and done.backend == SPEC
    assert choice.choice == "Save" and choice.confidence == 0.8
    assert choice.probabilities == {"Save": 0.9, "Send": 0.1}
    assert score.score == 1.2


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(403, text="private"),
        httpx.Response(200, text="private"),
        httpx.Response(200, json={"answers": {}}),
        httpx.Response(200, json={"answers": {"risk": {"type": "noul", "noul": 0}}}),
        httpx.Response(200, json={"answers": {"risk": {"type": "score", "score": False}}}),
        httpx.Response(200, json={"answers": {"risk": {"type": "score", "score": 5}}}),
    ],
)
def test_bad_reply_fails_closed(monkeypatch, response):
    with pytest.raises(MalformedDecision) as exc:
        run(monkeypatch, lambda request: response, [risk()], text="private")
    assert "private" not in str(exc.value)


def test_no_request(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    decider = get_decider(SPEC)
    assert asyncio.run(decider.decide([])) == []
    with pytest.raises(ValueError, match="Missing Gemini"):
        asyncio.run(decider.decide([risk()]))
    with pytest.raises(ValueError, match="requires"):
        get_decider("gemini:other")
