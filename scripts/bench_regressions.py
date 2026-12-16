"""Check benchmark accounting and deterministic controls without running models.

By default verify the published raw files and rendered page. --suite adds
exact assertions over local JSON reports. No command in a report is run.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

if __package__:
    from . import bench_report
else:
    import bench_report

ROOT = Path(__file__).resolve().parents[1]
CLOCKS = ("endpoint_ms", "feedback_ms", "pointer_ms", "action_ms", "answer_ms", "done_ms")


def unique(items):
    obj = {}
    for key, val in items:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = val
    return obj


def finite(raw):
    v = float(raw)
    if not math.isfinite(v):
        raise ValueError("non-finite measurement")
    return v


def read(path):
    return json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=unique, parse_constant=finite, parse_float=finite
    )


def require(condition, why):
    if not condition:
        raise ValueError(why)


def raw(data):
    """A recorded task failure is data. A dropped trial is a broken report."""
    args = data["args"]
    expected = args["runs"]
    require(type(expected) is int and expected > 0, "invalid run count")
    require(isinstance(data["results"], dict) and data["results"], "no scenarios")
    endpoint = args.get("replay", False)
    require(type(endpoint) is bool, "invalid replay flag")
    if not endpoint and args.get("scenario", "all") != "all":
        require(set(data["results"]) == {args["scenario"]}, "unexpected scenario")
    observed = failed = 0
    for name, trials in data["results"].items():
        require(isinstance(trials, list) and len(trials) == expected, f"{name}: planned count mismatch")
        indices = set()
        for n, r in enumerate(trials, 1):
            where = f"{name} trial {n}"
            for clock in CLOCKS:
                v = r.get(clock)
                require(v is None or (type(v) in (int, float) and math.isfinite(v)), f"{where}: invalid {clock}")
            if endpoint:
                require(type(r["cut_off"]) is bool and type(r["no_end"]) is bool, f"{where}: invalid outcome")
                require((r["endpoint_ms"] is None) == r["no_end"], f"{where}: endpoint missingness")
                require(not (r["cut_off"] and r["no_end"]), f"{where}: conflicting endpoint outcomes")
                failed += r["cut_off"] or r["no_end"]
            else:
                require(
                    type(r["run"]) is int and 1 <= r["run"] <= expected and r["run"] not in indices,
                    f"{where}: duplicate or invalid run",
                )
                indices.add(r["run"])
                require(type(r["ok"]) is bool, f"{where}: missing task outcome")
                require("action_ms" in r and "feedback_ms" in r, f"{where}: omitted clock")
                failed += not r["ok"]
            observed += 1
    return dict(samples=observed, recorded_failures=failed)


def check_values(doc, values):
    """Keys and list indices only, with type-sensitive equality. No expressions."""
    require(isinstance(values, list) and values, "empty assertions")
    for n, rule in enumerate(values, 1):
        require(set(rule) in ({"path", "equals"}, {"path", "length"}), f"invalid assertion {n}")
        require(isinstance(rule["path"], list), f"invalid path {n}")
        v = doc
        for key in rule["path"]:
            if isinstance(v, dict) and isinstance(key, str) and key in v:
                v = v[key]
            elif isinstance(v, list) and type(key) is int and 0 <= key < len(v):
                v = v[key]
            else:
                raise ValueError(f"assertion {n}: absent field or index")
        if "length" in rule:
            require(
                isinstance(v, (dict, list)) and type(rule["length"]) is int and len(v) == rule["length"],
                f"assertion {n}: unexpected length",
            )
        else:
            require(
                json.dumps(v, sort_keys=True, allow_nan=False)
                == json.dumps(rule["equals"], sort_keys=True, allow_nan=False),
                f"assertion {n}: unexpected value",
            )


def local_checks(path):
    spec = read(path)
    require(set(spec) == {"checks"} and isinstance(spec["checks"], list) and spec["checks"], "invalid suite")
    seen = set()
    rows = []
    root = path.parent.resolve()
    for test in spec["checks"]:
        name = test["id"]
        require(
            set(test) == {"id", "file", "values"} and isinstance(name, str) and name and name not in seen,
            "invalid or duplicate control",
        )
        seen.add(name)
        target = (root / test["file"]).resolve()
        require(target.is_relative_to(root) and target.suffix == ".json", "report outside suite")
        try:
            check_values(read(target), test["values"])
            rows.append(dict(id=name, passed=True))
        except OSError:
            rows.append(dict(id=name, passed=False, reason="report unavailable"))
        except ValueError as exc:
            rows.append(dict(id=name, passed=False, reason=str(exc)))
    return rows


def published(root):
    runs = root / "benchmarks"
    files = sorted(runs.glob("*.json"))
    expected = {s.run for section in bench_report.SECTIONS for s in section.steps}
    require({p.stem for p in files} == expected and files, "missing or unlisted run files")
    rows = []
    for path in files:
        try:
            counts = raw(read(path))
            rows.append(dict(id=path.stem, passed=True, **counts))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            rows.append(dict(id=path.stem, passed=False, reason=str(exc)))
    if all(r["passed"] for r in rows):
        same = bench_report.render(runs) == (root / "BENCHMARKS.md").read_text(encoding="utf-8")
        rows.append(dict(id="published-page", passed=same))
    return rows


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--suite", type=Path, help="additional local result assertions")
    args = p.parse_args(argv)
    try:
        checks = published(ROOT)
        if args.suite:
            checks += local_checks(args.suite)
        require(len({r["id"] for r in checks}) == len(checks), "duplicate check name")
    except (KeyError, TypeError, ValueError, AttributeError, OSError, OverflowError, RecursionError):
        p.error("cannot read report set or invalid regression suite")
    passed = sum(r["passed"] for r in checks)
    print(json.dumps(dict(schema="benchmark-regression-v1", passed=passed, total=len(checks), checks=checks), indent=2))
    return int(passed != len(checks))


if __name__ == "__main__":
    raise SystemExit(main())
