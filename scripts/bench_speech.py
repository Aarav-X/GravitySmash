"""Compare local or saved speech results against the same labeled recordings."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import re
import statistics
import unicodedata
import wave
from collections import Counter, defaultdict
from pathlib import Path

from freefall.audio import local_speech
from freefall.audio.sources import read_wav
from freefall.audio.vad import EnergyVAD

PROMPTS = Path(__file__).resolve().parents[1] / "tests/fixtures/bench/speech-prompts.jsonl"


def units(text, lang):
    words = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold())
    return list("".join(words)) if lang == "zh" else words


def distance(a, b):
    """Levenshtein distance in the language's scoring units."""
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            row.append(min(row[-1] + 1, prev[j] + 1, prev[j - 1] + (x != y)))
        prev = row
    return prev[-1]


def contains(tokens, phrase, lang):
    part = units(phrase, lang)
    return bool(part) and any(tokens[i : i + len(part)] == part for i in range(len(tokens) - len(part) + 1))


def rows(path):
    items = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            if not isinstance(r["id"], str) or not r["id"] or r["id"] in items:
                raise ValueError("missing or duplicate id")
            items[r["id"]] = r
    if not items:
        raise ValueError("empty JSONL file")
    return items


def value(x):
    if x is not None and (type(x) not in (int, float) or not math.isfinite(x) or x < 0):
        raise ValueError("invalid duration")
    return x


def score(ref, pred):
    lang = ref["language"]
    expected = units(ref["text"], lang)
    slots = ref["slots"]
    if not isinstance(slots, list) or any(not isinstance(g, list) for g in slots):
        raise ValueError("each slot must list the accepted alternatives")
    if (not expected and (not ref.get("silence") or slots)) or any(
        not any(contains(expected, s, lang) for s in group) for group in slots
    ):
        raise ValueError("check reference and required phrases")
    result = dict(id=ref["id"], language=lang, condition=ref.get("condition", "default"))
    if pred is None:
        return dict(result, status="missing")
    if ref["sha256"] != pred["sha256"]:
        raise ValueError("audio digest does not match the manifest")
    if pred.get("error"):
        return dict(result, status="transcription_error")
    actual = units(pred["text"], lang)
    if not expected:
        return dict(result, status="false_start" if actual else "silence")
    elapsed = value(pred.get("elapsed_ms"))
    duration = value(ref.get("duration_ms"))
    correct = sum(any(contains(actual, s, lang) for s in options) for options in slots)
    return dict(
        result,
        status="recognized" if actual else "empty",
        edits=distance(expected, actual),
        reference_units=len(expected),
        all_slots=(correct == len(slots)) if slots else None,
        missed_slots=len(slots) - correct,
        elapsed_ms=elapsed,
        real_time_factor=elapsed / duration if duration and elapsed is not None else None,
    )


def median(xs):
    valid = [x for x in xs if x is not None]
    return statistics.median(valid) if valid else None


def summarize(items):
    valid = [r for r in items if "edits" in r]
    n = sum(r["reference_units"] for r in valid)
    return dict(
        planned=len(items),
        observed=len(valid),
        status=Counter(r["status"] for r in items),
        reference_units=n,
        error_rate=sum(r["edits"] for r in valid) / n if n else None,
        slots_correct=sum(r["all_slots"] is True for r in valid),
        timed=sum(r["elapsed_ms"] is not None for r in valid),
        median_ms=median(r["elapsed_ms"] for r in valid),
        median_rtf=median(r["real_time_factor"] for r in valid),
    )


def evaluate(manifest, predictions):
    if predictions.keys() - manifest.keys():
        raise ValueError("predictions contain an unknown recording")
    trials = []
    groups = defaultdict(list)
    for key, r in manifest.items():
        row = score(r, predictions.get(key))
        trials.append(row)
        groups[(row["language"], row["condition"])].append(row)
    by_group = [
        dict(
            language=lang,
            condition=condition,
            unit="character" if lang == "zh" else "word",
            metric="observed-only CER" if lang == "zh" else "observed-only WER",
            slot_trials=sum(bool(manifest[r["id"]]["slots"]) for r in group),
            **summarize(group),
        )
        for (lang, condition), group in sorted(groups.items())
    ]
    return dict(groups=by_group, trials=trials)


def recording(base, r):
    file = (base / r["wav"]).resolve()
    if not file.is_relative_to(base.resolve()) or hashlib.sha256(file.read_bytes()).hexdigest() != r["sha256"]:
        raise ValueError("unexpected audio path or digest")
    pcm, rate = read_wav(file)
    if not pcm or not rate:
        raise ValueError("empty recording")
    length = 1000 * len(pcm) / 2 / rate
    if r.get("duration_ms") is not None and abs(value(r["duration_ms"]) - length) > 1000 / rate:
        raise ValueError("duration disagrees with samples")
    return pcm, rate


def endpoints(base, manifest, chunk_ms):
    """A separate input segmentation check, not a speech recognition score."""
    out = []
    for r in manifest.values():
        pcm, hz = recording(base, r)
        vad = EnergyVAD(rate=hz)
        padded = pcm + bytes(hz * 2 * 3)
        step = max(1, round(hz * chunk_ms / 1000)) * 2
        ends = [
            round(e.t * 1000, 3)
            for i in range(0, len(padded), step)
            for e in vad.feed(padded[i : i + step], emit_speech=False)
            if e.kind == "end"
        ]
        label = value(r.get("last_voiced_ms"))
        gap = ends[0] - label if ends and label is not None else None
        out.append(
            dict(
                id=r["id"],
                ends_ms=ends,
                first_end_minus_voiced_ms=gap,
                cut_off=gap < 0 if gap is not None else None,
                no_end=not ends,
            )
        )
    return out


class InitializationError(RuntimeError):
    """A single backend could not start. Other results are still usable."""


async def recognize(spec, base, manifest):
    try:
        if local_speech.problem(spec) is not None:
            return None
        stt = local_speech.LocalTranscription(spec)
        await stt.warm()
    except Exception:
        # Avoid exposing model paths and keep input errors outside this boundary.
        raise InitializationError from None
    results = {}
    for key, r in manifest.items():
        pcm, rate = recording(base, r)
        stt.language_hint = r["language"]
        try:
            text = await stt.transcribe(pcm, rate)
            results[key] = dict(text=text, sha256=r["sha256"], elapsed_ms=stt.last_ms)
        except Exception:
            results[key] = dict(error=True, sha256=r["sha256"])
    return results


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest", type=Path, help="reference JSONL with audio digests")
    p.add_argument("--results", action="append", type=Path, default=[], help="saved transcripts, one file per backend")
    p.add_argument("--local", action="append", choices=local_speech.MODELS, default=[], help="installed models only")
    p.add_argument("--endpoint", type=int, choices=(20, 30, 40), help="also replay WAVs at this chunk size in ms")
    args = p.parse_args(argv)
    if bool(args.manifest) != bool(args.results or args.local or args.endpoint):
        p.error("use --manifest with --results, --local or --endpoint")
    out = dict(schema="speech-v1", controls=not args.manifest, backends={})
    try:
        manifest = rows(args.manifest or PROMPTS)
        if not args.manifest:
            for r in manifest.values():
                r["sha256"] = "synthetic"
            out["backends"]["answer_key"] = evaluate(manifest, manifest)
        else:
            base = args.manifest.parent
            if not all(re.fullmatch("[0-9a-f]{64}", r["sha256"]) for r in manifest.values()):
                raise ValueError("invalid audio SHA-256")
            if len(set(args.local)) != len(args.local):
                raise ValueError("duplicate local model")
            for path in args.results:
                if path.stem in out["backends"] or path.stem in args.local:
                    raise ValueError("use unique result names")
                out["backends"][path.stem] = evaluate(manifest, rows(path))
            for spec in args.local:
                try:
                    result = asyncio.run(recognize(spec, base, manifest))
                except InitializationError:
                    out["backends"][spec] = {"status": "initialization_error"}
                    continue
                out["backends"][spec] = (
                    evaluate(manifest, result) if result is not None else {"status": "not_installed"}
                )
            if args.endpoint:
                out["chunk_ms"] = args.endpoint
                out["endpoints"] = endpoints(base, manifest, args.endpoint)
    except (OSError, KeyError, ValueError, TypeError, AttributeError, wave.Error, EOFError):
        p.error("invalid reference, transcript or WAV data")
    print(json.dumps(out, indent=2))
    return int(
        any(
            b.get("status") in {"not_installed", "initialization_error"}
            or any(r["status"] in {"missing", "transcription_error"} for r in b.get("trials", []))
            for b in out["backends"].values()
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
