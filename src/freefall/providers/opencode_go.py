"""OpenCode Go: coding models on a flat monthly subscription, through an
OpenAI-compatible Chat Completions endpoint.

Go's API (https://opencode.ai/inference/go) asks every client outside OpenCode
for two headers besides the key: a client user agent and a stable
`x-opencode-session` per conversation. Without the session header a request
is refused with HTTP 400. The session id is made once per provider instance,
so it stays the same for every turn of a task and changes with the next one.

OpenCode's `#variant` suffix on a model (`deepseek-v4.1-flash#low`) is not
part of the API model id; it selects a reasoning effort. Freefall maps the
efforts Go accepts (`none`, `low`, `medium`, `high`, `max`) to the request's
`reasoning_effort` field and drops an unknown suffix. `deepseek-v4.1-flash`
reasons by default, which delays the first command line, so thinking is off
(`none`) unless a variant or the `reasoning_effort` config says otherwise.
"""

from __future__ import annotations

import uuid

from .. import __version__
from .base import ProviderError
from .openai_compatible import OpenAICompatibleProvider

EFFORTS = {"none", "low", "medium", "high", "max"}
# Models that think unless told not to (checked against Go's live model list).
THINKS_BY_DEFAULT = {"deepseek-v4.1-flash"}


def model_id(model: str) -> str:
    """`deepseek-v4.1-flash#low` -> `deepseek-v4.1-flash`."""
    return model.split("#", 1)[0].strip()


def variant(model: str) -> str:
    """The reasoning effort named by `model#effort`, or "" when none/unknown."""
    _, sep, effort = model.partition("#")
    effort = effort.strip().lower()
    return effort if sep and effort in EFFORTS else ""


class OpenCodeGoProvider(OpenAICompatibleProvider):
    vendor = "opencode-go"

    def __init__(
        self,
        model: str,
        api_key: str | None,
        base_url: str,
        session_id: str | None = None,
        reasoning_effort: str = "",
        config_effort: str = "",
    ):
        name = model_id(model)
        effort = (reasoning_effort or variant(model) or config_effort or "").strip().lower()
        if not effort and name in THINKS_BY_DEFAULT:
            effort = "none"
        super().__init__(name, api_key, base_url, vendor="opencode-go")
        self.session_id = session_id or uuid.uuid4().hex
        self.reasoning_effort = effort if effort in EFFORTS else ""

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError("no OpenCode Go API key (set OPENCODE_API_KEY)")
        h = super().headers()
        h["x-opencode-session"] = self.session_id
        h["user-agent"] = f"freefall/{__version__}"
        return h

    def payload(self, messages, images, max_tokens) -> dict:
        p = super().payload(messages, images, max_tokens)
        if self.reasoning_effort:
            p["reasoning_effort"] = self.reasoning_effort
        return p


def create(model: str, config) -> OpenCodeGoProvider:
    return OpenCodeGoProvider(
        model,
        config.api_key("opencode-go"),
        config.base_url("opencode-go"),
        config_effort=config.reasoning_effort,
    )
