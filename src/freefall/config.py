"""Typed configuration from TOML + environment + CLI overrides.

Lookup order (later wins): defaults, ~/.config/freefall/config.toml,
./freefall.toml, environment (FREEFALL_*), CLI flags.

API keys are never stored in config. Config only names the environment
variable that holds each key, so `secret-run exec --use NAME` style injection
works without the key touching disk.
"""
from __future__ import annotations

import ipaddress
import os
import sys
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# vendor -> env var names tried in order
DEFAULT_KEY_ENVS: dict[str, list[str]] = {
    "openai": ["OPENAI_API_KEY"],
    "anthropic": ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"],
    "gemini": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
    "openrouter": ["OPENROUTER_API_KEY"],
    "openai-compatible": ["OPENAI_COMPATIBLE_API_KEY"],
    "deepgram": ["DEEPGRAM_API_KEY"],
    "typesafe": ["TYPESAFE_API_KEY"],
    "dashscope": ["DASHSCOPE_API_KEY"],
    # Bearer key of a dexter-server started with DEXTER_SERVER_KEY (optional).
    "dexter": ["FREEFALL_DEXTER_KEY"],
}

DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openrouter": "https://openrouter.ai/api/v1",
    "ollama": "http://localhost:11434/v1",
    "lmstudio": "http://localhost:1234/v1",
    "vllm": "http://localhost:8000/v1",
    "openai-compatible": "http://localhost:8000/v1",
}

FREEFALL_ENVS = {
    "FREEFALL_POINTER": "pointer",
    "FREEFALL_DEXTER_URL": "dexter_url",
    "FREEFALL_POINTER_GUARD_BOX": "pointer_guard_box",
    "FREEFALL_DEXTER_ALLOW_CLEARTEXT": "dexter_allow_cleartext",
}

CONFIG_PATHS = [
    Path.home() / ".config" / "freefall" / "config.toml",
    Path("freefall.toml"),
]

# Keys never trusted from a working-directory ./freefall.toml: a checked-out
# repo must not be able to reroute API traffic, swap key env vars, weaken the
# safety check, or plant a brain token just by being run from. The user
# config (~/.config/freefall/config.toml) and an explicit --config path keep
# full trust; environment overrides still apply after the file is stripped.
_CWD_CONFIG_SENSITIVE_KEYS = frozenset(
    {"base_urls", "keys", "risk_check", "dexter_allow_cleartext", "brain_token"}
)


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False  # any other name may resolve off this machine


@dataclass
class Config:
    provider: str = "openrouter:google/gemini-3.1-flash-lite"
    decider: str = "openai:gpt-6-luna"
    dry_run: bool = True

    # capture
    max_edge: int = 1280
    fps: float = 4.0
    jpeg_quality: int = 70
    change_threshold: float = 1.5  # mean abs diff (0..255) on a small gray thumbnail
    heartbeat_s: float = 2.0  # keep a frame at least this often even if unchanged
    ring_size: int = 8
    display: int = 0  # 0 = display under the cursor, else CGDirectDisplayID index (1-based)
    exclude_bundle_ids: list[str] = field(default_factory=list)

    # brain
    # Shared secret between the Swift client and this brain, from
    # FREEFALL_BRAIN_TOKEN (the env loop in load_config maps the field name).
    # Empty = legacy unauthenticated mode (loopback binds only; see serve).
    # Never logged: public_dict redacts it and telemetry excludes it.
    brain_token: str = ""
    max_turns: int = 6
    max_seconds: float = 120.0
    max_tokens: int = 600
    # Cumulative planner input+output token budget per run; 0 = unlimited.
    # Live mode has its own budget (usage + decision tokens).
    max_total_tokens: int = 0
    live_token_budget: int = 0  # 0 = unlimited
    frames_per_turn: int = 1
    app_response_timeout_s: float = 1.5
    coordinate_space: str = "auto"  # how the planner writes X Y: auto (per provider) | pixels | norm1000

    # safety
    risk_threshold: float = 0.6  # normalized 0..1; at or above needs confirmation
    risk_timeout_s: float = 2.5
    risk_check: str = "mutating"  # "mutating" | "off"

    # pointer lane: the planner writes `point "Click the Apply button"` and a
    # pointer model does the mouse work. Off unless set. FREEFALL_POINTER and
    # FREEFALL_DEXTER_URL set these from the environment.
    pointer: str = ""  # "" | "dexter" | "dexter:ws://host:port/ws"
    dexter_url: str = ""
    pointer_max_seconds: float = 20.0
    # When the screen does not show the effect, Dexter presses again. Cap it.
    pointer_max_presses: int = 2
    # "x0,y0,x1,y1" in frame pixels (with a target app the frame is the app
    # crop, so these are crop-relative): refuse any frame lit outside this box
    # (privacy.check). For benches and tests against one fixture app.
    pointer_guard_box: str = ""
    # ws:// to a host that is not this Mac is refused unless this is set.
    dexter_allow_cleartext: bool = False

    # voice
    stt: str = "openai:gpt-4o-mini-transcribe"
    partial_every_s: float = 1.0

    # live mode (README: Live mode)
    live_provider: str = "gemini-live:gemini-4-live"
    grounder: str = "gemini-computer-use:gemini-3.5-flash-lite"  # "" = AX only
    live_silence_ms: int = 300  # end-of-speech silence before the live model answers

    # storage
    runs_dir: str = "runs"
    log_sessions: bool = False  # serve: write one JSONL timing log per app session to runs_dir
    data_dir: str = str(Path.home() / ".freefall")

    key_envs: dict[str, list[str]] = field(default_factory=lambda: {k: list(v) for k, v in DEFAULT_KEY_ENVS.items()})
    base_urls: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_BASE_URLS))

    # ---- secrets (never stored, read from env at call time) ----
    def api_key(self, vendor: str) -> str | None:
        for name in self.key_envs.get(vendor, []):
            value = os.environ.get(name)
            if value:
                return value
        return None

    def api_key_source(self, vendor: str) -> str | None:
        """Name of the env var that supplies the key (never the value)."""
        for name in self.key_envs.get(vendor, []):
            if os.environ.get(name):
                return name
        return None

    def base_url(self, vendor: str) -> str:
        env = os.environ.get(f"FREEFALL_{vendor.upper().replace('-', '_')}_BASE_URL")
        url = (env or self.base_urls.get(vendor) or "").rstrip("/")
        if not url:
            return ""
        try:
            parts = urlsplit(url)
            # .port/.hostname can raise ValueError on a malformed netloc.
            host = parts.hostname
            _ = parts.port
            has_userinfo = parts.username is not None or parts.password is not None or "@" in parts.netloc
        except ValueError:
            raise ValueError(f"base URL for {vendor!r} is not a valid URL") from None
        if has_userinfo:
            # Never echo the URL: it carries the credential.
            raise ValueError(f"base URL for {vendor!r} must not contain credentials")
        if parts.scheme not in ("http", "https") or not host:
            raise ValueError(f"base URL for {vendor!r} must be an http:// or https:// URL")
        if (
            parts.scheme == "http"
            and not _is_loopback_host(host)
            and os.environ.get("FREEFALL_ALLOW_CLEARTEXT_BASE_URL") != "1"
        ):
            raise ValueError(
                f"base URL for {vendor!r} uses cleartext http:// to non-loopback host {host!r}; "
                "use https:// (or a loopback tunnel, e.g. ssh -L, to a local port), or set "
                "FREEFALL_ALLOW_CLEARTEXT_BASE_URL=1 to allow cleartext to this host"
            )
        return url

    def set_key_env(self, vendor: str, env_name: str) -> None:
        envs = self.key_envs.setdefault(vendor, [])
        if env_name in envs:
            envs.remove(env_name)
        envs.insert(0, env_name)

    def public_dict(self) -> dict[str, Any]:
        """Config for logs. Contains env var names only, never values."""
        out = {f.name: getattr(self, f.name) for f in fields(self)}
        if out.get("brain_token"):
            out["brain_token"] = "<redacted>"
        return out


def _apply(cfg: Config, data: dict[str, Any]) -> None:
    names = {f.name for f in fields(cfg)}
    for key, value in data.items():
        key = key.replace("-", "_")
        if key == "keys" and isinstance(value, dict):
            for vendor, env_name in value.items():
                cfg.set_key_env(vendor, str(env_name))
        elif key == "base_urls" and isinstance(value, dict):
            cfg.base_urls.update({k: str(v) for k, v in value.items()})
        elif key in names:
            setattr(cfg, key, value)


def _coerce(current: Any, raw: str, env_name: str | None = None) -> Any:
    if isinstance(current, bool):
        value = raw.strip().lower()
        if value in {"1", "true", "yes", "on"}:
            return True
        if value in {"0", "false", "no", "off"}:
            return False
        raise ValueError(
            f"invalid boolean value for {env_name or 'boolean env var'}: {raw!r} "
            "(expected 1/0, true/false, yes/no, or on/off)"
        )
    if isinstance(current, int):
        return int(raw)
    if isinstance(current, float):
        return float(raw)
    if isinstance(current, list):
        return [p for p in raw.split(",") if p]
    return raw


def load_config(path: str | Path | None = None, overrides: dict[str, Any] | None = None) -> Config:
    cfg = Config()
    paths = [Path(path)] if path else CONFIG_PATHS
    for p in paths:
        if p.is_file():
            with p.open("rb") as fh:
                data = tomllib.load(fh)
            # A default ./freefall.toml in the working directory is untrusted
            # (it may ride along with a cloned repo): strip sensitive keys
            # before applying. An explicit --config path and the user config
            # are trusted and keep them.
            if path is None and p == Path("freefall.toml"):
                stripped = [
                    str(k) for k in data if str(k).replace("-", "_") in _CWD_CONFIG_SENSITIVE_KEYS
                ]
                if stripped:
                    print(
                        "warning: ignoring sensitive keys from ./freefall.toml "
                        f"(working-directory config is untrusted): {', '.join(stripped)}",
                        file=sys.stderr,
                        flush=True,
                    )
                    data = {
                        k: v
                        for k, v in data.items()
                        if str(k).replace("-", "_") not in _CWD_CONFIG_SENSITIVE_KEYS
                    }
            _apply(cfg, data)
    for f in fields(cfg):
        raw = os.environ.get(f"FREEFALL_{f.name.upper()}")
        if raw is not None and not isinstance(getattr(cfg, f.name), dict):
            setattr(cfg, f.name, _coerce(getattr(cfg, f.name), raw, f"FREEFALL_{f.name.upper()}"))
    for env, name in FREEFALL_ENVS.items():
        if os.environ.get(env):
            setattr(cfg, name, _coerce(getattr(cfg, name), os.environ[env], env))
    if overrides:
        _apply(cfg, {k: v for k, v in overrides.items() if v is not None})
    return cfg


def split_spec(spec: str) -> tuple[str, str]:
    """"openrouter:google/gemini-2.5-flash" -> ("openrouter", "google/gemini-2.5-flash")."""
    vendor, sep, rest = spec.partition(":")
    if not sep:
        return vendor.strip().lower(), ""
    return vendor.strip().lower(), rest.strip()
