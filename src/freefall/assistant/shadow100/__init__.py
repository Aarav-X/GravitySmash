"""Optional, bounded, observation only. No executor, provider or transcript persistence."""
from contextvars import ContextVar
import json
import os
import time
import fcntl
from pathlib import Path
from ...audio.vad import rms_dbfs
from .. import ROOT, request_id
from .engine import Engine
from .realtime import Policy

sample = ContextVar("shadow_sample", default=None)


def observe(text, pcm, started, handsfree, root=ROOT):
    sample.set(None)
    folder = root / "logs/shadow100"
    key = request_id.get()
    if not key or not (folder / "armed").is_file() or folder.is_symlink():
        return
    with (folder / "events.jsonl").open("a+") as out:
        fcntl.flock(out, fcntl.LOCK_EX | fcntl.LOCK_NB)
        out.seek(0)
        seen = {json.loads(line)["id"] for line in out if line.strip()}
        if key in seen or len(seen) >= 100:
            return
        now = time.monotonic()
        speech = None
        # PCM16 24 kHz, 20 ms frames counted backwards from recording closure.
        for end in range(len(pcm), 0, -960):
            if rms_dbfs(pcm[max(0,end-960):end]) > -45:
                speech = started - (len(pcm)-end)/48000
                break
        policy = Policy(Engine.load(root / "config"))
        before = time.monotonic()
        result = policy.resolve(text)
        elapsed = time.monotonic()-before
        wall = time.time()-time.monotonic()
        row = dict(id=key, mode="handsfree" if handsfree else "ptt",
                   closed=wall+started, speech=wall+speech if speech is not None else None,
                   status=result.status, reason=result.reason, routing_ms=elapsed*1000,
                   observer_ms=(time.monotonic()-now)*1000)
        out.write(json.dumps(row)+"\n")
        out.flush()
        sample.set(key)
        if len(seen)==99:
            os.replace(folder/"armed",folder/"complete")


def label_fields():
    key = sample.get()
    return {"shadowID": key} if key and key == request_id.get() else {}
