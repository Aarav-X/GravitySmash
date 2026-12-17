"""Optional Mac shortcuts. Only the owner can configure or invoke this router."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from contextvars import ContextVar
from collections import OrderedDict
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .. import instant
from ..commands import element_name
from ..platforms import resolve_platform

request_id = ContextVar("assistant_request", default=None)


def begin_request():
    request_id.set(uuid.uuid4().hex)


ROOT = Path(__file__).resolve().parents[3] / "local"
PORT = 18179
FILES = ("settings", "applications", "aliases")
COMPLEX = re.compile(
    r"\b(and|then|after|before|if|or|not|never|don't|without|except|unless|research|explain|why|screen|page|find|search|click|type|send|delete|write)\b|[,;:\n]",
    re.I,
)
VISUAL = re.compile(r"(?:click|press|focus|scroll|find|locate|point to|show me) (?:the )?[\w ’'\-]{1,72}[.!]?", re.I)
COMPLEX_VISUAL = re.compile(
    r"\b(and|or|then|why|if|unless|after|before|research|explain|compare|check|verify|delete|remove|submit|send|pay|confirm|buy|retry|again|troubleshoot|diagnose|wrong|issue|problem|error|broken|not|never|don['’]t)\b",
    re.I,
)
BUTTON = re.compile(r"(?:please )?(?:click|press|tap)(?: on)? (?:the )?([\w ’'\-]{1,64}?)(?: button)?[.!]?", re.I)


def norm(s):
    if not isinstance(s, str) or not s.strip() or not s.isprintable():
        raise ValueError("Expected a non-empty printable phrase")
    return " ".join(s.casefold().split()).rstrip(".!?")


@dataclass
class Router:
    settings: dict
    prefixes: list
    names: dict
    phrases: dict
    folders: dict
    websites: dict
    # Only successful mappings to registered apps. No audio, raw text, coordinates or planner results.
    cache: OrderedDict = field(default_factory=OrderedDict, repr=False)

    def target(self, intent):
        if intent.kind != "open":
            return None
        for name, url in self.websites.items():
            if intent.text == url:
                return name.title()
        for name, path in self.folders.items():
            if intent.text == path:
                return name.title() + " folder"
        if intent.text in self.names.values():
            return intent.text
        return None

    def strip(self, text):
        for prefix in self.prefixes:
            if m := re.match(re.escape(prefix) + r"(?:[\s,:!.-]+|$)", text.strip(), re.I):
                return text.strip()[m.end() :]
        return text

    def expand(self, text):
        if not text.isprintable() or not text.strip() or re.match(r"type\s", text, re.I):
            return text
        request = self.phrases.get(norm(text), text)
        if m := re.fullmatch(
            r"(?:(?:can|could|would) you |please )?(?:please )?(?:open(?: up)?|launch|switch to|pull up|bring up|go to) (?:the |my )?([\w '-]+?)(?:,? please)?[.!?]?",
            request,
            re.I,
        ):
            key = norm(m[1])
            alias = self.phrases.get(key, "")
            if alias.startswith("open "):
                return alias
            if key in self.names or key in self.websites or key in self.folders:
                return "open " + self.names.get(key, key)
        request = re.sub(r"^open up\s+", "open ", request, flags=re.I)
        if m := re.fullmatch(r"(?:open|launch|switch to)\s+(.+)", request, re.I):
            name = self.names.get(norm(m[1]))
            if name:
                return "open " + name
        return request

    def record(self, route, **values):
        if not self.settings["timings"]:
            return
        try:
            with (ROOT / "logs/timings.jsonl").open("a") as out:
                print(json.dumps(dict(time=time.time(), request=request_id.get(), route=route, **values)), file=out)
        except OSError:
            pass

    def timings(self, route, timings):
        for t in timings:
            c = t.clocks()
            self.record(
                route,
                inference_ms=c["inference"] if route == "Spark" else None,
                dispatch_ms=c["dispatch"],
                ack_ms=t.extra.get("ack_ms"),
                response_ms=c["app_response"],
            )

    def acknowledge(self, text, intent, success):
        key = hashlib.sha256(" ".join(text.casefold().split()).encode()).digest()
        self.cache.pop(key, None)
        if success and intent.kind == "open" and intent.text in self.names.values():
            self.cache[key] = intent.text
            if len(self.cache) > 128:
                self.cache.popitem(last=False)

    async def classify(self, text):
        # Only allow one explicitly named app. Never interpret UI content as a command.
        if not self.settings["classifier"] or not (ROOT / "runtime/router.pid").exists():
            return None
        if len(text) > 120 or COMPLEX.search(text) or not text.isprintable() or "?" in text:
            return None
        candidates = {
            app for name, app in self.names.items() if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I)
        }
        if len(candidates) != 1:
            return None
        app = candidates.pop()
        key = hashlib.sha256(" ".join(text.casefold().split()).encode()).digest()
        if self.cache.get(key) == app:
            self.cache.move_to_end(key)
            self.record("Local", cache_hit=True)
            return instant.Intent("open", text=app)
        payload = {
            "model": "local",
            "messages": [
                {
                    "role": "system",
                    "content": f"Is the user only asking to open or switch to {app}? Choose open. For questions, other actions, uncertainty or multiple steps choose pass. /no_think",
                },
                {"role": "user", "content": text},
            ],
            "temperature": 0,
            "max_tokens": 16,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "route",
                    "schema": {
                        "type": "object",
                        "properties": {"action": {"type": "string", "enum": ["open", "pass"]}},
                        "required": ["action"],
                        "additionalProperties": False,
                    },
                },
            },
        }
        try:
            async with (
                asyncio.timeout(self.settings["timeout_seconds"]),
                httpx.AsyncClient(trust_env=False, follow_redirects=False) as client,
            ):
                res = await client.post(f"http://127.0.0.1:{PORT}/v1/chat/completions", json=payload)
                res.raise_for_status()
                data = json.loads(res.json()["choices"][0]["message"]["content"])
                if data == {"action": "open"}:
                    return instant.Intent("open", text=app)
        except (TimeoutError, httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
            pass
        return None

    async def route(self, text, *, table=None, local_ready=True, **context):
        started = time.monotonic()
        request = self.expand(text)
        intent = instant.match(request, **context)
        if intent and intent.kind == "open":
            name = intent.text.casefold()
            # A follow-up about a page item needs screen context, not an app-name suggestion.
            if (
                not self.target(intent)
                and name not in self.websites
                and name not in self.names
                and name not in self.folders
                and re.fullmatch(
                    r"(?:first|second|third|fourth|last|next|previous|selected|highlighted) (?:one|module|link|item|result|file|email|message|tab|document|folder)",
                    name,
                )
            ):
                self.record("Spark", routing_ms=round((time.monotonic() - started) * 1000, 2))
                return None, "Spark", text
            if re.search(r"\b(or|then|and)\b", name) and "://" not in name:
                self.record("Spark", routing_ms=round((time.monotonic() - started) * 1000, 2))
                return None, "Spark", text
            intent = instant.Intent(
                "open", text=self.websites.get(name, self.folders.get(name, self.names.get(name, intent.text)))
            )
        if request.casefold().startswith("type ") and not intent:
            body = request[5:].strip()
            if (
                any(re.match(re.escape(prefix) + r",\s", body, re.I) for prefix in self.prefixes)
                and body.isprintable()
                and len(body) <= instant.MAX_TYPE_CHARS
            ):
                intent = instant.Intent("type", text=body)
        if request.casefold().rstrip(".!") in ("play pause", "toggle playback") and context.get("app") in (
            "Spotify",
            "Music",
        ):
            intent = instant.Intent("press", keys=("space",))
        if (
            not intent
            and table
            and not table.truncated
            and (m := BUTTON.fullmatch(request))
            and not re.search(r"\b(and|then|or|before|after|if|unless|not|never|don['’]t)\b", m[1], re.I)
        ):
            matches = [
                i
                for i, e in table.elements.items()
                if e.get("role") == "AXButton"
                and e.get("enabled", True)
                and element_name(e).casefold() == m[1].casefold()
            ]
            if len(matches) == 1:
                intent = instant.Intent("element", text=str(matches[0]))
        route = "Native"
        if not intent:
            inference_start = time.monotonic()
            intent = await self.classify(request) if local_ready else None
            if intent:
                self.record("Local", inference_ms=round((time.monotonic() - inference_start) * 1000, 2))
            route = "Local" if intent else "Spark"
        self.record(route, routing_ms=round((time.monotonic() - started) * 1000, 2))
        return intent, route, request

    def tune(self, provider, text):
        if (
            getattr(provider, "base_url", "").rstrip("/") == "http://127.0.0.1:8002/v1"
            and getattr(provider, "model", "").lower().startswith("holo4-")
            and hasattr(provider, "spark_record")
        ):
            provider.spark_record = self.record
        if (
            self.settings["fast_reasoning"]
            and VISUAL.fullmatch(text)
            and not COMPLEX_VISUAL.search(text)
            and hasattr(provider, "reasoning_effort")
        ):
            provider.fast_first_turn = True


def load(root):
    settings, apps, aliases = [json.loads((root / "config" / f"{key}.json").read_text()) for key in FILES]
    if not isinstance(settings, dict) or not isinstance(aliases, dict) or not isinstance(apps, list):
        raise ValueError("Expected settings and aliases objects and an application list")
    for k in ("enabled", "timings", "classifier", "fast_reasoning"):
        if type(settings[k]) is not bool:
            raise ValueError(k)
    if type(settings["timeout_seconds"]) not in (float, int) or not 0 < settings["timeout_seconds"] <= 5:
        raise ValueError("timeout_seconds must be between 0 and 5")
    if not isinstance(aliases["prefixes"], list):
        raise ValueError("prefixes must be a list")
    prefixes = sorted(map(norm, aliases["prefixes"]), key=len, reverse=True)
    names = {}
    if not isinstance(aliases["applications"], dict) or not isinstance(aliases["phrases"], dict):
        raise ValueError("Expected aliases.applications and aliases.phrases objects")
    for app in apps:
        if not re.fullmatch(r"[\w +&'-]{1,60}", app):
            raise ValueError(f"Invalid application name {app}")
        names[norm(app)] = app
    for app, words in aliases["applications"].items():
        if app not in apps or not isinstance(words, list):
            raise ValueError(f"Check aliases for {app} against applications.json")
        for word in words:
            if names.setdefault(norm(word), app) != app:
                raise ValueError(f"Ambiguous alias {word}")
    phrases = {}
    for phrase, target in aliases["phrases"].items():
        norm(target)
        if norm(phrase) in phrases or not instant.match(target, platform="macos", app="Safari"):
            raise ValueError(f"Invalid or duplicate shortcut {phrase}")
        phrases[norm(phrase)] = target
    folders = aliases.get("folders", {})
    if not isinstance(folders, dict):
        raise ValueError("Expected folders object")
    for path in folders.values():
        norm(path)
        if not path.startswith(("/", "~/")) or len(path) > 200:
            raise ValueError("Expected folder path")
    sites = aliases.get("websites", {})
    if not isinstance(sites, dict):
        raise ValueError("Expected websites object")
    for url in sites.values():
        norm(url)
        if not url.startswith("https://") or instant.instant_link(url) != url or len(url) > 200:
            raise ValueError("Expected an HTTPS link")
    return Router(
        settings,
        prefixes,
        names,
        phrases,
        {norm(k): v for k, v in folders.items()},
        {norm(k): v for k, v in sites.items()},
    )


_cache = None
_version = None
config_error = False


def current(cfg, platform=None):
    global _cache, _version, config_error
    if resolve_platform(platform) != "macos" or not getattr(cfg, "provider", "").startswith("openai-compatible:"):
        return None
    if not (ROOT / "config").is_dir() or (ROOT / "disabled").exists():
        return None
    try:
        version = tuple((ROOT / "config" / f"{name}.json").stat().st_mtime_ns for name in FILES)
        if version != _version:
            _cache = load(ROOT)
            _version = version
        config_error = False
    except (ValueError, KeyError, OSError, TypeError) as exc:
        config_error = True
        logging.warning("Freefall shortcuts unchanged. Check local/config: %s", exc)
    return _cache if _cache and _cache.settings["enabled"] else None


def native_target(router, name):
    """Only a configured folder, a standard home folder or an installed app bundle."""
    if name in router.websites.values():
        return name
    if name in router.folders.values():
        folder = Path(name).expanduser()
        return folder if folder.is_dir() and not folder.suffix else None
    if name.casefold() in ("downloads", "documents", "desktop", "pictures", "movies"):
        return Path.home() / name.capitalize()
    if re.fullmatch(r"[\w +&'-]{1,60}", name):
        for root in (
            "/Applications",
            "/System/Applications",
            "/Applications/Utilities",
            "/System/Applications/Utilities",
            "~/Applications",
            "~/.nix-profile/Applications",
            "/Applications/DaVinci Resolve",
        ):
            bundle = Path(root).expanduser() / (name + ".app")
            if (bundle / "Contents/Info.plist").is_file():
                return bundle
    return None


async def cli_route(router, text, brain, executor):
    from ..audio.utterance import is_stop

    begin_request()
    text = router.strip(text)
    if not text or is_stop(text):
        brain.killswitch.trigger("Stopped")
        return text, None, "Stopped"
    front = brain.front_app
    app = None
    if front and (pid := front.front_pid()):
        app = front.app_name(pid)
    intent, route, text = await router.route(text, app=app, platform="macos")
    if intent and intent.kind == "open":
        target = native_target(router, intent.text)
        if target:
            executor.direct_open = (intent.text, target)
        elif intent.text in router.folders.values() or intent.text in router.names.values():
            # Never retry a missing local shortcut as a planner instruction.
            executor.direct_open = None
        else:
            intent = None
    if intent and intent.kind == "click":
        intent = None
    if not intent:
        route = "Spark"
        router.tune(brain.provider, text)
    return text, intent, route


def spark_environment():
    """Read only this checkout's Spark credential. Never source a shell file."""
    from .services import SPEECH_URL

    env = {
        "FREEFALL_WHISPER_LOCAL_BASE_URL": SPEECH_URL,
        "FREEFALL_OPENAI_COMPATIBLE_BASE_URL": "http://127.0.0.1:8002/v1",
        "FREEFALL_DATA_DIR": str(ROOT / "runtime/brain"),
        "FREEFALL_RUNS_DIR": str(ROOT / "logs/runs"),
    }
    path = ROOT.parent / ".env"
    if path.is_file():
        for line in path.read_text().splitlines():
            key, _, value = line.partition("=")
            if key == "OPENAI_COMPATIBLE_API_KEY":
                env[key] = value.strip().strip("\"'")
    return env
