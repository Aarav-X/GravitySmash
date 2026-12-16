"""Windows tasks and connection checks, sharing one validated provider configuration."""

from __future__ import annotations

import asyncio
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import cli
from ._win32 import is_dialog_mouse_input
from .config import DEFAULT_BASE_URLS, Config, _is_loopback, check_base_url, load_config, split_spec
from .providers._http import aclose_all
from .providers.base import ProviderError
from .providers.discovery import fetch_models, model_id
from .redact import error_text, redact, redacting
from .safety import KillSwitch

DEMO = "fake:demo"
DEMO_TASK = "Simulate moving, clicking and typing"
PROVIDERS = {
    "OpenAI compatible · Chat": "openai-compatible",
    "OpenAI · Responses": "openai",
    "Claude · Messages": "anthropic",
    "Gemini · GenerateContent": "gemini",
    "DeepSeek": "deepseek",
    "OpenRouter": "openrouter",
    "Ollama": "ollama",
    "LM Studio": "lmstudio",
}
LOCAL = {"ollama", "lmstudio"}


def runs_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Freefall" / "runs"


def normalize_url(vendor: str, address: str) -> str:
    """Allow a base, a bare origin, or an endpoint copied from provider documentation."""
    url = address.strip().rstrip("/")
    if not url or not url.isprintable() or any(c.isspace() for c in url) or any(c in url for c in "\\#"):
        raise ValueError("Enter a complete URL without spaces, backslashes or fragments.")
    if vendor == "gemini" and url.endswith(":streamGenerateContent?alt=sse"):
        url = url.removesuffix("?alt=sse")
    if "?" in url:
        raise ValueError("Remove query parameters from the URL. Enter the key separately.")
    try:
        check_base_url(vendor, url)
        parts = urlsplit(url)
        target = httpx.URL(url)
        if not target.host or (target.scheme == "http" and not _is_loopback(target.host)) or parts.port == 0:
            raise ValueError
    except (ValueError, httpx.InvalidURL):
        raise ValueError("Use HTTPS or local HTTP. The URL must not contain credentials.") from None
    suffix = {"anthropic": "/messages", "openai": "/responses", "gemini": "/models"}.get(vendor, "/chat/completions")
    if vendor == "gemini":
        url = re.sub(r"/models/[^/]+:(?:streamGenerateContent|generateContent)$", "", url)
    if url.endswith("/models"):
        url = url.removesuffix("/models")
    elif url.endswith(suffix):
        url = url.removesuffix(suffix)
    elif url.endswith(("/chat/completions", "/responses", "/messages", ":streamGenerateContent", ":generateContent")):
        raise ValueError("The request path does not match the protocol. Check the protocol or enter a base URL.")
    if not urlsplit(url).path.strip("/") and vendor != "deepseek":
        url += "/v1beta" if vendor == "gemini" else "/v1"
    return url.rstrip("/")


def suggested_url(vendor: str) -> str:
    cfg = load_config()
    value = cfg.base_url_unchecked(vendor)
    if vendor == "openai-compatible" and value == DEFAULT_BASE_URLS[vendor]:
        value = DEFAULT_BASE_URLS["openai"]
    return normalize_url(vendor, value)


class DesktopConfig(Config):
    """Pin the selected URL and keep a pasted key out of dataclass fields, logs and child processes."""

    _entered_key = ""

    def base_url_unchecked(self, vendor: str) -> str:
        return self.base_urls[vendor] if vendor == split_spec(self.provider)[0] else super().base_url_unchecked(vendor)

    def api_key(self, vendor: str) -> str | None:
        if self._entered_key and vendor == split_spec(self.provider)[0]:
            return self._entered_key
        return super().api_key(vendor)


def connection(provider: str, address: str | None, *, has_key: bool, listing: bool = False) -> DesktopConfig:
    vendor, raw = split_spec(provider)
    if vendor not in PROVIDERS.values():
        raise ValueError("Choose a provider.")
    model = model_id(vendor, raw)
    if not listing and not model:
        raise ValueError("Choose or enter a valid model ID.")
    source = load_config(overrides={"provider": f"{vendor}:{model}", "decider": "local", "runs_dir": str(runs_dir())})
    configured = source.base_url_unchecked(vendor)
    base = normalize_url(vendor, configured if address is None else address)
    cfg = DesktopConfig(**source.public_dict())
    cfg.base_urls[vendor] = base
    # A pasted endpoint must not inherit another service's environment key.
    # Give local presets their own empty key list to prevent the generic adapter's fallback.
    if vendor in LOCAL or base != configured.rstrip("/"):
        cfg.key_envs[vendor] = []
    if vendor == "openai-compatible" and base == DEFAULT_BASE_URLS["openai"] == source.base_url_unchecked("openai"):
        cfg.key_envs[vendor] = list(source.key_envs.get("openai", []))
    optional = vendor in LOCAL or (vendor == "openai-compatible" and base != DEFAULT_BASE_URLS["openai"])
    public_list = listing and vendor == "openrouter" and base == DEFAULT_BASE_URLS[vendor]
    if not has_key and not optional and not public_list and not cfg.api_key(vendor):
        raise ValueError("Enter an API key for this URL.")
    return cfg


def prepare(provider: str, text: str, *, live: bool, has_key: bool, address: str | None = None):
    """Validate before starting capture. Treat task text as data, never as flags."""
    if not text.strip():
        raise ValueError("Enter a task first.")
    if provider == DEMO:
        if live:
            raise ValueError("The offline demo only supports preview mode.")
        # A broken user config must not prevent a fresh installation from being tested.
        cfg = Config(provider=DEMO, decider="local", runs_dir=str(runs_dir()))
    else:
        cfg = connection(provider, address, has_key=has_key)
    cfg.dry_run = not live
    cfg.confirmations = True
    cfg.risk_check = "mutating"
    args = cli.build_parser().parse_args(["run", "--live" if live else "--dry-run", f"--text={text.strip()}"])
    return args, cfg


def recipient(cfg: Config) -> str:
    """Show the actual destination, including a configured override, without URL secrets."""
    vendor, _ = split_spec(cfg.provider)
    target = httpx.URL(cfg.base_url(vendor))
    return f"{target.scheme}://{target.netloc.decode('ascii')}"


@contextmanager
def session_key(cfg: Config, key: str):
    if not key or cfg.provider == DEMO:
        yield
        return
    if not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
        raise ValueError("Paste only the API key, without spaces, line breaks or non-ASCII characters.")
    if not isinstance(cfg, DesktopConfig):
        raise ValueError("Select the provider again.")
    previous = cfg._entered_key
    cfg._entered_key = key
    try:
        with redacting(key):
            yield
    finally:
        cfg._entered_key = previous


def explain_error(exc: BaseException, key: str, tr=str) -> str:
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return tr("Request timed out. Check the network, proxy and service URL.")
    if isinstance(exc, httpx.ConnectError):
        return tr("Connection failed. Check the service, URL and network.")
    text = str(exc) if isinstance(exc, (ValueError, ProviderError)) else error_text(exc)
    if key:
        text = text.replace(key, "[redacted]")
    text = redact(text)[:300]
    for code, hint in (
        ("401", "Check your API key."),
        ("403", "Check the key and access permissions."),
        ("404", "Check the protocol, base URL and model ID."),
        ("429", "Check your quota or try again later."),
    ):
        if f"HTTP {code}" in text:
            return f"{text} {tr(hint)}"
    if "no text returned" in text:
        return tr("No text returned. Check whether the model supports this protocol and streamed text output.")
    return tr(text)


class DesktopRun:
    """A Stop request blocks new input immediately, including during model or dialog waits."""

    def __init__(self):
        self.stop = KillSwitch()
        self.prompt_open = threading.Event()

    def is_prompt_input(self, kind: str) -> bool:
        return self.prompt_open.is_set() and is_dialog_mouse_input(kind)

    async def _watch(self, work):
        task = asyncio.create_task(work)
        try:
            while not task.done():
                if self.stop.stopped:
                    return None
                await asyncio.wait([task], timeout=0.05)
            return task.result()
        finally:
            if not task.done():
                self.stop.trigger("window closed")
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def check(self, cfg: DesktopConfig, key: str, *, models: bool) -> list[str] | int | None:
        """A list request or a tiny text-only inference through the actual task adapter."""

        async def request():
            async with asyncio.timeout(45):
                if models:
                    return await fetch_models(cfg)
                start = time.perf_counter()
                ok, message = await cli._ping(cfg.provider, cfg, max_tokens=128)
                if not ok:
                    raise ProviderError(message.removeprefix("FAIL "))
                return round((time.perf_counter() - start) * 1000)

        with session_key(cfg, key):
            try:
                return await self._watch(request())
            finally:
                await aclose_all()

    async def run(self, args, cfg, key, output, confirm):
        if args.live and (cfg.provider == DEMO or args.no_tap or args.no_confirm or not cfg.confirmations):
            raise ValueError("Live mode requires a real model, input monitoring and confirmations.")
        with session_key(cfg, key):
            result = await self._watch(
                cli._run_async(
                    args,
                    cfg,
                    output=output,
                    killswitch=self.stop,
                    confirm=confirm,
                    is_prompt_input=self.is_prompt_input,
                )
            )
            return 130 if result is None else result
