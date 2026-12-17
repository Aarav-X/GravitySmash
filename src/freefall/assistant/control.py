"""Owner-approved choices, scoped to one connection and one task."""

import asyncio
import difflib
import json
import re
import tempfile
import uuid
from pathlib import Path
from .. import assistant, instant
from ..audio.utterance import is_stop


def destinations(r):
    return {**r.names, **{key: key for key in (*r.websites, *r.folders)}}


def lesson(r, text):
    m = re.fullmatch(r"when I say (.{1,40}?),? I mean (?:open )?(.+?)[.!]?", text, re.I)
    if not m:
        return None
    name, target = map(assistant.norm, m.groups())
    choices = destinations(r)
    if (
        not re.fullmatch(r"[\w '-]+", name)
        or name in choices
        or name in r.phrases
        or name in r.prefixes
        or "open " + name in r.phrases
        or instant.match(name, platform="macos", app="Safari")
        or is_stop(name)
        or assistant.COMPLEX.search(name)
        or target not in choices
    ):
        return None
    return name, choices[target]


def save(r, name, target):
    path = assistant.ROOT / "config/aliases.json"
    if path.is_symlink() or assistant.config_error:
        raise ValueError
    original = path.read_bytes()
    aliases = json.loads(original)
    if lesson(r, f"when I say {name} I mean {target}") != (name, target):
        raise ValueError
    aliases["phrases"][name] = "open " + target
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(json.dumps(aliases, indent=2, ensure_ascii=False).encode() + b"\n")
    staged = Path(tmp.name)
    try:
        if path.read_bytes() != original:
            raise ValueError
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def suggestion(r, intent):
    if not intent or intent.kind != "open" or r.target(intent) or "://" in intent.text:
        return None
    if assistant.native_target(r, intent.text):
        return None
    choices = destinations(r)
    matches = difflib.get_close_matches(intent.text.casefold(), choices, n=2, cutoff=0.72)
    return choices[matches[0]] if matches else ""


class Choices:
    def __init__(self, s):
        self.s = s
        self.pending = self.timer = self.queued = None

    async def clear(self):
        if self.timer:
            self.timer.cancel()
        if self.pending:
            self.pending = None
            await self.s.emit("assistant.offer")

    async def offer(self, kind, title, value, router):
        await self.clear()
        token = uuid.uuid4().hex
        self.pending_request = assistant.request_id.get()
        self.pending = (token, kind, value, router, self.s.job)
        self.timer = asyncio.get_running_loop().call_later(30, lambda: asyncio.create_task(self.expire(token)))
        await self.s.emit("assistant.offer", id=token, action=kind, title=title)
        await self.s.assistant_notice(title + " · Choose in Freefall")

    async def expire(self, token):
        if self.pending and self.pending[0] == token:
            await self.clear()

    async def choose(self, data):
        s = self.s
        if not s.owner or not self.pending or self.pending[0] != data.get("id"):
            return
        token = assistant.request_id.set(self.pending_request)
        try:
            await self._choose(data)
        finally:
            assistant.request_id.reset(token)

    async def _choose(self, data):
        s = self.s
        _, kind, value, r, job = self.pending
        await self.clear()
        action = data.get("choice")
        if action == "Cancel":
            return
        if assistant.current(s.cfg, s.platform) is not r or s.guard_tripped() or s.job is not job:
            await s.assistant_notice("Request changed. Please repeat.")
            return
        if kind == "Save" and action == kind:
            try:
                save(r, *value)
            except (OSError, ValueError, KeyError, TypeError):
                await s.assistant_notice("Could not save. Check aliases.json.")
                return
            await s.assistant_notice("Saved “" + value[0] + "”")
        elif kind == "Open" and action == kind:
            await s.start("open " + value, user=True)
        elif kind == "Switch task" and action in ("Switch task", "Do next"):
            if action == "Switch task":
                await s.stop()
            elif not job.done():
                if not self.queued:
                    self.queued = asyncio.create_task(self.follow(job, value, r))
                    await s.assistant_notice("Queued after success · Chat, stop cancels both")
                return
            elif job.cancelled() or job.exception() or not job.result():
                await s.assistant_notice("Task did not finish. Please repeat.")
                return
            await s.start(value, user=True)

    async def follow(self, job, text, router):
        s = self.s
        try:
            if (
                await asyncio.shield(job)
                and s.job is job
                and not s.guard_tripped()
                and assistant.current(s.cfg, s.platform) is router
            ):
                await s.start(text, user=True)
            else:
                await s.assistant_notice("Skipped queued request")
        except Exception:
            await s.assistant_notice("Queued task unavailable. Please repeat.")
        finally:
            if self.queued is asyncio.current_task():
                self.queued = None

    async def stop(self):
        if self.queued and self.queued is not asyncio.current_task():
            self.queued.cancel()
            self.queued = None
        await self.clear()
