"""OmniRoute: a local-first OpenAI-compatible gateway (`omniroute:<model>`).

OmniRoute routes requests to many upstream providers behind one `/v1` endpoint
(default `http://127.0.0.1:20128/v1`). Model ids are the ones its dashboard or
`GET /v1/models` returns, e.g. `omniroute:openai/gpt-4o`.
"""

from __future__ import annotations

from .base import ProviderError
from .openai_compatible import OpenAICompatibleProvider

BASE_URL = "http://127.0.0.1:20128/v1"
KEY_ENV = "OMNIROUTE_API_KEY"


class OmniRouteProvider(OpenAICompatibleProvider):
    vendor = "omniroute"

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError(f"no OmniRoute API key (set {KEY_ENV})")
        return super().headers()


def create(model: str, config) -> OmniRouteProvider:
    return OmniRouteProvider(model, config.api_key("omniroute"), config.base_url("omniroute"))
