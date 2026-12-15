# Improvement loop (agreed with the user, 2026-12-15)

Iterate on the 0.6B until it meets the target on a test it never shaped, then stop and report.

## Test sets

| Set | File | Written by | What the loop may look at |
|---|---|---|---|
| Practice | `natural_test_v2.txt` (round 3), then `practice/roundN.txt` | separate agent, new each round | every failure |
| Scoring | `natural_test_score.txt` | separate agent, once | the score only (`--hide-failures`); never open the file |
| Final check | `natural_test_final.txt` | separate agent, at the end | the score only |

All sets and all training data follow `LABELING.md`. Writers of test sets never see `gen_data.py`, `data/`,
`claude_data/`, `results/` or other test sets.

## Each round

1. Group the practice failures by cause.
2. Change the training data, label rules (`LABELING.md` first) or settings. Never edit the scoring set.
3. Generate data: templates (`gen_data.py`) plus Claude-written requests (`gen_claude.py`, Haiku through the
   Claude subscription, at most 300 calls per round, never the paid API).
4. Train at the agreed level: `nice -n 19 taskpolicy -b`, `--batch 8 --duty 0.75` (`echo 0.5 > throttle` to
   slow down live).
5. Score practice, scoring and template test; add a row to `results/ledger.md`.
6. Commit on this branch (no push). Adapters and generated data stay out of git; Claude-written data is kept.
7. Send the user a two-line status.

## Stop when (first that applies)

1. **Target met** on the scoring set: action accuracy ≥ 95%, unexpected sends 0, corrections handled ≥ 90%.
   Then score the final check and report.
2. **6 rounds** (rounds 3–8) or about 5 hours.
3. **Stalled**: two rounds in a row gain less than 2 points of action accuracy on the scoring set. Before
   stopping, try the 1.7B once on the best data.
4. **Unsafe**: an unexpected send that one round of fixes does not remove.

On 2–4 report the best adapter, what blocks the target and a recommendation.

## Never

Touch real apps, push, use the paid API, or send the user's personal details in a prompt.
