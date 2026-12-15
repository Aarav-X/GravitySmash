"""Opt-in TypeSafe System One adapter. No network access until decide()."""

import os
from time import perf_counter
from uuid import uuid4

import httpx

from ..providers import _http
from .structured import answers, levels, validate

# Re-exported (like decide.openai_decisions.client) so tests can patch it.
client = _http.client
_original_pooled_client = _http.client
# Split timeout passed per-request: _http.client() takes no timeout override.
_TIMEOUT = httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=10.0)


def _pooled_client(base_url=""):
    # A wholesale _http.client monkeypatch (tests) wins; otherwise a
    # module-local `client` patch honoured here, else the pooled client.
    if _http.client is not _original_pooled_client:
        return _http.client(base_url)
    return client(base_url)


class JevDecider:
    def __init__(
        self, model="jev-latest", *, api_key=None, base_url="https://api.typesafe.ai/v1"
    ):
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.name = f"typesafe:{model}"

    async def decide(self, questions, *, text="", images=(), state=None):
        if not questions:
            return []
        validate(questions)
        key = self.api_key or os.environ["TYPESAFE_API_KEY"]
        start = perf_counter()
        items = {}
        for q in questions:
            item = {"instructions": q.instructions, "type": q.kind}
            if q.kind == "predicate":
                item["type"] = "noul"
            elif q.kind == "choice":
                item["criteria"] = {option: option for option in q.options}
            else:
                item["criteria"] = levels(q)
            items[q.name] = item
        evidence = {"text": text, "context": state or {}}
        body = {"model": self.model, "state": evidence, "questions": items}
        if images:
            assets = {
                str(uuid4()): {
                    "type": "image",
                    "format": "jpg",
                    "data_base64": f.b64(),
                }
                for f in images
            }
            evidence["frames"] = list(assets)
            body["assets"] = assets
        # Pooled client: warm TLS reused across calls, never closed here.
        # Auth stays per-request; timeout split is passed per-request
        # because _http.client() accepts no timeout override. The 30s read
        # cap preserves this adapter's previous timeout=30 behaviour.
        response = await _pooled_client(self.base_url).post(
            f"{self.base_url}/systemone",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=_TIMEOUT,
        )
        response.raise_for_status()
        rows = []
        for name, row in response.json()["answers"].items():
            if row["type"] == "noul":
                row = {"type": "predicate", "probability": row["noul"]}
            rows.append(dict(row, name=name))
        return answers(questions, rows, self.name, start)


def create(model, config):
    return JevDecider(
        model or "jev-latest",
        api_key=config.api_key("typesafe"),
        base_url=config.base_url("typesafe") or "https://api.typesafe.ai/v1",
    )
