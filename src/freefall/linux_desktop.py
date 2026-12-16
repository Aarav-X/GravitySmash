from __future__ import annotations

import json
import os
import re
import shlex
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

APP_ID = "ai.freefall.Freefall"

PROVIDERS: tuple[dict[str, Any], ...] = (
    {
        "name": "OpenRouter",
        "vendor": "openrouter",
        "env": "OPENROUTER_API_KEY",
        "default_model": "google/gemini-3.1-flash-lite",
        "models": (
            "google/gemini-3.1-flash-lite",
            "google/gemini-3.1-flash",
            "google/gemini-3.1-pro",
            "openai/gpt-6-luna",
            "openai/gpt-5.2",
            "anthropic/claude-haiku-5-5",
            "anthropic/claude-sonnet-5",
            "deepseek/deepseek-v4-pro",
            "qwen/qwen2.5-vl-72b-instruct",
            "meta-llama/llama-4-maverick",
        ),
        "key_hint": "One key for many models: openrouter.ai/keys",
    },
    {
        "name": "OpenAI",
        "vendor": "openai",
        "env": "OPENAI_API_KEY",
        "default_model": "gpt-6-luna",
        "models": ("gpt-6-luna", "gpt-5.2", "gpt-5-mini", "o4-mini"),
        "key_hint": "platform.openai.com/api-keys",
    },
    {
        "name": "Anthropic",
        "vendor": "anthropic",
        "env": "ANTHROPIC_API_KEY",
        "default_model": "claude-haiku-5-5",
        "models": ("claude-haiku-5-5", "claude-sonnet-5", "claude-opus-5"),
        "key_hint": "console.anthropic.com/settings/keys",
    },
    {
        "name": "Gemini",
        "vendor": "gemini",
        "env": "GEMINI_API_KEY",
        "default_model": "gemini-3.1-flash-lite",
        "models": (
            "gemini-3.1-flash-lite",
            "gemini-3.1-flash",
            "gemini-3.1-pro",
            "gemini-2.5-flash",
            "gemini-2.5-pro",
        ),
        "key_hint": "aistudio.google.com/apikey",
    },
    {
        "name": "DeepSeek",
        "vendor": "deepseek",
        "env": "DEEPSEEK_API_KEY",
        "default_model": "deepseek-flash",
        "models": ("deepseek-flash", "deepseek-v4-pro", "deepseek-reasoner"),
        "key_hint": "platform.deepseek.com/api_keys",
    },
    {
        "name": "Local (Ollama)",
        "vendor": "ollama",
        "env": None,
        "default_model": "qwen2.5vl:7b",
        "models": (
            "qwen2.5vl:7b",
            "qwen2.5vl:32b",
            "llama3.2-vision:11b",
            "gemma3:4b",
            "gemma3:12b",
            "llama3.2:3b",
        ),
        "key_hint": "Runs on this computer with Ollama, no API key needed",
    },
    {
        "name": "ChatGPT plan (Codex CLI)",
        "vendor": "chatgpt",
        "env": None,
        "default_model": "default",
        "models": ("default",),
        "key_hint": "Uses your own codex login, no API key needed",
    },
    {
        "name": "Demo (no key, dry run)",
        "vendor": "fake",
        "env": None,
        "default_model": "demo",
        "models": ("demo",),
        "key_hint": "Scripted replies for a first look, no key and no network",
    },
)

NO_KEY_VENDORS = {
    "local",
    "heuristic",
    "none",
    "fake",
    "ollama",
    "lmstudio",
    "vllm",
    "openai-compatible",
    "whisper-local",
    "chatgpt",
    "codex",
    "parakeet",
    "canary",
    "whisper",
}

VENDOR_ALIASES = {
    "claude": "anthropic",
    "google": "gemini",
    "openai-responses": "openai",
    "openai-realtime": "openai",
    "realtime": "openai",
    "codex": "chatgpt",
}

VENDOR_ENVS: dict[str, tuple[str, ...]] = {
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
    "deepseek": ("DEEPSEEK_API_KEY",),
    "vercel": ("AI_GATEWAY_API_KEY",),
    "typesafe": ("TYPESAFE_API_KEY",),
    "dashscope": ("DASHSCOPE_API_KEY",),
    "deepgram": ("DEEPGRAM_API_KEY",),
}

STT_OPTIONS: tuple[tuple[str, str], ...] = (
    ("whisper:small", "Whisper Small (on-device, recommended)"),
    ("whisper:turbo", "Whisper Turbo (on-device, larger)"),
    ("parakeet:v3", "Parakeet v3 (on-device, English)"),
    ("canary:180m-flash", "Canary 180M (on-device, 4 languages)"),
    ("whisper-local", "Local Whisper server"),
    ("openai:gpt-4o-mini-transcribe", "OpenAI cloud transcription"),
)

DEFAULT_PREFS: dict[str, Any] = {"mode": "dry-run", "private": "", "seconds": 60, "drive_consent": False}
MODES = ("dry-run", "guide", "background", "drive")

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


class DesktopError(ValueError):
    pass


def config_dir() -> Path:
    return Path.home() / ".config" / "freefall"


def config_path() -> Path:
    return config_dir() / "config.toml"


def keys_path() -> Path:
    return config_dir() / "keys.toml"


def prefs_path() -> Path:
    return config_dir() / "gui.json"


def _atomic_write(path: Path, text: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _toml_key(key: str) -> str:
    return key if _BARE_KEY.match(key) else json.dumps(key, ensure_ascii=False)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    raise DesktopError(f"cannot save {type(value).__name__} to TOML")


def dump_toml(data: dict[str, Any]) -> str:
    lines: list[str] = []
    tables: list[tuple[str, dict[str, Any]]] = []
    for key, value in data.items():
        if isinstance(value, dict):
            tables.append((key, value))
        else:
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
    for name, table in tables:
        if lines:
            lines.append("")
        lines.append(f"[{_toml_key(name)}]")
        for key, value in table.items():
            if isinstance(value, dict):
                raise DesktopError(f"nested table {name}.{key} is not supported")
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
    return "\n".join(lines) + "\n" if lines else ""


def load_raw_config(path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else config_path()
    if not target.is_file():
        return {}
    try:
        data = tomllib.loads(target.read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError) as exc:
        detail = exc.strerror if isinstance(exc, OSError) else str(exc)
        raise DesktopError(f"cannot read config {target}: {detail}") from exc
    return data


def update_config(updates: dict[str, Any], path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else config_path()
    data = load_raw_config(target)
    for key, value in updates.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    _atomic_write(target, dump_toml(data), 0o644)
    return data


def load_keys(path: Path | str | None = None) -> dict[str, str]:
    target = Path(path) if path is not None else keys_path()
    if not target.is_file():
        return {}
    try:
        data = tomllib.loads(target.read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError) as exc:
        detail = exc.strerror if isinstance(exc, OSError) else str(exc)
        raise DesktopError(f"cannot read saved keys {target}: {detail}") from exc
    return {str(k): v.strip() for k, v in data.items() if isinstance(v, str) and v.strip()}


def save_key(env: str, value: str, path: Path | str | None = None) -> dict[str, str]:
    if not _ENV_NAME.match(env):
        raise DesktopError(f"invalid key name {env!r}")
    cleaned = value.strip()
    if not cleaned:
        raise DesktopError("the key is empty")
    target = Path(path) if path is not None else keys_path()
    keys = load_keys(target)
    keys[env] = cleaned
    _atomic_write(target, dump_toml(keys), 0o600)
    return keys


def remove_key(env: str, path: Path | str | None = None) -> dict[str, str]:
    target = Path(path) if path is not None else keys_path()
    keys = load_keys(target)
    keys.pop(env, None)
    _atomic_write(target, dump_toml(keys), 0o600)
    return keys


def opencode_openrouter_key(home: Path | str | None = None) -> str | None:
    root = Path(home) if home is not None else Path.home()
    auth = root / ".local" / "share" / "opencode" / "auth.json"
    try:
        data = json.loads(auth.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entry = data.get("openrouter") if isinstance(data, dict) else None
    key = entry.get("key") if isinstance(entry, dict) else None
    return key.strip() if isinstance(key, str) and key.strip() else None


def split_spec(spec: str) -> tuple[str, str]:
    vendor, _, model = spec.partition(":")
    return vendor.strip().lower(), model.strip()


def provider_for(vendor: str) -> dict[str, Any] | None:
    wanted = VENDOR_ALIASES.get(vendor.lower(), vendor.lower())
    for provider in PROVIDERS:
        if provider["vendor"] == wanted:
            return provider
    return None


def model_choices(vendor: str) -> list[str]:
    provider = provider_for(vendor)
    if not provider:
        return []
    out: list[str] = []
    for name in (provider["default_model"], *provider.get("models", ())):
        if name and name not in out:
            out.append(name)
    return out


def provider_spec(vendor: str, model: str) -> str:
    provider = provider_for(vendor)
    wanted = provider["vendor"] if provider else vendor.strip().lower()
    chosen = model.strip()
    if not chosen and provider:
        chosen = provider["default_model"]
    return f"{wanted}:{chosen}"


def key_vendor(vendor: str) -> str | None:
    name = vendor.strip().lower()
    if name in NO_KEY_VENDORS:
        return None
    return VENDOR_ALIASES.get(name, name)


def key_env_candidates(vendor: str) -> tuple[str, ...]:
    canonical = key_vendor(vendor)
    if canonical is None:
        return ()
    if canonical in VENDOR_ENVS:
        return VENDOR_ENVS[canonical]
    return (f"{canonical.upper().replace('-', '_')}_API_KEY",)


def key_info(
    vendor: str,
    *,
    home: Path | str | None = None,
    environ: dict[str, str] | None = None,
    stored: dict[str, str] | None = None,
) -> dict[str, Any]:
    candidates = key_env_candidates(vendor)
    if not candidates:
        return {"needed": False, "ready": True, "state": "none", "env": None, "source": None}
    keys = load_keys() if stored is None else stored
    env = os.environ if environ is None else environ
    for name in candidates:
        if keys.get(name):
            return {"needed": True, "ready": True, "state": "saved", "env": name, "source": "saved for Freefall"}
    for name in candidates:
        if env.get(name):
            return {"needed": True, "ready": True, "state": "env", "env": name, "source": f"${name}"}
    if "OPENROUTER_API_KEY" in candidates and opencode_openrouter_key(home):
        return {
            "needed": True,
            "ready": True,
            "state": "opencode",
            "env": "OPENROUTER_API_KEY",
            "source": "your opencode sign-in",
        }
    return {"needed": True, "ready": False, "state": "missing", "env": candidates[0], "source": None}


def known_secret_values(
    *,
    home: Path | str | None = None,
    environ: dict[str, str] | None = None,
) -> list[str]:
    values: set[str] = set()
    try:
        values.update(load_keys().values())
    except DesktopError:
        pass
    env = os.environ if environ is None else environ
    for names in VENDOR_ENVS.values():
        for name in names:
            value = env.get(name)
            if isinstance(value, str) and value.strip():
                values.add(value.strip())
    key = opencode_openrouter_key(home)
    if key:
        values.add(key)
    return sorted(values, key=len, reverse=True)


def redact(text: str, secrets: list[str] | None = None) -> str:
    out = text
    for secret in secrets or ():
        if len(secret) >= 6:
            out = out.replace(secret, "[redacted]")
    patterns = (
        (r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=\-]{6,}", r"\1 [redacted]"),
        (r"\bsk-[A-Za-z0-9_\-]{8,}", "[redacted]"),
        (r"\bAIza[0-9A-Za-z_\-]{30,}", "[redacted]"),
        (r"([?&](?:key|api[_-]?key|access[_-]?token|token)=)[^&\s\"']+", r"\1[redacted]"),
    )
    for pattern, replacement in patterns:
        out = re.sub(pattern, replacement, out, flags=re.IGNORECASE)
    return out


def sanitize_prefs(raw: Any) -> dict[str, Any]:
    prefs = dict(DEFAULT_PREFS)
    if not isinstance(raw, dict):
        return prefs
    consent = raw.get("drive_consent")
    if isinstance(consent, bool):
        prefs["drive_consent"] = consent
    mode = raw.get("mode")
    if isinstance(mode, str) and mode in MODES:
        if mode != "drive" or prefs["drive_consent"]:
            prefs["mode"] = mode
    private = raw.get("private")
    if isinstance(private, str):
        prefs["private"] = private.strip()
    seconds = raw.get("seconds")
    if isinstance(seconds, int) and not isinstance(seconds, bool):
        prefs["seconds"] = max(5, min(600, seconds))
    return prefs


def load_gui_prefs(path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else prefs_path()
    if not target.is_file():
        return dict(DEFAULT_PREFS)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(DEFAULT_PREFS)
    return sanitize_prefs(raw)


def save_gui_prefs(prefs: dict[str, Any], path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else prefs_path()
    cleaned = sanitize_prefs(prefs)
    _atomic_write(target, json.dumps(cleaned, indent=2) + "\n", 0o644)
    return cleaned


def shell_export(path: Path | str | None = None) -> str:
    lines = []
    for name, value in sorted(load_keys(path).items()):
        if _ENV_NAME.match(name):
            lines.append(f"export {name}={shlex.quote(value)}")
    return "\n".join(lines) + ("\n" if lines else "")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["export"]:
        sys.stdout.write(shell_export())
        return 0
    if args[:1] == ["opencode"]:
        key = opencode_openrouter_key()
        if key:
            print(key)
        return 0
    print("usage: python -m freefall.linux_desktop export | opencode", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
