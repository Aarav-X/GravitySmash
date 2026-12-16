# Grounding stress cases

How much does the order of two similar controls matter? Run these from a
checkout with the Python environment active:

```sh
python scripts/bench_grounding.py > distractor-first.json
python scripts/bench_grounding.py --mirror > target-first.json
```

By default the tool calls Freefall's current `match_ax` on synthetic element
tables. No screen, input, model, key or network is used. The output measures
this resolver on purpose-built stress cases. It does not estimate typical
desktop accuracy. A successful command means the measurement ran.

There are ten confusing names in sparse and dense layouts. Each has a base
case, renumbered candidates, a missing candidate, a missing label and a
hidden target. The last needs an explicit abstention. Each orientation has
100 cases. The target is lower than the distractor by default. The mirrored
run exchanges their vertical positions. Look at the base slice separately
from cases in which the resolver lacks the necessary information.

## Evaluate other strategies offline

```sh
python scripts/bench_grounding.py --export .scratch/grounding
python scripts/bench_grounding.py --predictions predictions.jsonl
```

The first command requires a new directory. Its `requests.jsonl` has
three views of each task: elements, pixels and both. Use only the fields
provided to that view. The JPEG filenames are content digests. Do not give
an adapter any scoring state. Run the other strategy separately and return
one JSON line per prediction. Keep the same `--mirror` setting.

```json
{"id":"example","view":"elements","response":{"ref":2}}
{"id":"example","view":"pixels","response":{"point":[240,120]}}
{"id":"example","view":"both","response":{"abstain":true}}
```

Replace the example ID with the opaque ID in the request. Ref numbers are
specific to the visible table in that case. Points are screenshot pixels.
An unreported prediction is missing, not an abstention. Unavailable
strategies should be left unreported. The tool rejects duplicate IDs per
view and unknown cases.

`recalled` counts targets with a candidate at the correct location, even
when its label is blank. `selected_after_recall` measures selection among
these cases. The pixels-only view has no candidate recall denominator.
Per-trial data includes center error, table bytes and JPEG bytes. These
sizes describe the input, not billable tokens. No additional OCR or
numbered-mark implementation is required.

The paired section lists cases fixed or lost between two views, restricted
to cases with both predictions. Unmatched cases remain visible separately.
