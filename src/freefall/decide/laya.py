"""Laya command gate on your own computer (`laya[:<model>]`), no key.

A fine-tuned Laya checkpoint (ModernBERT-large, Apache-2.0) answers one
question: is this speech an instruction for the computer
(`addressed_to_agent`)? It runs in about 50 ms on an Apple silicon GPU,
behind `laya-serve` on 127.0.0.1, so the transcript never leaves the
computer. The weights and how they were trained:
https://huggingface.co/bish/laya-command-gate

Only `addressed_to_agent` goes to the server, and always with the wording the
checkpoint was trained on (TRAINED_QUESTION): with other wording it starts
more often on side talk. Every other question (risk, step_done, target,
intent_complete ...) is answered by the offline `local` decider, so the
safety gate behaves exactly as it does with `--decider local`.

A reply that is not a usable answer (an error status, no JSON, a missing or
out-of-range probability) raises MalformedDecision. A server that cannot be
reached raises too: the speech check then skips the utterance, it never
guesses "addressed". No key is sent, and errors never echo the reply body or
the URL.
"""

from __future__ import annotations

import asyncio
from time import perf_counter

from ..providers._http import client
from .base import Answer, MalformedDecision
from .jev import systemone_answers
from .local import LocalDecider
from .structured import validate

DEFAULT_BASE_URL = "http://127.0.0.1:8000/v1"
# The name laya-serve registers the checkpoint under (LAYA_EXTRA_MODELS). A
# named model is pinned: the server never routes to the untuned weights.
MODEL = "command-gate"
GATED = "addressed_to_agent"
# The checkpoint was tuned on transcripts after a wake word, with this exact
# question. It also works on push-to-talk and hands-free speech (37/40 on a
# held-out set, see the model card); other wording costs accuracy.
TRAINED_QUESTION = (
    "A user said the wake word 'Hey Meg' to their Mac assistant, then said this text. "
    "Is this an instruction for the computer?"
)


class LayaDecider:
    def __init__(self, model: str = MODEL, *, base_url: str = DEFAULT_BASE_URL):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.name = f"laya:{model}"
        self.local = LocalDecider()

    async def _gate(self, question, text: str) -> Answer:
        start = perf_counter()
        body = {
            "model": self.model,
            # A plain string, as in the training data.
            "state": text,
            "questions": {question.name: {"type": "noul", "instructions": TRAINED_QUESTION}},
        }
        response = await client(self.base_url).post(f"{self.base_url}/systemone", json=body, timeout=10)
        if response.status_code >= 400:
            raise MalformedDecision(f"Laya server answered HTTP {response.status_code}")
        try:
            return systemone_answers([question], response.json(), self.name, start)[0]
        except (ValueError, RecursionError):
            raise MalformedDecision("Laya server sent no usable answer") from None

    async def decide(self, questions, *, text="", images=(), state=None):
        if not questions:
            return []
        validate(questions)
        gated = [q for q in questions if q.name == GATED and q.kind == "predicate"]
        rest = [q for q in questions if q not in gated]
        if gated and not text.strip():
            raise ValueError("the Laya gate reads the transcript and got no text")
        jobs = [self._gate(q, text) for q in gated]
        if rest:
            jobs.append(self.local.decide(rest, text=text, images=images, state=state))
        results = await asyncio.gather(*jobs)
        by_name: dict[str, Answer] = {a.name: a for a in results[: len(gated)]}
        if rest:
            by_name.update({a.name: a for a in results[-1]})
        return [by_name[q.name] for q in questions]


def create(model, config):
    return LayaDecider(model or MODEL, base_url=config.base_url("laya") or DEFAULT_BASE_URL)
