"""Non-secret Windows app settings (`~/.freefall/winapp.json`) and local-server probes.

API keys never go here: they live in the DPAPI key store (`secrets.py`).
"""

from __future__ import annotations

import json
import os
import tempfile
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Config fields saved to disk. Anything else in the file is ignored on load.
PERSISTED = (
    "provider",
    "stt",
    "stt_language",
    "decider",
    "live_provider",
    "speak_replies",
    "confirmations",
    "mode",
    "hotkey",
    "open_box_hotkey",
    "stt_base_url",
    "privacy_ack",
    "theme",
    "accent",
)
# Decider values the brain does not accept: "off" is not a decider.
_BAD_DECIDERS = {"off"}
# STT hints that never worked: bare "local" and "deepgram" are not valid specs here.
_BAD_STT = {"local"}


def settings_path() -> Path:
    return Path.home() / ".freefall" / "winapp.json"


def sanitize(data: dict[str, Any]) -> dict[str, Any]:
    """Keep only known fields with the right type, and drop broken values."""
    out: dict[str, Any] = {}
    for name in PERSISTED:
        if name not in data:
            continue
        v = data[name]
        if name in ("speak_replies", "confirmations", "privacy_ack"):
            if isinstance(v, bool):
                out[name] = v
        elif isinstance(v, str):
            out[name] = v.strip()
    if "theme" in out and out["theme"].lower() not in ("system", "light", "dark"):
        del out["theme"]
    if "accent" in out:
        from .theme import valid_accent

        out["accent"] = valid_accent(out["accent"])
    if out.get("decider", "").lower() in _BAD_DECIDERS:
        out["decider"] = ""
    if out.get("stt", "").lower() in _BAD_STT:
        out["stt"] = ""
    return out


def load(path: Path | None = None) -> dict[str, Any]:
    p = path or settings_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return sanitize(data) if isinstance(data, dict) else {}


def save(values: dict[str, Any], path: Path | None = None) -> None:
    p = path or settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".winapp-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(sanitize(values), f, indent=2)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def apply_to(cfg: Any, values: dict[str, Any]) -> None:
    """Copy saved values onto a WinAppConfig (unknown attributes are skipped)."""
    for k, v in sanitize(values).items():
        if hasattr(cfg, k):
            setattr(cfg, k, v)
    post = getattr(cfg, "__post_init__", None)
    if callable(post):
        post()  # re-checks the mode against what this OS supports


def collect(cfg: Any) -> dict[str, Any]:
    return {k: getattr(cfg, k) for k in PERSISTED if hasattr(cfg, k)}


# ------------------------------------------------------------ local servers
@dataclass
class Probe:
    name: str
    url: str
    up: bool = False
    models: list[str] = field(default_factory=list)

    @property
    def badge(self) -> str:
        return "running" if self.up else "not running"


OLLAMA_URL = "http://127.0.0.1:11434"
WHISPER_URL = "http://127.0.0.1:8178/v1"


def _get_json(url: str, timeout: float) -> Any:
    # No environment proxies for loopback.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as r:  # noqa: S310 - fixed loopback URLs
        return json.loads(r.read(1_000_000))


def probe_ollama(base: str = OLLAMA_URL, timeout: float = 0.6, fetch=_get_json) -> Probe:
    p = Probe("Ollama", base)
    try:
        data = fetch(base.rstrip("/") + "/api/tags", timeout)
        p.models = [str(m.get("name")) for m in data.get("models", []) if isinstance(m, dict) and m.get("name")]
        p.up = True
    except Exception:
        try:
            data = fetch(base.rstrip("/") + "/v1/models", timeout)
            p.models = [str(m.get("id")) for m in data.get("data", []) if isinstance(m, dict) and m.get("id")]
            p.up = True
        except Exception:
            p.up = False
    return p


def probe_whisper(base: str = WHISPER_URL, timeout: float = 0.6, fetch=_get_json) -> Probe:
    p = Probe("whisper.cpp", base)
    try:
        data = fetch(base.rstrip("/") + "/models", timeout)
        p.models = [str(m.get("id")) for m in data.get("data", []) if isinstance(m, dict) and m.get("id")]
        p.up = True
    except Exception:
        p.up = False
    return p


def probe_local(fetch=_get_json) -> list[Probe]:
    return [probe_ollama(fetch=fetch), probe_whisper(fetch=fetch)]


# ------------------------------------------------------------ auto setup
# Planner order when the default (OpenRouter) has no key: first vendor with a key wins.
_PLANNER_ORDER = ("openrouter", "gemini", "groq", "anthropic", "openai", "deepseek")


def auto_stt(config, env=None) -> str | None:
    """Spec for the first vendor with a key (openai, groq, gemini, gnani), else None.

    Only for filling a blank choice in this app: callers never use it when the user chose one."""
    from ..audio.stt import DEFAULT_STT_MODELS

    env = os.environ if env is None else env
    for vendor in ("openai", "groq", "gemini", "gnani"):
        if any(env.get(n) for n in config.key_envs.get(vendor, [])):
            return f"{vendor}:{DEFAULT_STT_MODELS.get(vendor, '')}".rstrip(":")
    return None


def auto_setup(provider: str, stt: str, env: dict[str, str]) -> tuple[str, str]:
    """Pick a working planner and speech backend from the keys we hold.

    Only fills what the user left empty; an explicit choice is never changed.
    `env` is the process environment plus the app's stored keys."""
    from ..cli import DEFAULT_PING_MODELS
    from ..config import Config

    cfg = Config()
    if not provider:
        for vendor in _PLANNER_ORDER:
            if any(env.get(n) for n in cfg.key_envs.get(vendor, [])):
                provider = "" if vendor == "openrouter" else DEFAULT_PING_MODELS.get(vendor, "")
                break
    if not stt and not any(env.get(n) for n in cfg.key_envs.get("openai", [])):
        stt = auto_stt(cfg, env) or ""
    return provider, stt
