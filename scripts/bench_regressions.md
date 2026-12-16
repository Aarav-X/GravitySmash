# Offline benchmark regression checks

Run from a checkout with the Freefall development environment active.

```sh
python scripts/bench_regressions.py
python scripts/bench_regressions.py --suite local/controls.json
python -m pytest tests/test_bench_regressions.py
```

The default checks the set of published raw files against the sections in
the report, the planned count within each recorded scenario, run IDs,
timing values, success flags, endpoint outcomes and a fresh rendering of
BENCHMARKS.md. It does not execute the printed reproduction commands.

A failed task is useful data. It increments recorded_failures without
failing the integrity check. Removing that row, duplicating a run, losing
a required field or recording a non-finite time does fail the check.
A null clock and a zero observation are different. Existing timing
conventions are preserved. No local wall clock or live model determines
whether a regression passes.

## Add deterministic expectations

A local suite file can reference JSON reports beneath its directory.
For example, with a report containing a summary and a list of trials:

```json
{
  "checks": [
    {
      "id": "fixed-pointer-control",
      "file": "reports/control.json",
      "values": [
        {"path": ["trials"], "length": 12},
        {"path": ["summary", "passed"], "equals": 1},
        {"path": ["trials", 0, "first_correct"], "equals": false}
      ]
    }
  ]
}
```

A path contains object keys or zero-based array indices. Use an empty
path to check the whole document. Length checks accept lists and objects.
Equality distinguishes booleans from numbers. Give every check a unique
ID. There are no command strings, imports or expressions in a suite.
Keep the expected values independent of the outputs being checked. Prefer
fixed fixture counts and reason codes to hardware-dependent times. Record
the case and seed needed to reproduce each failure in its check ID.

Exit 0 means every check passed. Exit 1 identifies failed checks and, where
possible, their assertion or trial index. Exit 2 indicates invalid suite
configuration or missing published inputs. No GitHub workflow changes are
needed. The offline pytest suite already runs the accounting tests.
