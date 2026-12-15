"""Append one loop round to results/ledger.md and print it. Usage: python ledger.py N "what changed"."""
from __future__ import annotations

import json
import sys
from pathlib import Path

RESULTS = Path(__file__).parent / "results"
HEAD = ("| Round | Change | Scoring: actions / requests / corrections / bad sends | Practice: actions / requests "
        "| Template: actions / requests | ms/word median / p95 (scoring) |\n|---|---|---|---|---|---|\n")


def pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def main():
    n, change = sys.argv[1], sys.argv[2]
    s, p, t = (json.loads((RESULTS / f"r{n}_{k}.json").read_text()) for k in ("score", "practice", "template"))
    row = (f"| {n} | {change} | {pct(s['action_accuracy'])} / {pct(s['request_success'])} / "
           f"{pct(s['corrections_handled'])} / {s['unexpected_sends']} | {pct(p['action_accuracy'])} / "
           f"{pct(p['request_success'])} | {pct(t['action_accuracy'])} / {pct(t['request_success'])} | "
           f"{s['ms_per_word_median']:.0f} / {s['ms_per_word_p95']:.0f} |\n")
    ledger = RESULTS / "ledger.md"
    if not ledger.exists():
        ledger.write_text("# Loop ledger\n\nTarget on scoring: actions ≥ 95%, corrections ≥ 90%, bad sends 0.\n\n" + HEAD)
    with ledger.open("a") as f:
        f.write(row)
    met = s["action_accuracy"] >= 0.95 and s["corrections_handled"] >= 0.90 and s["unexpected_sends"] == 0
    print(row.strip())
    print("TARGET MET" if met else "target not met")


if __name__ == "__main__":
    main()
