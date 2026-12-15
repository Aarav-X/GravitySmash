"""0G Private Computer: one key (ZG_API_KEY), models from many labs.

Spec `0g:<model>`, e.g. `0g:glm-5.3-flash`. The router speaks OpenAI Chat
Completions at https://router-api.0g.ai/v1, so frames travel as `image_url`
parts and tools as OpenAI function tools. Trust mode defaults to `private`
(TEE-backed providers only); `verified` asks for verified provenance and
`key` sends no header so the key's default on pc.0g.ai applies.
"""

from __future__ import annotations

from ..config import ZEROG_TRUST_MODES
from .base import ProviderError
from .openai_compatible import OpenAICompatibleProvider

__all__ = ["BASE_URL", "KEY_ENV", "TRUST_HEADER", "TRUST_MODES", "ZerogProvider", "create"]

BASE_URL = "https://router-api.0g.ai/v1"
KEY_ENV = "ZG_API_KEY"
TRUST_HEADER = "X-0G-Provider-Trust-Mode"
TRUST_MODES = ZEROG_TRUST_MODES


class ZerogProvider(OpenAICompatibleProvider):
    vendor = "0g"

    def __init__(self, model: str, api_key: str | None, base_url: str, trust_mode: str = "private"):
        if trust_mode not in TRUST_MODES:
            raise ValueError(f"FREEFALL_0G_TRUST_MODE must be one of {', '.join(TRUST_MODES)}, got {trust_mode!r}")
        super().__init__(model, api_key, base_url)
        self.trust_mode = trust_mode

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError(f"no 0G API key (set {KEY_ENV})")
        h = super().headers()
        if self.trust_mode != "key":
            h[TRUST_HEADER] = self.trust_mode
        return h


def create(model: str, config) -> ZerogProvider:
    return ZerogProvider(model, config.api_key("0g"), config.base_url("0g") or BASE_URL, config.zerog_trust_mode)
