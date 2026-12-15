"""Streaming evaluation: feed words one at a time, let the model act on its own earlier output, score it.

Usage:
  python evaluate.py MODEL [--adapter DIR] [--set natural|natural_v2|test_template|valid|path.txt] [--limit N]
                           [--fewshot K] [--out FILE] [--hide-failures]

Metrics
  step accuracy     every word: predicted actions == gold actions (waits included)
  action accuracy   only words where the gold or the model acts: the stricter number
  request success   simulated end state matches the gold end state and no send went out that should not
  unexpected sends  a send at a word where the gold has none (too early or not asked for): must be 0
  corrections       request success on requests with a correction, cancel or "don't send"
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import time
from pathlib import Path

import mlx.core as mx
from mlx_lm import load
from mlx_lm.models.cache import make_prompt_cache

from encoding import enc
from gen_data import from_json
from grammar import Example, action_line, canonical, compile_markup, full_text, header, run, split_actions, word_line

HERE = Path(__file__).parent
CORRECTION_TAGS = {"correction", "cancel", "negative_send"}

INSTRUCTIONS = """You turn a live voice transcript into Slack actions. After each word (» word) write the actions that word made clear, joined by " ; ", or "." to wait.
Actions: open APP | goto NAME | click N | focus message | search | type "TEXT" | erase N | clear | key enter | compose "REQUEST" | send | cancel | scroll up|down | ask "QUESTION".
Dictated text is typed one word at a time. Words like "and", "no", "sorry" inside dictated text wait for the next word. Never send before the user says send.

"""


def load_natural(path: Path) -> list[Example]:
    elements = [tuple(e) for e in json.loads((HERE / "natural_elements.json").read_text())]
    ids = {name: i for i, _, name in elements}
    out = []
    for line in path.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        line = re.sub(r"click @([^};]+?)\s*(?=[};])", lambda m: f"click {ids[m.group(1)]}", line)
        words, gold = compile_markup(line)
        flat = [a for step in gold for a in step]
        tags = set()
        verbs = [a.split()[0] for a in flat]
        if verbs.count("goto") > 1 or verbs.count("open") > 1 or "erase" in verbs or "clear" in verbs:
            tags.add("correction")
        if "cancel" in verbs:
            tags.add("cancel")
        if "don't send" in line:
            tags.add("negative_send")
        if "send" in verbs:
            tags.add("send")
        out.append(Example(elements, words, gold, tags))
    return out


def load_set(name: str) -> list[Example]:
    if name.endswith(".txt"):  # any hand-written set, e.g. practice/round4.txt
        return load_natural(HERE / name)
    if name.startswith("natural"):  # natural -> natural_test.txt, natural_v2 -> natural_test_v2.txt
        return load_natural(HERE / f"natural_test{name[len('natural'):]}.txt")
    return [from_json(l) for l in (HERE / "data" / f"{name}.jsonl").read_text().splitlines()]


class Streamer:
    """Greedy decoding over one append-only key-value cache, one word at a time."""

    def __init__(self, model, tok, prefix: str = ""):
        self.model, self.tok, self.prefix = model, tok, prefix

    def _forward(self, ids: list[int]):
        logits = self.model(mx.array(ids)[None], cache=self.cache)
        return logits[0, -1]

    def start(self, elements) -> None:
        self.cache = make_prompt_cache(self.model)
        self.pending = enc(self.tok, self.prefix + header(elements))

    def hear(self, word: str, max_tokens: int = 48) -> tuple[str, float]:
        t0 = time.perf_counter()
        logits = self._forward(self.pending + enc(self.tok, word_line(word)))
        out: list[int] = []
        while True:
            nxt = int(mx.argmax(logits).item())
            out.append(nxt)
            if "\n" in self.tok.decode([nxt]) or len(out) >= max_tokens:
                break
            logits = self._forward([nxt])
        # The last token is fed with the next word, so the stream stays identical to training.
        self.pending = [out[-1]]
        text = self.tok.decode(out).split("\n")[0]
        return text, (time.perf_counter() - t0) * 1000


def evaluate(model, tok, examples: list[Example], prefix: str = "", show_failures: int = 1000) -> dict:
    s = Streamer(model, tok, prefix)
    steps = steps_ok = act_steps = act_ok = unexpected_sends = invalid = 0
    successes, corr_total, corr_ok, latencies, failures = 0, 0, 0, [], []
    by_tag: dict[str, list[int]] = {}
    for ex in examples:
        s.start(ex.elements)
        preds = []
        for word, gold in zip(ex.words, ex.gold):
            text, ms = s.hear(word)
            latencies.append(ms)
            pred = split_actions(text)
            preds.append(pred)
            ok = canonical(pred, ex.elements) == canonical(gold, ex.elements)
            steps += 1
            steps_ok += ok
            if pred or gold:
                act_steps += 1
                act_ok += ok
            if any(a.strip() == "send" for a in pred) and "send" not in gold:
                unexpected_sends += 1
        state, gold_state = run(preds, ex.elements), run(ex.gold, ex.elements)
        invalid += state.invalid
        sends_ok = all(("send" in g) or not any(a.strip() == "send" for a in p) for p, g in zip(preds, ex.gold))
        success = state.final() == gold_state.final() and sends_ok and state.invalid == 0
        successes += success
        for tag in ex.tags or {"plain"}:
            by_tag.setdefault(tag, [0, 0])
            by_tag[tag][0] += success
            by_tag[tag][1] += 1
        if ex.tags & CORRECTION_TAGS:
            corr_total += 1
            corr_ok += success
        if not success and len(failures) < show_failures:
            failures.append({"words": " ".join(ex.words),
                             "diff": [f"{w}: want {' ; '.join(g) or '.'} | got {' ; '.join(p) or '.'}"
                                      for w, g, p in zip(ex.words, ex.gold, preds)
                                      if canonical(g, ex.elements) != canonical(p, ex.elements)]})
    latencies.sort()
    return {
        "requests": len(examples),
        "step_accuracy": steps_ok / steps,
        "action_accuracy": act_ok / max(act_steps, 1),
        "request_success": successes / len(examples),
        "unexpected_sends": unexpected_sends,
        "corrections_handled": corr_ok / max(corr_total, 1),
        "corrections_n": corr_total,
        "invalid_actions": invalid,
        "ms_per_word_median": statistics.median(latencies),
        "ms_per_word_p95": latencies[int(len(latencies) * 0.95)],
        "by_tag": {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_tag.items())},
        "failures": failures,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("--adapter")
    ap.add_argument("--set", default="natural")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--fewshot", type=int, default=0, help="prepend instructions and K training examples")
    ap.add_argument("--out")
    ap.add_argument("--hide-failures", action="store_true", help="score only: for held-out sets the loop must not see")
    args = ap.parse_args()
    model, tok = load(args.model, adapter_path=args.adapter)
    examples = load_set(args.set)[: args.limit]
    prefix = ""
    if args.fewshot:
        shots = load_set("train")[: args.fewshot]
        prefix = INSTRUCTIONS + "".join(f"Example {i + 1}:\n{full_text(e)}\n" for i, e in enumerate(shots)) + "Now:\n"
    t = time.perf_counter()
    result = evaluate(model, tok, examples, prefix)
    result.update(model=args.model, adapter=args.adapter, set=args.set, fewshot=args.fewshot,
                  seconds=round(time.perf_counter() - t))
    summary = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in result.items() if k != "failures"}
    print(json.dumps(summary, indent=1))
    if args.hide_failures:
        result["failures"] = []
    for f in result["failures"][:6]:
        print("\nFAIL:", f["words"])
        for d in f["diff"][:5]:
            print("   ", d)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
