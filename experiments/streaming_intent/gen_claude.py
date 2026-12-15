"""Training requests written by Claude (Haiku, through the Claude subscription via `claude -p`), validated.

Usage: python gen_claude.py ROUND [--calls 300] [--per-call 12] [--parallel 4] [--focus focus.txt]
Writes claude_data/round{ROUND}.jsonl: one accepted request per line with its element list. Lines that do not
compile, act on something not on screen, or put command words into dictated text are dropped.
The paid API is never used: ANTHROPIC_API_KEY is removed from the child environment.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gen_data import CHANNELS_TRAIN, CLAUSES_TRAIN, MESSAGES_TRAIN, PEOPLE_TRAIN, Builder
from grammar import compile_markup, run

HERE = Path(__file__).parent
MAX_CALLS = 300  # agreed per-round budget

CATEGORIES = [
    (3, "navigation to people and channels; about a quarter with self-corrections"),
    (3, "sidebar buttons, named the way people really talk: synonyms and indirect descriptions"),
    (4, "dictated messages after a writing verb, with words like and, no, sorry, actually, but, then, wait, "
        "don't, also, I inside or at the start of the text, and words like up, down, back, home, later, check, "
        "show, look, next inside the text"),
    (3, "messages dictated right after the name (message X…, DM X…, ping X…), some starting with sorry, "
        "actually, wait, no, but, don't or I"),
    (3, "message endings and fixes: send, don't send, hold off, cancel after sending, drop the draft (never "
        "mind, forget it, scratch that), word swaps, restarts"),
    (2, "compose requests: tell, let know, ask if, remind to, announce that, thank for"),
    (2, "searches with varied phrasing"),
    (3, "questions and tasks for the bigger model that mention people, channels or words like next, back, "
        "home, later, threads, saved; they trigger nothing until <end>"),
    (1, "other apps (open, switch to, launch, pull up…), some corrected, some lowercase"),
    (3, "multi-step chains mixing several kinds of requests"),
    (2, "speech-recognition noise: misheard first names (labelled as heard), lowercase, numbers as digits"),
]
PERSONAS = ["a terse engineer", "a polite project manager", "someone rambling with um and uh",
            "a non-native English speaker", "someone in a hurry", "a sales rep", "a designer", "a support lead",
            "a founder juggling five things", "a new hire who is unsure of the words"]

EXAMPLES = """go to Maja {goto Maja} and write {focus message} [the slides are in the drive] and send {send} it
open slack {open Slack} then show me my bookmarks {click @Later}
message Erik {goto Erik ; focus message} [actually the call moved to two] but don't send it
uh switch to the frontend {goto #frontend} channel no wait backend {goto #backend}
type {focus message} [lunch at 12] no 1 {erase 1 ; type "1"} and post {send} it
let them know the build is green and send {compose "let them know the build is green" ; send}
look up {search} [holiday schedule] <end> {key enter}
what did Nora say about the launch <end> {ask "what did Nora say about the launch"}
jump to Ingred {goto Ingred} and say {focus message} [I'll be back later] and send {send}
write {focus message} [can you check the numbers] never mind {cancel}"""

FORBIDDEN_DICTATED = {"post", "cancel", "stop"}
TRAILING = {"please", "it", "that", "now", "thanks", "too"}  # actions written after these belong a word earlier
SEND_WORDS = {"send", "post"}


def system_prompt() -> str:
    return ("You write training data for a model that turns a live voice transcript into Slack actions word by "
            "word. Follow this labeling guide exactly.\n\n" + (HERE / "LABELING.md").read_text() +
            "\n\nExamples of correct lines (other screens):\n" + EXAMPLES +
            "\n\nOutput only request lines in this markup, one per line, nothing else. Use only people, channels "
            "and buttons from the screen you are given (button labels exactly, as click @Label). Never use the "
            "words post, cancel or stop inside [ ] text. Make every line different in wording.")


def screen(rng: random.Random) -> list[tuple[int, str, str]]:
    b = Builder(rng, PEOPLE_TRAIN, CHANNELS_TRAIN, MESSAGES_TRAIN, CLAUSES_TRAIN, [], [], [], [])
    people = rng.sample(PEOPLE_TRAIN, rng.randint(4, 7))
    channels = rng.sample(CHANNELS_TRAIN, rng.randint(3, 6))
    return b.elements(people, channels)


def user_prompt(elements, category: str, persona: str, n: int, focus: str) -> str:
    people = [n_ for _, role, n_ in elements if role == "link" and not n_.startswith("#")]
    channels = [n_ for _, role, n_ in elements if n_.startswith("#")]
    buttons = [n_ for _, role, n_ in elements if role == "button"]
    extra = f"\nAlso cover: {focus}" if focus else ""
    return (f"Screen:\npeople: {', '.join(people)}\nchannels: {', '.join(channels)}\nbuttons: {', '.join(buttons)}\n\n"
            f"Write {n} requests as {persona} would say them. Kind: {category}.{extra}")


def ask_claude(system: str, prompt: str) -> str:
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    out = subprocess.run(
        ["claude", "-p", "--model", "haiku", "--tools", "", "--setting-sources", "", "--no-session-persistence",
         "--system-prompt", system, prompt],
        capture_output=True, text=True, timeout=180, env=env)
    if out.returncode != 0:
        raise RuntimeError(f"claude -p failed ({out.returncode}): {out.stderr.strip()[:300]}")
    return out.stdout


def accept(line: str, elements) -> str | None:
    """The line with click ids filled in, or None if it is not valid training data."""
    line = line.strip().strip("`")
    line = re.sub(r"^\s*(\d+[.)]|[-*])\s+", "", line)
    if not line or "{" not in line and "<end>" not in line:
        return None
    ids = {name: i for i, _, name in elements}
    try:
        line = re.sub(r"click @([^};]+?)\s*(?=[};])", lambda m: f"click {ids[m.group(1)]}", line)
    except KeyError:
        return None
    for span in re.findall(r"\[([^\]]*)\]", line):
        low = span.lower()
        if FORBIDDEN_DICTATED & set(low.split()) or re.search(r"\bi mean(t)?\b", low):
            return None  # command words, or text that reads like a correction
    # "send it {send}" -> "send {send} it": act on the deciding word, not on trailing words.
    pattern = re.compile(r"(\S+) (" + "|".join(TRAILING) + r") (\{[^}]*\})")
    while True:
        fixed = pattern.sub(lambda m: m.group(0) if m.group(1) in ("scratch", "forget", "}") or m.group(1).endswith("}")
                            else f"{m.group(1)} {m.group(3)} {m.group(2)}", line)
        if fixed == line:
            break
        line = fixed
    try:
        words, gold = compile_markup(line)
    except ValueError:
        return None
    if run(gold, elements).invalid or not any(gold) and "<end>" not in line:
        return None
    # The compiler moves a send to the word after "send"; any other send was marked on the wrong word.
    for prev, actions in zip([""] + words, gold):
        if "send" in actions and prev.lower() not in SEND_WORDS:
            return None
    return line


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("round", type=int)
    ap.add_argument("--calls", type=int, default=MAX_CALLS)
    ap.add_argument("--per-call", type=int, default=12)
    ap.add_argument("--parallel", type=int, default=4)
    ap.add_argument("--focus", help="file with extra things to cover, one per line, picked at random per call")
    args = ap.parse_args()
    if args.calls > MAX_CALLS:
        raise SystemExit(f"--calls is capped at {MAX_CALLS} per round (agreed budget)")
    focus = [l.strip() for l in Path(args.focus).read_text().splitlines() if l.strip()] if args.focus else []
    rng = random.Random(1000 + args.round)
    system = system_prompt()
    weights, cats = zip(*CATEGORIES)
    jobs = []
    for i in range(args.calls):
        elements = screen(rng)
        cat = rng.choices(cats, weights)[0]
        f = rng.choice(focus) if focus and rng.random() < 0.5 else ""
        jobs.append((elements, cat, user_prompt(elements, cat, rng.choice(PERSONAS), args.per_call, f)))

    out_path = HERE / "claude_data" / f"round{args.round}.jsonl"
    out_path.parent.mkdir(exist_ok=True)
    kept = seen = failed = 0

    def work(job):
        elements, cat, prompt = job
        try:
            return job, ask_claude(system, prompt)
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            return job, e

    with out_path.open("w") as f, ThreadPoolExecutor(args.parallel) as pool:
        for n, (job, text) in enumerate(pool.map(work, jobs), 1):
            elements, cat, _ = job
            if isinstance(text, Exception):
                failed += 1
                print(f"call failed: {text}", flush=True)
                if failed > 10:
                    raise SystemExit("more than 10 failed calls; stopping (subscription limit or auth?)")
                continue
            for line in text.splitlines():
                if not line.strip():
                    continue
                seen += 1
                ok = accept(line, elements)
                if ok:
                    kept += 1
                    f.write(json.dumps({"elements": elements, "markup": ok, "category": cat}) + "\n")
            if n % 20 == 0:
                print(f"{n}/{len(jobs)} calls, kept {kept}/{seen} lines", flush=True)
    print(f"wrote {out_path}: kept {kept}/{seen} lines from {len(jobs) - failed} calls ({failed} failed)")


if __name__ == "__main__":
    main()
