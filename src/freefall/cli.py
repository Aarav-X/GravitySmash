"""freefall run | doctor | replay | bench | serve | mcp | update"""

from __future__ import annotations

import argparse
import asyncio
import errno
import json
import os
import sys
import time
from contextlib import aclosing
from pathlib import Path
from typing import TextIO

from . import __version__
from .config import Config, ConfigError, load_config, split_spec
from .i18n import set_locale, t

DEFAULT_PING_MODELS = {
    "openai": "openai:gpt-6-luna",
    "anthropic": "anthropic:claude-haiku-5-5",
    "gemini": "gemini:gemini-3.1-flash-lite",
    "openrouter": "openrouter:google/gemini-3.1-flash-lite",
    "deepseek": "deepseek:deepseek-flash",
}


# --------------------------------------------------------------------- helpers
def _apply_key_envs(cfg: Config, pairs: list[str] | None) -> None:
    for pair in pairs or []:
        vendor, sep, env = pair.partition("=")
        if not sep or not env:
            raise SystemExit(t("cli.error.key_env_format", pair=pair))
        cfg.set_key_env(vendor.strip().lower(), env.strip())


def _config_from_args(args) -> Config:
    overrides = {
        "provider": getattr(args, "provider", None),
        "decider": getattr(args, "decider", None),
        "max_turns": getattr(args, "max_turns", None),
        "fps": getattr(args, "fps", None),
        "display": getattr(args, "display", None),
        "stt": getattr(args, "stt", None),
        "stt_language": getattr(args, "stt_language", None),
        "ui_language": getattr(args, "lang", None),
        "runs_dir": getattr(args, "runs_dir", None),
        "pointer": getattr(args, "pointer", None),
    }
    cfg = load_config(getattr(args, "config", None), overrides)
    set_locale(getattr(args, "lang", None), config_lang=cfg.ui_language)
    from .audio.stt import normalize_language

    try:
        cfg.stt_language = normalize_language(cfg.stt_language)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if getattr(args, "exclude_app", None):
        cfg.exclude_bundle_ids = list(cfg.exclude_bundle_ids) + list(args.exclude_app)
    _apply_key_envs(cfg, getattr(args, "key_env", None))
    return cfg


def _key_vendor(spec: str) -> str | None:
    """The vendor whose key a spec needs (None = no key needed)."""
    vendor, rest = split_spec(spec)
    if vendor in {
        "local",
        "heuristic",
        "none",
        "fake",
        "nemotron",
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
    }:
        return None
    if vendor == "structured":
        return _key_vendor(rest)
    if vendor in {"jev", "typesafe"} and rest.startswith("openrouter:"):
        return "openrouter"
    return {
        "openai-decisions": "openai",
        "decisions": "openai",
        "jev": "typesafe",
        "claude": "anthropic",
        "google": "gemini",
        "gemini-live": "gemini",
        "gemini-computer-use": "gemini",
        "openai-responses": "openai",
        "openai-realtime": "openai",
        "realtime": "openai",
        "qwen": "dashscope",
        "qwen-omni": "dashscope",
    }.get(vendor, vendor)


def _vendor_has_key(cfg: Config, spec: str) -> bool:
    key_vendor = _key_vendor(spec)
    return key_vendor is None or cfg.api_key(key_vendor) is not None


# ---------------------------------------------------------------------- doctor
def _perm_checks_windows() -> list[tuple[str, str, str]]:
    """Windows has no TCC-style permission prompts; report what applies."""
    rows = []
    try:
        import ctypes

        elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        elevated = False
    rows.append(("Screen capture", "ok", "capture (no permission prompt on Windows)"))
    rows.append(
        (
            "Input injection",
            "ok" if elevated else "limited",
            "--live" + ("" if elevated else " (elevated targets need running as administrator)"),
        )
    )
    try:
        import sounddevice  # noqa: F401

        rows.append(("Microphone", "ok", "--voice (optional extra installed)"))
    except Exception:
        rows.append(("Microphone", "not checked", "--voice needs pip install 'freefall[voice]'"))
    return rows


def _perm_checks_macos() -> list[tuple[str, str, str]]:
    rows = []
    try:
        import Quartz as Q

        rows.append(("Screen Recording", "ok" if Q.CGPreflightScreenCaptureAccess() else "MISSING", "capture"))
        rows.append(
            (
                "Input Monitoring",
                "ok" if Q.CGPreflightListenEventAccess() else "MISSING",
                "user-input interrupt, Esc x2",
            )
        )
        rows.append(("Post events", "ok" if Q.CGPreflightPostEventAccess() else "MISSING", "--live injection"))
    except Exception as exc:
        rows.append(("Quartz", f"ERROR {exc}", ""))
    from .act.ax import is_trusted

    rows.append(("Accessibility", "ok" if is_trusted() else "MISSING", "AX inspect, --live injection"))
    try:
        import AVFoundation as AV

        status = AV.AVCaptureDevice.authorizationStatusForMediaType_(AV.AVMediaTypeAudio)
        names = {0: "not asked yet", 1: "restricted", 2: "DENIED", 3: "ok"}
        rows.append(("Microphone", names.get(int(status), str(status)), "--voice"))
    except Exception as exc:
        rows.append(("Microphone", f"unknown ({type(exc).__name__})", "--voice"))
    return rows


def _perm_checks() -> list[tuple[str, str, str]]:
    if sys.platform == "win32":
        return _perm_checks_windows()
    return _perm_checks_macos()


def _ping_specs(cfg: Config) -> list[str]:
    from .providers import VENDORS

    # Match adapters, not keys: Gemini Live shares a key with the text adapter.
    selected, _ = split_spec(cfg.provider)
    return [
        cfg.provider if VENDORS.get(selected) == VENDORS[vendor] else default
        for vendor, default in DEFAULT_PING_MODELS.items()
        if cfg.api_key(vendor)
    ]


async def _ping(spec: str, cfg: Config) -> tuple[bool, str]:
    from .providers import get_provider
    from .providers.base import Message

    try:
        p = get_provider(spec, cfg)
        t0 = time.perf_counter()
        first = None
        text = ""
        async for chunk in p.stream([Message("user", "Reply with the single word: ok")], max_tokens=20):
            if first is None:
                first = (time.perf_counter() - t0) * 1000
            text += chunk
        total = (time.perf_counter() - t0) * 1000
        if not text.strip():
            return False, t("doctor.ping_fail_empty")
        return True, t("doctor.ping_ok", first=first or 0, total=total, reply=text.strip()[:20])
    except Exception as exc:
        return False, t("doctor.ping_fail_exc", exc_type=type(exc).__name__, exc=str(exc)[:160])


def _is_loopback(url: str) -> bool:
    import ipaddress
    from urllib.parse import urlparse

    host = (urlparse(url).hostname or "").strip().lower()
    if host in {"localhost", "::1"} or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _local_server_status(r, url: str) -> str:
    if r.status_code != 200:
        return f"HTTP {r.status_code} ({url})"
    try:
        payload = r.json()
    except Exception:
        return t("doctor.local_unexpected", url=url)
    if not isinstance(payload, dict) or "data" not in payload:
        return t("doctor.local_unexpected", url=url)
    data = payload["data"]
    if data is None:
        return t("doctor.local_reachable", url=url, count=0)
    if not isinstance(data, list):
        return t("doctor.local_unexpected", url=url)
    return t("doctor.local_reachable", url=url, count=len(data))


async def _local_servers(cfg: Config, transport=None) -> list[tuple[str, str]]:
    import httpx

    out = []
    # Loopback servers skip HTTP(S)_PROXY: a proxy cannot reach this Mac's localhost.
    async with (
        httpx.AsyncClient(timeout=0.5, trust_env=False, transport=transport) as local_c,
        httpx.AsyncClient(timeout=0.5, transport=transport) as remote_c,
    ):
        for vendor in ("ollama", "lmstudio", "vllm"):
            try:
                url = cfg.base_url(vendor)
            except ValueError as exc:
                out.append((vendor, t("doctor.local_misconfigured", exc=exc)))
                continue
            c = local_c if _is_loopback(url) else remote_c
            try:
                r = await c.get(f"{url}/models")
                out.append((vendor, _local_server_status(r, url)))
            except Exception:
                out.append((vendor, t("doctor.local_not_running", url=url)))
    return out


LOCAL_SERVERS = {
    "ollama": ("Ollama", "ollama serve"),
    "lmstudio": ("LM Studio", "start the server in LM Studio"),
    "vllm": ("vLLM", "vllm serve <model>"),
}


def _is_reachable_with_models(status: str) -> bool:
    """True when a local server status line reports reachability with >= 1 model."""
    for loc in ("en", None):
        probe = t("doctor.local_reachable", locale=loc, url="__URL__", count=0)
        prefix, _, zero_suffix = probe.partition("__URL__")
        if prefix and status.startswith(prefix):
            return not (zero_suffix and status.endswith(zero_suffix))
    return False


def _local_up(local: list[tuple[str, str]]) -> set[str]:
    """Local servers that answered with at least one model: a server with none cannot run a turn."""
    return {v for v, s in local if _is_reachable_with_models(s)}


KEY_ENV_FOR = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "vercel": "AI_GATEWAY_API_KEY",
}

# Freefall.app: provider names in Settings -> brain vendor. Keys live in the
# login Keychain (service ai.freefall.app, account = env var name) and reach
# only the brain the app starts, as that process's environment.
APP_ID = "ai.freefall.app"
APP_PROVIDERS = {
    "openrouter": "openrouter",
    "openai": "openai",
    "anthropic": "anthropic",
    "gemini": "gemini",
    "deepseek": "deepseek",
    "vercel": "vercel",
    "vercel ai gateway": "vercel",
    "local": "ollama",
    "demo": "fake",
}
# Set by Freefall.app on the brain it starts: the key env var names it supplied
# from the Keychain (names only, never values). Present = the app started us.
APP_KEYS_ENV = "FREEFALL_APP_KEYS"


def app_keychain_service() -> str:
    return os.environ.get("FREEFALL_KEYCHAIN_SERVICE") or APP_ID


def _run_quiet(argv: list[str]):
    import subprocess

    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None


def app_selection(run=_run_quiet) -> tuple[str | None, bool | None]:
    """(provider picked in Freefall.app, is its key saved in the Keychain).

    Reads the app's settings and asks the Keychain whether an item exists
    (`security find-generic-password` without -g/-w: attributes only, the key
    is never read or printed, and there is no prompt)."""
    r = run(["/usr/bin/defaults", "read", APP_ID, "provider"])
    if r is None or r.returncode != 0 or not r.stdout.strip():
        return None, None
    name = r.stdout.strip()
    account = KEY_ENV_FOR.get(APP_PROVIDERS.get(name.lower(), ""))
    if account is None:
        return name, None
    k = run(["/usr/bin/security", "find-generic-password", "-s", app_keychain_service(), "-a", account])
    return name, (None if k is None else k.returncode == 0)


def selected_key_report(cfg: Config, app_provider: str | None, app_key_saved: bool | None) -> list[str]:
    """Plain words: the selected model, and whether its key is available. Never a key value."""
    lines = []
    key_vendor = _key_vendor(cfg.provider)
    if key_vendor is None:
        lines.append(t("doctor.selected_no_key", provider=cfg.provider))
    else:
        env = " or ".join(cfg.key_envs.get(key_vendor, [])) or f"a {key_vendor} key"
        src = cfg.api_key_source(key_vendor)
        lines.append(
            t("doctor.selected_key_ok", provider=cfg.provider, env=env, src=src)
            if src
            else t("doctor.selected_key_missing", provider=cfg.provider, env=env)
        )
    if app_provider:
        account = KEY_ENV_FOR.get(APP_PROVIDERS.get(app_provider.lower(), ""))
        if account is None:
            lines.append(t("doctor.app_key_no_need", app_provider=app_provider))
        elif app_key_saved:
            lines.append(t("doctor.app_key_saved", app_provider=app_provider, account=account))
        elif app_key_saved is False:
            lines.append(t("doctor.app_key_missing", app_provider=app_provider, account=account))
        else:
            lines.append(t("doctor.app_key_unchecked", app_provider=app_provider, account=account))
    return lines


PERM_PANES = {
    "Screen Recording": (
        "Privacy_ScreenCapture",
        "Screen & System Audio Recording",
        "doctor.perm_screen_recording_effect",
    ),
    "Accessibility": ("Privacy_Accessibility", "Accessibility", "doctor.perm_accessibility_effect"),
    "Input Monitoring": (
        "Privacy_ListenEvent",
        "Input Monitoring",
        "doctor.perm_input_monitoring_effect",
    ),
    "Post events": ("Privacy_Accessibility", "Accessibility", "doctor.perm_post_events_effect"),
}


def _host_app() -> str:
    """Plain name of the app that owns this terminal's permissions."""
    term = os.environ.get("TERM_PROGRAM", "")
    return {
        "Apple_Terminal": "Terminal",
        "iTerm.app": "iTerm",
        "vscode": "Visual Studio Code (or Cursor)",
        "WezTerm": "WezTerm",
        "ghostty": "Ghostty",
        "WarpTerminal": "Warp",
    }.get(term, term or t("doctor.host_app_fallback"))


def doctor_fixes(
    perms: list[tuple[str, str, str]],
    key_vendors: set[str],
    local_up: set[str],
    cfg: Config,
    host_app: str | None = None,
    app: tuple[str | None, bool | None] = (None, None),
) -> list[str]:
    """Plain-word fixes for what `doctor` found. Empty list = nothing to fix.

    `app` is app_selection(): the provider picked in Freefall.app and whether
    its key is saved. A keyed provider with no key fails every request, so it
    is always a fix, never "All good"."""
    host = host_app if host_app is not None else t("doctor.host_app_fallback")
    fixes: list[str] = []
    for name, status, _why in perms:
        if name == "Microphone":
            if status == "DENIED":
                fixes.append(t("doctor.fix.mic_denied", host_app=host))
            continue
        if status == "ok" or name not in PERM_PANES:
            continue
        pane, label, effect_key = PERM_PANES[name]
        fixes.append(t("doctor.fix.perm_off", name=name, effect=t(effect_key), label=label, host_app=host, pane=pane))
    vendor, _ = split_spec(cfg.provider)
    usable = bool(key_vendors) or bool(local_up)
    if not usable and sys.platform == "win32":
        fixes.append(t("doctor.fix.no_model_windows"))
    elif not usable:
        fixes.append(t("doctor.fix.no_model_unix"))
    elif not _vendor_has_key(cfg, cfg.provider):
        # The key's vendor, not the spec's: claude:... and openai-responses:...
        # need the Anthropic and OpenAI keys the app's providers use.
        key_vendor = _key_vendor(cfg.provider) or vendor
        env = KEY_ENV_FOR.get(key_vendor, f"the {key_vendor} key")
        alt = next((DEFAULT_PING_MODELS[v] for v in DEFAULT_PING_MODELS if v in key_vendors), None)
        hint = t("doctor.fix.missing_key_hint", alt=alt) if alt else ""
        fix = t("doctor.fix.missing_key", provider=cfg.provider, env=env, hint=hint)
        app_name = app[0]
        if app_name and APP_PROVIDERS.get(app_name.lower()) != key_vendor:
            fix += t("doctor.fix.missing_key_app_suffix", app_name=app_name)
        fixes.append(fix)
    elif vendor in LOCAL_SERVERS and vendor not in local_up:
        name, start = LOCAL_SERVERS[vendor]
        try:
            where = t("doctor.fix.local_not_serving_where", url=cfg.base_url(vendor))
        except ValueError:
            where = ""
        alt = next((f"--provider {v}:<model>" for v in LOCAL_SERVERS if v in local_up), None)
        alt = alt or next(
            (f"--provider {DEFAULT_PING_MODELS[v]}" for v in DEFAULT_PING_MODELS if v in key_vendors), None
        )
        hint = t("doctor.fix.local_not_serving_hint", alt=alt) if alt else ""
        fixes.append(
            t(
                "doctor.fix.local_not_serving",
                provider=cfg.provider,
                name=name,
                where=where,
                start=start,
                hint=hint,
            )
        )
    app_name, app_key_saved = app
    app_account = KEY_ENV_FOR.get(APP_PROVIDERS.get((app_name or "").lower(), ""))
    if app_name and app_account and app_key_saved is False:
        fixes.append(t("doctor.fix.app_missing_key", app_name=app_name, app_account=app_account))
    return fixes


def doctor_notes(cfg: Config) -> list[str]:
    """Things that work but could be better. Not problems."""
    notes = []
    if not _vendor_has_key(cfg, cfg.decider):
        notes.append(t("doctor.note.decider_fallback", decider=cfg.decider))
    return notes


def pointer_check(cfg: Config, probe=None) -> tuple[str, str | None]:
    """(status line, fix or None) for the pointer lane. Sends no frames."""
    if not cfg.pointer or cfg.pointer.strip().lower() in ("off", "none"):
        return t("doctor.pointer_off"), None
    from .point import PointerError, pointer_url
    from .point.dexter import cleartext_remote
    from .point.dexter import probe as dexter_probe

    try:
        url = pointer_url(cfg.pointer, cfg)
    except PointerError as exc:
        return t("doctor.pointer_misconfigured", exc=exc), t("doctor.pointer_misconfigured_fix", exc=exc)
    try:
        status = asyncio.run((probe or dexter_probe)(url, cfg.api_key("dexter")))
    except PointerError as exc:
        return t("doctor.pointer_not_reachable", exc=exc), t("doctor.pointer_not_reachable_fix", url=url)
    warn = t("doctor.pointer_cleartext_warning") if cleartext_remote(url) else ""
    return t("doctor.pointer_ok", url=url, status=status, warn=warn), None


LOCAL_STT_START = (
    "whisper-server --host 127.0.0.1 --port 8178 --inference-path /v1/audio/transcriptions -l auto -m <model.bin>"
)


def voice_check(cfg: Config, probe=None) -> tuple[str, str | None]:
    """(status line, fix or None) for speech-to-text. Sends no audio."""
    from .audio import local_speech
    from .audio.stt import LOCAL_VENDOR, language_name, probe_local

    vendor, _ = split_spec(cfg.stt)
    lang = (
        t("doctor.voice_lang", name=language_name(cfg.stt_language))
        if cfg.stt_language
        else t("doctor.voice_lang_auto")
    )
    if vendor == "fake":
        return t("doctor.voice_fake", stt=cfg.stt, lang=lang), None
    if local_speech.is_local(cfg.stt):
        # Built-in on-device model: check the runtime and the weights, nothing is sent.
        issue = local_speech.problem(cfg.stt)
        status = t("doctor.voice_local_ready") if issue is None else t("doctor.voice_local_not_ready")
        return t("doctor.voice_local_model", stt=cfg.stt, status=status, lang=lang), issue
    if vendor != LOCAL_VENDOR:
        where = cfg.base_url(vendor) or vendor
        key = _key_vendor(cfg.stt)
        missing = key is not None and cfg.api_key(key) is None
        missing_tag = t("doctor.voice_cloud_missing_tag") if missing else ""
        line = t("doctor.voice_cloud", stt=cfg.stt, where=where, lang=lang, missing=missing_tag)
        fix = None
        if missing:
            env = KEY_ENV_FOR.get(key, f"a {key} key")
            fix = t("doctor.voice_cloud_missing_fix", stt=cfg.stt, env=env)
        return line, fix
    base = cfg.base_url_unchecked(LOCAL_VENDOR)
    status = asyncio.run((probe or probe_local)(base))
    line = t("doctor.voice_whisper", stt=cfg.stt, status=status, lang=lang)
    if status.startswith("answers"):
        return line, None
    if status.startswith("REFUSED"):
        return line, t("doctor.voice_whisper_refused_fix", base=base)
    return line, t("doctor.voice_whisper_no_server_fix", base=base, cmd=LOCAL_STT_START)


def chatgpt_plan_check(cfg: Config, find=None, status=None) -> tuple[str, str | None]:
    """(status line, fix or None) for "Use my ChatGPT plan". Runs only
    `codex login status` and reports its category: never a token, never the
    CLI's own output, and Codex's credential files are never opened."""
    from .providers import chatgpt

    codex = (find or chatgpt.find_codex)(cfg)
    selected = split_spec(cfg.provider)[0] in ("chatgpt", "codex")
    if not codex:
        if chatgpt.ownership_issue():
            return (
                t("doctor.chatgpt_ownership_skipped"),
                t("doctor.chatgpt_ownership_fix") if selected else None,
            )
        return (
            t("doctor.chatgpt_not_found"),
            chatgpt.INSTALL_HINT if selected else None,
        )
    state = (status or chatgpt.login_status)(codex)
    words = {
        "chatgpt": t("doctor.chatgpt_state_chatgpt"),
        "api-key": t("doctor.chatgpt_state_api_key"),
        "signed-out": t("doctor.chatgpt_state_signed_out"),
        "unknown": t("doctor.chatgpt_state_unknown"),
    }[state]
    suffix = t("doctor.chatgpt_selected_suffix") if selected else t("doctor.chatgpt_use_suffix")
    line = t("doctor.chatgpt_status_line", codex=codex, words=words, suffix=suffix)
    fix = None
    if selected and state in ("signed-out", "unknown"):
        fix = t("doctor.chatgpt_signed_out_fix", words=words, hint=chatgpt.SIGN_IN_HINT)
    return line, fix


def agent_accounts_check(detect=None) -> list[str]:
    """`codex login status`, `claude auth status` and `agy login --status`, at
    once, each with a deadline; categories only, no credential file opened."""
    from . import accounts

    return accounts.summary((detect or accounts.detect)())


def _port_open(host: str, port: int) -> bool:
    import socket

    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


def cmd_doctor(args) -> int:
    cfg = _config_from_args(args)
    print(t("doctor.header", version=__version__))
    print(t("doctor.permissions_header"))
    perms = _perm_checks()
    for name, status, why in perms:
        print(f"  {name:<17} {status:<14} {why}")
    try:
        from .capture.displays import cursor_position, list_displays

        print(t("doctor.displays_header"))
        unit = "px" if sys.platform == "win32" else "pt"
        for d in list_displays():
            main = " main" if d.is_main else ""
            print(
                f"  id {d.display_id}{main}: origin ({d.x:.0f},{d.y:.0f}) {d.width_pt:.0f}x{d.height_pt:.0f} {unit} @{d.scale:g}x"
            )
        cx, cy = cursor_position()
        print(t("doctor.cursor_at", x=cx, y=cy))
    except Exception as exc:
        print(t("doctor.displays_error", exc=exc))
    print(t("doctor.keys_header"))
    for vendor in (
        "openai",
        "anthropic",
        "gemini",
        "openrouter",
        "deepseek",
        "vercel",
        "openai-compatible",
        "typesafe",
        "deepgram",
    ):
        src = cfg.api_key_source(vendor)
        status = (
            t("doctor.key_found", src=src)
            if src
            else t("doctor.key_missing", envs=" | ".join(cfg.key_envs.get(vendor, [])))
        )
        print(f"  {vendor:<18} {status}")
    print(t("doctor.local_header"))
    local = asyncio.run(_local_servers(cfg))
    for vendor, status in local:
        print(f"  {vendor:<18} {status}")
    print(t("doctor.configured", provider=cfg.provider, decider=cfg.decider, stt=cfg.stt))
    selection = (None, None) if sys.platform == "win32" else app_selection()
    for line in selected_key_report(cfg, *selection):
        print(line)
    brain_up = _port_open("127.0.0.1", 8765)
    how = t("doctor.brain_how_windows") if sys.platform == "win32" else t("doctor.brain_how_macos")
    print(t("doctor.brain_running") if brain_up else t("doctor.brain_not_running", how=how))
    failed_pings = []
    if args.ping:
        print(t("doctor.ping_header"))
        specs = args.ping_spec or _ping_specs(cfg)
        for spec in specs:
            ok, message = asyncio.run(_ping(spec, cfg))
            print(f"  {spec:<40} {message}")
            if not ok:
                failed_pings.append(spec)
    point_line, point_fix = pointer_check(cfg)
    print(t("doctor.pointer_line_prefix", line=point_line))
    voice_line, voice_fix = voice_check(cfg)
    print(t("doctor.voice_line_prefix", line=voice_line))
    plan_line, plan_fix = chatgpt_plan_check(cfg)
    print(t("doctor.chatgpt_line_prefix", line=plan_line))
    print(t("doctor.agent_clis_header"))
    for line in agent_accounts_check():
        print(f"  {line}")
    keys = {v for v in KEY_ENV_FOR if cfg.api_key(v)}
    up = _local_up(local)
    if t("doctor.chatgpt_state_chatgpt") in plan_line or "signed in with ChatGPT" in plan_line:
        up.add("chatgpt")  # the user's ChatGPT plan is a usable model with no key
    fixes = doctor_fixes(perms, keys, up, cfg, _host_app(), selection)
    if failed_pings:
        fixes.append(t("doctor.fix.ping_failed", specs=", ".join(failed_pings)))
    if point_fix:
        fixes.append(point_fix)
    if voice_fix:
        fixes.append(voice_fix)
    if plan_fix:
        fixes.append(plan_fix)
    for note in doctor_notes(cfg):
        print(t("doctor.note_line", note=note))
    if not fixes:
        print(t("doctor.all_good"))
    else:
        print(t("doctor.to_fix_header", count=len(fixes)))
        for i, fix in enumerate(fixes, 1):
            print(f"  {i}. {fix}")
    return 0


# ------------------------------------------------------------------------- run
def watch_user_input(brain, executor, loop):
    """Connect the CLI input monitor to the brain. Returns the monitor's
    on_user_input hook: each event goes to brain.interrupt on the loop. A
    type line stops only on a takeover the brain did not ignore (not on the
    keys that answer a terminal confirmation, which the raw monitor count
    would include)."""
    executor.user_event_count = lambda: brain.takeovers

    def on_user_input(kind, keycode=None, at=None):
        # `at`: when the monitor saw the key (UserInputMonitor.handle), else
        # now, on the monitor's thread. The loop may be busy and handle it
        # much later (Brain._answers_prompt).
        loop.call_soon_threadsafe(brain.interrupt, f"user {kind}", keycode, time.monotonic() if at is None else at)

    return on_user_input


async def _run_async(args, cfg: Config) -> int:
    from .act.backend import make_input_backend
    from .act.executor import Executor
    from .brain import Brain, BrainConfig, Printer, timing_table
    from .capture.backends import make_backend
    from .capture.capturer import Capturer
    from .capture.displays import cursor_position, pick_display
    from .capture.gate import ChangeGate
    from .capture.ring import FrameRing
    from .clock import SessionClock
    from .decide import get_decider
    from .providers import get_provider
    from .providers._http import aclose_all
    from .safety import KillSwitch, SafetyGate, terminal_confirm
    from .tasks import TaskStore
    from .telemetry import Telemetry

    live = bool(args.live)
    clock = SessionClock()
    out = Printer(clock)
    tele = Telemetry(cfg.runs_dir, clock)
    mode = t("run.mode_live") if live else t("run.mode_dry_run")
    out(t("run.banner", version=__version__, mode=mode, session_id=tele.session_id))

    provider = get_provider(cfg.provider, cfg)
    decider_spec = cfg.decider
    if not _vendor_has_key(cfg, decider_spec):
        out(t("run.decider_fallback", spec=decider_spec))
        decider_spec = "local"
    decider = get_decider(decider_spec, cfg)
    out(t("run.provider_info", provider=provider.name, decider=getattr(decider, "name", decider_spec)))
    tele.event(
        "session",
        version=__version__,
        live=live,
        provider=provider.name,
        decider=decider_spec,
        config={k: v for k, v in cfg.public_dict().items() if k not in {"key_envs", "base_urls"}},
    )

    try:
        display = pick_display(cfg.display)
        backend = make_backend(args.capture_backend, cfg.exclude_bundle_ids)
    except Exception as exc:
        out(t("run.capture_unavailable", exc=exc))
        tele.close()
        return 2
    killswitch = KillSwitch()
    exec_backend = make_input_backend(live)
    executor = Executor(exec_backend, clock, killswitch, live=live)
    call_soon = asyncio.get_running_loop().call_soon_threadsafe

    def capture_lost() -> None:
        # Block new input immediately. Release held input on the planner
        # thread even if the model never sends another token.
        killswitch.trigger("screen capture failed")
        call_soon(executor.release_all)

    ring = FrameRing(cfg.ring_size)
    capturer = Capturer(
        backend,
        display,
        clock,
        ring,
        fps=cfg.fps,
        max_edge=cfg.max_edge,
        jpeg_quality=cfg.jpeg_quality,
        gate=ChangeGate(cfg.change_threshold, cfg.heartbeat_s),
        on_capture_lost=capture_lost,
    )
    unit = "px" if sys.platform == "win32" else "pt"
    out(
        t(
            "run.capture_info",
            backend=backend.name,
            display_id=display.display_id,
            width=display.width_pt,
            height=display.height_pt,
            unit=unit,
            scale=display.scale,
            max_edge=cfg.max_edge,
            fps=cfg.fps,
        )
    )
    capturer.start()

    gate = SafetyGate(
        decider,
        threshold=cfg.risk_threshold,
        timeout_s=cfg.risk_timeout_s,
        mode=cfg.risk_check,
        confirm=terminal_confirm,
        live=live,
        confirmations=cfg.confirmations and not getattr(args, "no_confirm", False),
        fast_path=cfg.risk_fast_path,
    )
    tasks = TaskStore(Path(cfg.data_dir) / "tasks.sqlite", session=tele.session_id)
    from .act.ax import element_chain

    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=executor,
        gate=gate,
        clock=clock,
        telemetry=tele,
        tasks=tasks,
        killswitch=killswitch,
        printer=out,
        cursor=cursor_position,
        ax_chain=None if sys.platform == "win32" else element_chain,
        config=BrainConfig(
            max_turns=cfg.turns_for("drive" if live else "dry-run"),
            max_seconds=cfg.max_seconds,
            max_tokens=cfg.max_tokens,
            frames_per_turn=cfg.frames_per_turn,
            app_response_timeout_s=cfg.app_response_timeout_s,
            coordinate_space=cfg.coordinate_space,
            language=cfg.stt_language,
            dry_run=not live,
            show_events=not args.quiet,
        ),
    )

    monitor = None
    if not args.no_tap:
        from .act.interrupt import UserInputMonitor

        loop = asyncio.get_running_loop()
        on_user_input = watch_user_input(brain, executor, loop)
        monitor = UserInputMonitor(
            killswitch,
            on_user_input=on_user_input if live else None,
            on_kill=lambda: loop.call_soon_threadsafe(out, t("run.kill_switch")),
        ).start()
        brain.user_idle = monitor.idle_for
        if monitor.error:
            out(t("run.input_tap_warning", error=monitor.error))
            if live:
                out(t("run.refusing_live_no_monitor"))
                monitor.stop()
                tasks.close()
                tele.close()
                await aclose_all()
                capturer.stop()
                return 2
        else:
            live_suffix = t("run.input_tap_on_live_suffix") if live else ""
            out(t("run.input_tap_on", live_suffix=live_suffix))

    task_text = args.text
    voice_task = None
    try:
        if args.voice or args.voice_file:
            from .audio.voice import TranscriptionFailed, VoiceDecisionFailed

            try:
                task_text = await _voice_start(args, cfg, decider, brain, out)
            except TranscriptionFailed as exc:
                out(t("run.voice_stt_failed", exc=exc))
                return 3
            except VoiceDecisionFailed:
                out(t("run.voice_decision_failed"))
                return 3
            except Exception as exc:
                out(t("run.voice_unavailable", exc=exc))
                return 2
            if task_text is None:
                out(t("run.no_utterance"))
                return 1
            voice_task = brain._voice_task  # type: ignore[attr-defined]
        if not task_text:
            out(t("run.nothing_to_do"))
            return 2
        # The database outlives this process. A new request owns its notes,
        # even if a previous command left an unfinished task active.
        request = tasks.add(task_text, activate=True)
        brain.note_task_id = request.id
        out(t("run.task", task=task_text))
        result = await brain.run(task_text)
    except KeyboardInterrupt:
        killswitch.trigger("Ctrl+C")
        raise
    else:
        # The planner can activate another task or finish this one explicitly.
        if result.status == "done" and (record := tasks.get(request.id)) and record.status != "done":
            tasks.done(request.id)
    finally:
        executor.release_all()
        capturer.stop()
        if monitor:
            monitor.stop()
        if voice_task:
            voice_task.cancel()
        await aclose_all()

    if result.status == "unverified":
        out(
            t(
                "run.result_unverified",
                turns=result.turns,
                commands=result.commands,
                summary=result.summary,
            )
        )
        out(t("run.result_why", error=result.error))
    else:
        out(
            t(
                "run.result",
                status=result.status,
                turns=result.turns,
                commands=result.commands,
                summary=f": {result.summary}" if result.summary else "",
                error=f" [{result.error}]" if result.error else "",
            )
        )
    print(t("run.timing_legend"))
    print(timing_table(result.timings))
    cs = capturer.stats
    errors_part = (
        t("run.capture_stats_errors", errors=cs["errors"], last_error=capturer.last_error) if cs["errors"] else ""
    )
    print(
        t(
            "run.capture_stats",
            grabs=cs["grabs"],
            kept=cs["kept"],
            grab_ms=cs["grab_ms"],
            encode_ms=cs["encode_ms"],
            errors=errors_part,
        )
    )
    print(t("run.log_path", path=tele.path))
    tele.close()
    tasks.close()
    ok = {"done", "asked", "max_turns"} | ({"unverified"} if not live else set())  # dry-run cannot verify
    return 0 if result.status in ok else 1


async def _voice_start(args, cfg: Config, decider, brain, out):
    """Start the voice pipeline; return the first utterance addressed to us
    (possibly a partial, before the user finished speaking)."""
    from .audio import VoicePipeline, make_stt, mic_chunks, wav_chunks
    from .audio.stt import missing_key
    from .audio.voice import TranscriptionFailed, VoiceDecisionFailed
    from .audio.early import early_enabled

    try:
        stt = make_stt(cfg.stt, cfg)
    except ValueError as exc:  # unknown spec, or a local STT URL that is not loopback
        raise SystemExit(t("run.voice_stt_error", exc=exc)) from None
    if missing_key(stt):
        # Listening without a key turns every utterance into a failure that a
        # live microphone never reports: refuse before recording anything.
        vendor = split_spec(stt.name)[0]
        env = KEY_ENV_FOR.get(vendor, f"an API key for {vendor}")
        raise SystemExit(t("run.voice_missing_key", stt=stt.name, env=env))
    first: asyncio.Future = asyncio.get_running_loop().create_future()

    def on_intent(text: str) -> None:
        out(t("run.voice_intent", text=text))
        brain.task_from_partial = True
        if not first.done():
            first.set_result(text)

    def on_final(text: str) -> None:
        out(t("run.voice_final", text=text))
        brain.add_utterance(text)

    pipe = VoicePipeline(
        stt,
        decider,
        partial_every_s=cfg.partial_every_s,
        on_intent=on_intent,
        on_final=on_final,
        early=early_enabled(cfg),
    )
    source = wav_chunks(args.voice_file, realtime=True) if args.voice_file else mic_chunks()
    source_label = t("run.voice_source_file", path=args.voice_file) if args.voice_file else t("run.voice_source_mic")
    out(t("run.voice_started", source=source_label, stt=stt.name))

    async def mic_with_feedback():
        # A microphone has no end of file. Report each kind of final failure
        # once while waiting for the first request, then let the user retry.
        warned_stt = warned_decision = False
        async for chunk in source:
            yield chunk
            if first.done():
                continue
            if not warned_stt and pipe.stt_failures:
                out(t("run.voice_stt_listening", reason=pipe.stt_failures[-1]))
                warned_stt = True
            if not warned_decision and pipe.had_final_decision_failure:
                out(t("run.voice_decision_listening"))
                warned_decision = True

    async def run_pipe() -> None:
        try:
            async with aclosing(source):
                await pipe.run(source if args.voice_file else mic_with_feedback())
        except asyncio.CancelledError:
            first.cancel()
            raise
        except Exception as exc:
            if not first.done():
                first.set_exception(exc)
            elif not first.cancelled():
                out(t("run.voice_stopped", exc=exc))
        else:
            if not first.done():
                if pipe.stt_failures:
                    # Speech was heard and could not be transcribed: not the
                    # same as silence (public issue #166).
                    n, reasons = len(pipe.stt_failures), ", ".join(dict.fromkeys(pipe.stt_failures))
                    first.set_exception(
                        TranscriptionFailed(
                            f"{stt.name} could not transcribe {n} utterance{'s' if n > 1 else ''} ({reasons})"
                        )
                    )
                elif pipe.had_final_decision_failure:
                    first.set_exception(VoiceDecisionFailed())
                else:
                    first.set_result(None)

    worker = asyncio.create_task(run_pipe())
    brain._voice_task = worker  # type: ignore[attr-defined]
    try:
        return await first
    except asyncio.CancelledError:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        raise


def cmd_run(args) -> int:
    cfg = _config_from_args(args)
    if args.voice or args.voice_file:
        from .audio import local_speech

        if local_speech.is_local(cfg.stt) and (why := local_speech.problem(cfg.stt)):
            print(t("cli.error.prefix", exc=why), file=sys.stderr)
            return 2
    if args.live:
        if split_spec(cfg.provider)[0] == "fake":
            print(t("run.refusing_live_fake", provider=cfg.provider))
            return 2
        if sys.platform == "win32" and args.no_tap:
            print(t("run.refusing_live_windows_no_tap"))
            return 2
    # Before the live confirmation and before capture starts.
    if not (args.voice or args.voice_file or (args.text or "").strip()):
        print(t("run.nothing_to_do"))
        return 2
    if args.live:
        cfg.dry_run = False
        if not args.yes_live:
            print(t("run.live_warning"))
            try:
                answer = input(t("run.live_confirm_prompt"))
            except EOFError:
                print(t("run.aborted_no_tty"))
                return 2
            if answer.strip() != "live":
                print(t("run.aborted"))
                return 2
    try:
        return asyncio.run(_run_async(args, cfg))
    except KeyboardInterrupt:
        print(t("run.ctrl_c_stopped"))
        return 130


# ---------------------------------------------------------------------- replay
def cmd_replay(args) -> int:
    from .brain import timing_table
    from .clock import ActionTiming
    from .telemetry import RunRecordError, iter_run

    def emit(text: str, *, file: TextIO = sys.stdout) -> None:
        # Redirected Windows streams may use a code page that can't represent the log.
        try:
            print(text, file=file)
        except UnicodeEncodeError:
            safe = text.encode(file.encoding, errors="backslashreplace").decode(file.encoding)
            print(safe, file=file)

    path = Path(args.run)
    if path.is_dir():
        latest = max(
            (entry for entry in path.glob("*.jsonl") if entry.is_file()),
            key=lambda entry: (entry.stat().st_mtime_ns, entry.name),
            default=None,
        )
        if latest is None:
            emit(t("replay.no_runs", path=path))
            return 1
        path = latest
    events = []
    incomplete = False
    try:
        for event in iter_run(path):
            events.append(event)
    except RunRecordError as exc:
        if not exc.unterminated or not events:
            emit(t("replay.cannot_replay", path=path, detail=exc), file=sys.stderr)
            return 1
        incomplete = True
        emit(t("replay.truncated_warning", path=path, exc=exc), file=sys.stderr)
    except OSError as exc:
        emit(t("replay.cannot_replay", path=path, detail=exc.strerror), file=sys.stderr)
        return 1
    timings = []
    emit(t("replay.header", path=path))
    for ev in events:
        kind = ev["type"]
        if kind == "session":
            emit(f"session: provider={ev.get('provider')} decider={ev.get('decider')} live={ev.get('live')}")
        elif kind == "turn":
            emit(f"[{ev['t']:7.3f}] turn {ev['turn']} frame #{ev['frame_seq']}")
        elif kind == "turn_done":
            for line in (ev.get("text") or "").splitlines():
                if line.strip():
                    emit(f"           | {line}")
        elif kind == "timing":
            fields = {k: ev.get(k) for k in ActionTiming.__dataclass_fields__}
            timings.append(ActionTiming(**fields))
        elif kind == "run_done":
            emit(f"[{ev['t']:7.3f}] {ev['status']}: {ev.get('summary', '')}")
    if timings:
        emit("\n" + timing_table(timings))
    return 1 if incomplete else 0


# ----------------------------------------------------------------------- bench
def cmd_bench(args) -> int:
    if args.target == "live" and sys.platform == "win32":
        print(t("bench.live_requires_macos"), file=sys.stderr)
        return 2
    if args.target == "live":
        from .bench_live import bench_live

        cfg = _config_from_args(args)
        try:
            return asyncio.run(bench_live(args, cfg))
        except KeyboardInterrupt:
            return 130
    from .capture.backends import make_backend
    from .capture.displays import pick_display
    from .capture.gate import encode_jpeg

    cfg = _config_from_args(args)
    try:
        display = pick_display(cfg.display)
        backend = make_backend(args.capture_backend, cfg.exclude_bundle_ids)
    except Exception as exc:
        print(t("bench.capture_unavailable", exc=exc), file=sys.stderr)
        return 2
    grabs, encs, sizes = [], [], []
    for _ in range(args.n):
        t0 = time.perf_counter()
        img = backend.grab(display, cfg.max_edge)
        t1 = time.perf_counter()
        jpeg = encode_jpeg(img, cfg.jpeg_quality)
        t2 = time.perf_counter()
        grabs.append((t1 - t0) * 1000)
        encs.append((t2 - t1) * 1000)
        sizes.append(len(jpeg))
    med = lambda xs: sorted(xs)[len(xs) // 2]  # noqa: E731
    print(
        t(
            "bench.capture_summary",
            backend=backend.name,
            width=img.width,
            height=img.height,
            grab_ms=med(grabs),
            quality=cfg.jpeg_quality,
            enc_ms=med(encs),
            kb=med(sizes) // 1024,
        )
    )
    if args.provider:
        for _ in range(args.provider_n):
            _, message = asyncio.run(_ping(args.provider, cfg))
            print(f"{args.provider}: {message}")
    return 0


# ---------------------------------------------------------------------- models
def cmd_models(args) -> int:
    """Public model list of OpenRouter or Vercel AI Gateway, no key sent."""
    from . import catalog

    cfg = _config_from_args(args)
    try:
        cat = catalog.load(args.catalog_vendor, cfg, refresh=args.refresh)
    except (catalog.CatalogError, ValueError) as exc:
        print(t("cli.error.prefix", exc=exc), file=sys.stderr)
        return 1
    models = cat.filtered(vision=args.vision, tools=args.tools)
    if args.json:
        print(json.dumps(catalog.to_json(cat, models), indent=1))
        return 0
    wants_parts = [
        w for w, on in ((t("models.wants_images"), args.vision), (t("models.wants_tools"), args.tools)) if on
    ]
    wants = t("models.wants_prefix", wants=t("models.wants_and").join(wants_parts)) if wants_parts else ""
    print(
        t(
            "models.header",
            vendor=cat.vendor,
            wants=wants,
            shown=len(models),
            total=len(cat.models),
            date=cat.date,
            source=cat.source,
        )
    )
    for m in models:
        mark = t("models.tested_mark") if m.tested else ""
        caps = ",".join(c for c, on in (("images", m.vision), ("tools", m.tools)) if on) or "-"
        print(f"  {cat.vendor}:{m.id:<48} {caps:<13}{mark}")
    if not args.vision or not args.tools:
        print(t("models.needs_both", vendor=cat.vendor))
    return 0


def _peek_flag(argv: list[str], flag: str) -> str | None:
    """Return the last value passed for ``--flag VALUE`` or ``--flag=VALUE``."""
    found: str | None = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            break
        if arg == flag and i + 1 < len(argv):
            found = argv[i + 1]
            i += 2
            continue
        if arg.startswith(flag + "="):
            found = arg.split("=", 1)[1]
        i += 1
    return found


def _init_cli_locale(argv: list[str] | None) -> None:
    """Resolve the UI locale before argparse runs so ``--help`` is localized too."""
    tokens = sys.argv[1:] if argv is None else list(argv)
    explicit = _peek_flag(tokens, "--lang")
    cfg_path = _peek_flag(tokens, "--config")
    config_lang: str | None = None
    if explicit is None:
        try:
            config_lang = load_config(cfg_path).ui_language
        except ConfigError:
            config_lang = None
    set_locale(explicit, config_lang=config_lang)


def build_parser() -> argparse.ArgumentParser:
    stt_language_help = t("cli.arg.stt_language")
    p = argparse.ArgumentParser(
        prog="freefall",
        description=t("cli.description"),
    )
    p.add_argument("--version", action="version", version=f"freefall {__version__}")
    p.add_argument("--lang", metavar="CODE", help=t("cli.arg.lang"))
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_lang(sp):
        sp.add_argument("--lang", metavar="CODE", default=argparse.SUPPRESS, help=t("cli.arg.lang"))

    def common(sp):
        sp.add_argument("--config", help=t("cli.arg.config"))
        add_lang(sp)
        sp.add_argument(
            "--key-env",
            action="append",
            metavar="VENDOR=ENV",
            help=t("cli.arg.key_env"),
        )
        sp.add_argument("--display", type=int, help=t("cli.arg.display"))
        sp.add_argument("--exclude-app", action="append", metavar="BUNDLE_ID", help=t("cli.arg.exclude_app"))
        sp.add_argument("--capture-backend", default="auto", choices=["auto", "sck", "mss"])

    r = sub.add_parser("run", help=t("cli.cmd.run"))
    common(r)
    r.add_argument("--provider", help=t("cli.arg.provider"))
    r.add_argument("--decider", help=t("cli.arg.decider"))
    r.add_argument("--text", help=t("cli.arg.text"))
    r.add_argument("--voice", action="store_true", help=t("cli.arg.voice"))
    r.add_argument("--voice-file", help=t("cli.arg.voice_file"))
    r.add_argument("--stt", help=t("cli.arg.stt"))
    r.add_argument("--stt-language", metavar="CODE", help=stt_language_help)
    mode = r.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help=t("cli.arg.dry_run"))
    mode.add_argument("--live", action="store_true", help=t("cli.arg.live"))
    r.add_argument("--yes-live", action="store_true", help=t("cli.arg.yes_live"))
    r.add_argument("--max-turns", type=int, help=t("cli.arg.max_turns"))
    r.add_argument("--fps", type=float)
    r.add_argument("--runs-dir")
    r.add_argument("--no-tap", action="store_true", help=t("cli.arg.no_tap"))
    r.add_argument("--no-confirm", action="store_true", help=t("cli.arg.no_confirm"))
    r.add_argument("--quiet", action="store_true", help=t("cli.arg.quiet"))
    r.set_defaults(func=cmd_run)

    d = sub.add_parser("doctor", help=t("cli.cmd.doctor"))
    common(d)
    d.add_argument("--ping", action="store_true", help=t("cli.arg.doctor_ping"))
    d.add_argument("--ping-spec", action="append", help=t("cli.arg.doctor_ping_spec"))
    d.add_argument("--stt", help=t("cli.arg.doctor_stt"))
    d.add_argument("--stt-language", metavar="CODE", help=stt_language_help)
    d.set_defaults(func=cmd_doctor)

    m = sub.add_parser("models", help=t("cli.cmd.models"))
    m.add_argument("--config", help=t("cli.arg.config"))
    add_lang(m)
    m.add_argument("--provider", dest="catalog_vendor", required=True, choices=["openrouter", "vercel"])
    m.add_argument("--vision", action="store_true", help=t("cli.arg.models_vision"))
    m.add_argument("--tools", action="store_true", help=t("cli.arg.models_tools"))
    m.add_argument("--json", action="store_true", help=t("cli.arg.models_json"))
    m.add_argument("--refresh", action="store_true", help=t("cli.arg.models_refresh"))
    m.set_defaults(func=cmd_models)

    rp = sub.add_parser("replay", help=t("cli.cmd.replay"))
    add_lang(rp)
    rp.add_argument("run", nargs="?", default="runs", help=t("cli.arg.replay_run"))
    rp.set_defaults(func=cmd_replay)

    b = sub.add_parser("bench", help=t("cli.cmd.bench"))
    common(b)
    b.add_argument("target", nargs="?", default="capture", choices=["capture", "live"])
    b.add_argument("-n", type=int, default=10)
    b.add_argument("--provider", help=t("cli.arg.bench_provider"))
    b.add_argument("--provider-n", type=int, default=3)
    lb = b.add_argument_group(t("cli.cmd.bench_live_group"))
    lb.add_argument("--runs", type=int, default=10)
    lb.add_argument("--modes", default="live,planner", help=t("cli.arg.bench_modes"))
    lb.add_argument("--clients", default="headless", help=t("cli.arg.bench_clients"))
    lb.add_argument("--live-provider", default="gemini-live:gemini-4-live")
    lb.add_argument("--planner", default="gemini-computer-use:gemini-3.5-flash-lite", help=t("cli.arg.bench_planner"))
    lb.add_argument("--decider", help=t("cli.arg.bench_decider"))
    lb.add_argument("--stt", help=t("cli.arg.bench_stt"))
    lb.add_argument("--freefall", help=t("cli.arg.bench_freefall"))
    lb.add_argument("--fixture", help=t("cli.arg.bench_fixture"))
    lb.add_argument("--wav", help=t("cli.arg.bench_wav"))
    lb.add_argument("--timeout", type=float, default=40.0, help=t("cli.arg.bench_timeout"))
    lb.add_argument("--pause", type=float, default=2.0, help=t("cli.arg.bench_pause"))
    lb.add_argument("--out-dir", help=t("cli.arg.bench_out_dir"))
    lb.add_argument("--json", help=t("cli.arg.bench_json"))
    b.set_defaults(func=cmd_bench)
    serve = sub.add_parser("serve", help=t("cli.cmd.serve"))
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    for key in ("provider", "decider", "stt", "config"):
        serve.add_argument("--" + key)
    add_lang(serve)
    serve.add_argument("--stt-language", metavar="CODE", help=stt_language_help)
    serve.add_argument("--runs-dir", help=t("cli.arg.serve_runs_dir"))
    serve.add_argument("--pointer", help=t("cli.arg.serve_pointer"))
    serve.set_defaults(func=cmd_serve)
    speech = sub.add_parser("speech-model", help=t("cli.cmd.speech_model"))
    speech.add_argument("action", choices=["install", "status", "remove"])
    speech.add_argument(
        "model",
        nargs="?",
        default="parakeet:v3",
        choices=["parakeet:v3", "canary:180m-flash", "whisper:small", "whisper:turbo"],
    )
    speech.set_defaults(func=cmd_speech_model)
    mcp = sub.add_parser("mcp", help=t("cli.cmd.mcp"))
    mcp.add_argument("--http", metavar="127.0.0.1:8766")
    mcp.set_defaults(func=cmd_mcp)
    from .update import add_parser as add_update_parser

    add_update_parser(sub)  # freefall update check|download (design: src/freefall/update.py)

    notes = sub.add_parser("notes", help=t("cli.cmd.notes"))
    notes.add_argument("--config", help=t("cli.arg.config"))
    add_lang(notes)
    notes.add_argument("--json", action="store_true", help=t("cli.arg.notes_json"))
    nsub = notes.add_subparsers(dest="notes_cmd")
    nsub.add_parser("list", help=t("cli.cmd.notes_list"))
    na = nsub.add_parser("add", help=t("cli.cmd.notes_add"))
    na.add_argument("app")
    na.add_argument("text")
    nr = nsub.add_parser("remove", help=t("cli.cmd.notes_remove"))
    nr.add_argument("app")
    nsub.add_parser("clear", help=t("cli.cmd.notes_clear"))
    notes.set_defaults(func=cmd_notes)
    return p


def _running_apps() -> list[tuple[str, str]]:
    """(bundle file name, name macOS shows) for each running app; empty off
    macOS or without AppKit."""
    if sys.platform != "darwin":
        return []
    try:
        from AppKit import NSWorkspace
    except Exception:
        return []
    out = []
    for running in NSWorkspace.sharedWorkspace().runningApplications():
        shown, url = running.localizedName(), running.bundleURL()
        if shown and url is not None:
            out.append((str(url.lastPathComponent()), str(shown)))
    return out


def cmd_notes(args) -> int:
    from .app_notes import MAX_APPS, MAX_CHARS, MAX_LINES, AppNotes, AppNotesError, shown_name_hint

    try:
        cfg = _config_from_args(args)
    except ConfigError as exc:
        if not getattr(args, "json", False):
            raise
        # Freefall.app shows this line in Settings instead of a silent failure.
        message = f"The brain's config file has an error, so notes cannot be read or changed until it is fixed: {exc}"
        print(json.dumps({"ok": False, "error": message, "app": None, "apps": {}, "enabled": True}))
        return 2
    store = AppNotes.in_data_dir(cfg.data_dir)
    if getattr(args, "json", False):
        return _notes_json(args, cfg, store)
    try:
        match args.notes_cmd or "list":
            case "add":
                app, lines = store.add(args.app, args.text)
                print(t("notes.added", app=app, count=len(lines), max_lines=MAX_LINES))
                if shown := shown_name_hint(app, _running_apps()):
                    print(t("notes.shown_name_hint", shown=shown), file=sys.stderr)
            case "remove":
                app = store.remove(args.app)
                if app is None:
                    print(t("notes.no_notes_for_app", app=args.app.strip()))
                    return 1
                print(t("notes.removed", app=app))
            case "clear":
                store.clear()
                print(t("notes.cleared"))
            case _:
                notes = store.all()
                if not notes:
                    print(t("notes.empty"))
                for app, lines in notes.items():
                    print(f"{app}:")
                    for line in lines:
                        print(f"  - {line}")
                print(t("notes.limits", max_apps=MAX_APPS, max_lines=MAX_LINES, max_chars=MAX_CHARS, path=store.path))
                if not cfg.app_notes:
                    print(t("notes.disabled_note"))
    except AppNotesError as exc:
        print(t("cli.error.prefix", exc=exc), file=sys.stderr)
        return 2
    return 0


def _notes_json(args, cfg, store) -> int:
    """One JSON object for Freefall.app (Settings > Privacy): the outcome, the
    app name the notes are stored under, every app's notes, and whether notes
    are sent at all. Exit 0 when the action worked. ASCII only (\\u escapes,
    which Swift decodes): the output survives any locale's stdout encoding."""
    from .app_notes import AppNotesError

    out = {"ok": True, "error": None, "app": None, "apps": {}, "enabled": bool(cfg.app_notes)}
    try:
        match args.notes_cmd or "list":
            case "add":
                out["app"], _ = store.add(args.app, args.text)
            case "remove":
                out["app"] = store.remove(args.app)
                if out["app"] is None:
                    out.update(ok=False, error=f"no notes for {args.app.strip()}")
            case "clear":
                store.clear()
    except AppNotesError as exc:
        out.update(ok=False, error=str(exc))
    try:
        out["apps"] = store.all()  # what is stored now, also after a refused change
    except AppNotesError as exc:
        out.update(ok=False, error=out["error"] or str(exc))
    print(json.dumps(out, ensure_ascii=True))
    return 0 if out["ok"] else 1


def serve_notes(cfg: Config) -> list[str]:
    """Adjust cfg for an unattended brain and say what changed, in plain words."""
    notes = []
    if not _vendor_has_key(cfg, cfg.decider):
        notes.append(t("serve.note.decider_fallback", decider=cfg.decider))
        cfg.decider = "local"
    if (
        not _vendor_has_key(cfg, cfg.stt)
        and _key_vendor(cfg.provider) == "deepseek"
        and _vendor_has_key(cfg, cfg.provider)
    ):
        # Only when DeepSeek is the planner: it already gets the screen, so
        # voice never goes to a company the app did not name.
        notes.append(t("serve.note.stt_deepseek_fallback", stt=cfg.stt))
        cfg.stt = "deepseek:asr"
    from_app = os.environ.get(APP_KEYS_ENV)
    key_vendor = _key_vendor(cfg.provider)
    if not _vendor_has_key(cfg, cfg.provider):
        env = KEY_ENV_FOR.get(key_vendor or "", f"a {key_vendor} key")
        if from_app is not None:
            notes.append(t("serve.note.model_missing_key_app", provider=cfg.provider, env=env))
        else:
            notes.append(t("serve.note.model_missing_key_cli", provider=cfg.provider, env=env))
    elif key_vendor is not None:
        src = cfg.api_key_source(key_vendor)
        supplied = set(filter(None, (from_app or "").split(",")))
        where = t("serve.note.where_app") if src in supplied else t("serve.note.where_env")
        notes.append(t("serve.note.model_uses_key", provider=cfg.provider, src=src, where=where))
    from .audio.stt import LOCAL_VENDOR, LocalURLError, language_name, loopback_url

    if split_spec(cfg.stt)[0] == LOCAL_VENDOR:
        try:
            notes.append(t("serve.note.stt_local", stt=cfg.stt, url=loopback_url(cfg.base_url_unchecked(LOCAL_VENDOR))))
        except LocalURLError as exc:
            notes.append(t("serve.note.stt_local_refused", stt=cfg.stt, exc=exc))
    if cfg.stt_language:
        notes.append(t("serve.note.spoken_language", name=language_name(cfg.stt_language), code=cfg.stt_language))
    return notes


def interpreter_line(executable: str | None = None, prefix: str | None = None, base_prefix: str | None = None) -> str:
    """One startup line naming the Python that runs this brain, so a log shows
    whether the app used its bundled runtime, a venv, or another Python."""
    import platform

    exe = executable or sys.executable
    prefix = prefix or sys.prefix
    base_prefix = base_prefix or sys.base_prefix
    p = Path(prefix)
    if p.name == "python" and p.parent.name == "brain" and (p.parent / "manifest.json").exists():
        origin = "bundled in Freefall.app"
    elif prefix != base_prefix:
        origin = f"venv {prefix}"
    else:
        origin = "not bundled"
    return f"brain python: {exe} (Python {platform.python_version()}, {origin})"


def exit_with_app(stdin=None) -> None:
    """Freefall.app keeps our stdin open; when the app goes away (even a crash
    or force quit) stdin closes and the brain it started exits with it, so a
    stale brain with old keys never outlives the app."""
    import signal
    import threading

    stream = stdin or sys.stdin.buffer

    def watch():
        try:
            while stream.read(4096):
                pass
        except (OSError, ValueError):
            pass
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=watch, name="exit-with-app", daemon=True).start()


def cmd_serve(args):
    from .server import serve

    cfg = _config_from_args(args)
    if getattr(args, "runs_dir", None):
        cfg.log_sessions = True
    print(interpreter_line(), flush=True)
    for note in serve_notes(cfg):
        print(t("serve.note.prefix", note=note), flush=True)
    if os.environ.get("FREEFALL_EXIT_WITH_APP") == "1":
        exit_with_app()
    from .audio import local_speech

    if local_speech.is_local(cfg.stt):
        if why := local_speech.problem(cfg.stt):
            print(t("serve.note.prefix", note=t("serve.note.local_stt_not_ready", why=why)), flush=True)
        local_speech.preload(cfg.stt)
    if cfg.pointer and cfg.pointer.strip().lower() not in ("off", "none"):
        from .point import PointerError, pointer_url

        try:
            print(t("serve.pointer_lane", pointer=cfg.pointer, url=pointer_url(cfg.pointer, cfg)), flush=True)
        except PointerError as exc:
            print(t("cli.error.prefix", exc=exc), file=sys.stderr)
            return 2
    print(
        t("serve.listening", host=args.host, port=args.port, provider=cfg.provider, decider=cfg.decider),
        flush=True,
    )
    try:
        asyncio.run(serve(args.host, args.port, cfg))
    except OSError as exc:
        # 48 on macOS, 98 on Linux; Windows sockets report WSAEADDRINUSE (10048).
        if exc.errno in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", None)):
            check = f"netstat -ano | findstr :{args.port}" if sys.platform == "win32" else f"lsof -i :{args.port}"
            print(t("serve.port_in_use", port=args.port, check=check), file=sys.stderr)
            return 2
        raise
    except KeyboardInterrupt:
        return 0


def cmd_speech_model(args):
    """Short lines Freefall.app reads. status: "unavailable" (wrong Python), or
    "needs-runtime" if the local-stt extra is missing, then "<spec>
    ready|missing" per model. install: "progress 0.42" lines, then "ready"
    or "error <why>". The local-stt extra ships with the brain; nothing here
    installs Python packages."""
    import signal
    import threading

    from .audio import local_speech

    if args.action == "remove":
        try:
            local_speech.remove(args.model)
        except local_speech.LocalSpeechError as exc:
            print(f"error {exc}", flush=True)
            return 1
        print("missing", flush=True)
        return 0
    runtime = local_speech.runtime_available()
    if args.action == "status":
        if not local_speech.python_supported():
            print("unavailable", flush=True)
            print(local_speech.UNSUPPORTED, file=sys.stderr)
            return 0
        if not runtime:
            print("needs-runtime", flush=True)
        for spec in local_speech.MODELS:
            print(spec, "ready" if runtime and local_speech.installed(spec) else "missing", flush=True)
        return 0
    # Cancel in the app is a SIGTERM: exit through the cleanup, which deletes
    # the partial file.
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    shown = -1

    def progress(p):
        nonlocal shown
        if int(p * 100) > shown:
            shown = int(p * 100)
            print(f"progress {p:.2f}", flush=True)

    try:
        if not local_speech.python_supported():
            raise local_speech.LocalSpeechError(local_speech.UNSUPPORTED)
        if not runtime:
            raise local_speech.LocalSpeechError(local_speech.NO_RUNTIME)
        local_speech.install(args.model, progress)
    except local_speech.LocalSpeechError as exc:
        print(f"error {exc}", flush=True)
        return 1
    print("ready", flush=True)
    return 0


def cmd_mcp(args):
    from .mcp import run

    run(args.http)


def main(argv: list[str] | None = None) -> int:
    _init_cli_locale(argv)
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except ConfigError as exc:
        print(t("cli.error.prefix", exc=exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
