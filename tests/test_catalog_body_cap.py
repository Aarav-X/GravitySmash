"""The catalog request must not hold a whole body before it checks the size.

`catalog.fetch` GETs a public model list from the provider's gateway. The size
was checked on `resp.content`, after httpx had read and kept the entire answer,
so a server that answered with gigabytes was buffered in memory before the 16 MB
limit could refuse it. The body is now streamed and the limit is applied while it
arrives.
"""

from __future__ import annotations

import httpx
import pytest

from freefall import catalog

URL = "https://openrouter.ai/api/v1/models"


def test_a_body_past_the_cap_is_refused_while_it_arrives():
    def body():
        yield b"x" * (catalog.MAX_BYTES + 1)
        raise AssertionError("the body was read past the cap")

    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=body()))
    with pytest.raises(catalog.CatalogError, match="larger than"):
        catalog.fetch(URL, transport=transport)


def test_a_model_list_within_the_cap_still_parses():
    body = b'{"data": [{"id": "google/gemini-2.5-flash", "architecture": {"input_modalities": ["text", "image"]}}]}'
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    parsed = catalog.parse("openrouter", catalog.fetch(URL, transport=transport))
    assert [m.id for m in parsed] == ["google/gemini-2.5-flash"]
