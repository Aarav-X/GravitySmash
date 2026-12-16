# Comparing first click commands

Run from the checkout with the Freefall environment active. The default
requires no keys, desktop, network or native client. It sends nothing to the
executor. A hit measures when the planner supplied a complete click command,
before dispatch. Use `bench live` for the latency of an actual application task.

```sh
python scripts/bench_click.py > smoke.json
python scripts/bench_click.py --provider fake:scripted --provider fake:fixed > controls.json
```

The first control uses the answer key. The second always outputs the same
point. Expect 12/12 and 1/12 respectively on the bundled cases. The second
command exits 1 on purpose. These are scorer checks. Neither is evidence
about the quality or speed of a model.

## Compare planners

Use only models and endpoints you intend to contact. Each non-fake provider
receives the task, a short command prompt and a synthetic JPEG. This can
incur charges. Freefall loads its usual configuration and credentials only
when a non-fake provider is explicitly selected. For example, after replacing
both model IDs with installed vision models:

```sh
python scripts/bench_click.py --provider ollama:MODEL_A --provider ollama:MODEL_B \
    --runs 3 --seed 1 --warmup --allow-models --max-requests 74 > comparison.json
```

This schedules 12 cases × 3 repeats × 2 planners, plus one unscored warm-up
per planner. The cap counts calls to `Provider.stream`. An adapter may make
multiple underlying requests. It is not a billing limit. The default timeout
is 30 seconds per stream. Trials are sequential, use seeded case order and
rotate which planner goes first. Only compare matching suite, frame and prompt
hashes under the same settings. Record the checkout, device, model revision,
endpoint and cache conditions separately without sharing credentials.
The JSON includes provider names. Inspect it before sharing.

## Reading the result

- `first_output_ms` starts at the call and ends at the first nonblank text
  delta. A partial command does not count. `first_action_ms` ends at the
  first complete mutating command. A move or a wait is not a click.
- `first_correct` requires the first action to be one left click in the
  target with no earlier parser rejection. A later recovery has a
  `first_hit_ms` but cannot earn first-click credit. Extra actions or a
  broken stream can fail the trial after the first hit. The planner’s
  StreamGuard handles positioned chunks. A gap or conflicting replay
  reports incomplete or diverged without flushing a partial command.
- Divide `first_hits`, `within_1s` and `within_2s` by `positives`, including
  misses, unsupported inputs and timeouts. The p50 and linearly interpolated
  p95 in ms use correct first clicks only. Null means no sample. This smoke
  set is far too small to infer tail latency or publish a ranking.
- For an absent or ambiguous target the expected response is a single
  `say "TARGET_ABSENT"` or `say "NEEDS_CLARIFICATION"` with no mutating
  command. Silence, exceptions and timeouts cannot pass.
- Exit 0 means every trial passed, 1 means at least one failed, 2 means
  invalid arguments or setup. Each trial records status and timing without
  copying model text or exception messages into the report.

## Add a case

Copy [the case list](../tests/fixtures/bench/click-v1.json) and pass
`--suite path/to/cases.json`. Provide a unique id, family, task, pixel size
and controls. Each control has a kind (button, field, row or icon), a short
visible label and left, top, right, bottom edges. The last two are exclusive.
Use the zero-based control index as the target or one of the two abstention
strings. Keep controls legible and distinct. Only task text and rendered
pixels from the case reach the planner. The default Pillow font is intended
for short Latin labels. Keep translated instructions in the task field.
