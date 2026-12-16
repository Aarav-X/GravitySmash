import json
from copy import deepcopy

import pytest

from scripts import bench_compare as cmp


def clicks(n=5):
    return dict(
        schema="click-v1",
        summary={"p": {"trials": n}},
        runs=1,
        suite_sha256="s",
        seed=1,
        timeout_s=10,
        warmup=False,
        prompt_sha256="p",
        trials=[
            dict(
                case_id=f"c{i}",
                family=f"f{i}",
                repeat=1,
                first_hit_ms=100 + i,
                first_correct=True,
                provider="p",
                frame_sha256=f"h{i}",
                intent="click",
                status="passed",
                space="pixels",
                scripted=True,
            )
            for i in range(n)
        ],
    )


def live(times):
    return dict(
        summary=[dict(mode="planner", client="headless", runs=len(times))],
        runs=[
            dict(mode="planner", client="headless", run=i + 1, ok=True, end_to_first_ms=t) for i, t in enumerate(times)
        ],
    )


def paired(a, b, clock=None):
    return cmp.compare(cmp.normalize(a, metric=clock), cmp.normalize(b, metric=clock))


def test_failures_and_paired_latency_use_different_denominators():
    a, b = clicks(), clicks()
    b["trials"][1].update(status="timeout", first_correct=False, first_hit_ms=None)
    b["trials"][2]["first_hit_ms"] = 1
    b["trials"].reverse()
    d = paired(a, b)
    assert d["right"]["passed"] == 4 and d["right"]["n"] == 5
    assert d["right"]["failures"] == {"timeout": 1}
    assert d["regressions"] == [("c1", 1)] and d["delta_pp"] == -20
    assert d["paired_times"] == 4 and d["median_delta_ms"] == 0
    assert d["delta_pp_ci95"] is None


def test_missing_failure_is_not_an_improvement():
    a, b = clicks(), clicks()
    b["trials"].pop()
    d = paired(a, b)
    assert d["left_only"] == [("c4", 1)]
    assert "missing planned rows" in d["warnings"]
    assert "delta_pp" not in d and "median_delta_ms" not in d


def test_duplicates_and_invalid_latency_are_errors():
    d = clicks()
    d["trials"].append(deepcopy(d["trials"][0]))
    with pytest.raises(ValueError, match="duplicate"):
        cmp.normalize(d)
    d = clicks()
    d["trials"][0]["first_hit_ms"] = float("nan")
    with pytest.raises(ValueError, match="latency"):
        cmp.normalize(d)


@pytest.mark.parametrize("field", ["seed", "timeout_s", "warmup", "suite_sha256", "prompt_sha256"])
def test_different_conditions_prevent_comparison(field):
    a, b = clicks(), clicks()
    b[field] = "changed"
    assert "delta_pp" not in paired(a, b)


@pytest.mark.parametrize("field,value", [("space", "norm1000"), ("frame_sha256", "other"), ("scripted", False)])
def test_different_input_is_detected(field, value):
    a, b = clicks(), clicks()
    b["trials"][0][field] = value
    assert "delta_pp" not in paired(a, b)


def test_reproducible_family_bootstrap():
    a, b = clicks(30), clicks(30)
    for row in b["trials"][:10]:
        row.update(status="miss", first_correct=False, first_hit_ms=None)
    d = paired(a, b)
    assert d["delta_pp_ci95"][0] < d["delta_pp"] < d["delta_pp_ci95"][1]
    b["trials"].reverse()
    assert paired(a, b) == d
    for data in (a, b):
        for r in data["trials"]:
            r["family"] = "same"
    assert paired(a, b)["delta_pp_ci95"] is None


def test_live_keeps_negative_and_missing_times_and_reports_linear_p95():
    d = paired(live([100, 200]), live([-10, None]), "end_to_first_ms")
    assert d["left"]["p95_ms"] == 195
    assert d["right"]["timed"] == 1 and d["right"]["p50_ms"] == -10
    assert d["median_delta_ms"] == -110 and d["warnings"]


def test_incompatible_clocks_and_endpoint_only_data():
    with pytest.raises(ValueError, match="different benchmark"):
        paired(live([10]), clicks())
    with pytest.raises(ValueError, match="endpoint-only"):
        cmp.normalize(dict(results={}, args={"replay": True}))


def test_offline_report_and_machine_readable_diff(tmp_path, capsys):
    d = dict(
        machine="fixture",
        args=dict(label="run", runs=2, seed=1),
        results={
            "click": [
                dict(run=1, state="done", ok=True, action_ms=20),
                dict(run=2, state="timeout", ok=False, action_ms=None),
            ]
        },
    )
    path = tmp_path / "a.json"
    path.write_text(json.dumps(d))
    assert cmp.main([str(path), str(path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["transitions"] == {"both_pass": 1, "both_fail": 1}
    assert cmp.main([str(path), str(path)]) == 0
    assert "1 / 2" in capsys.readouterr().out


def test_multiple_providers_require_an_explicit_selection():
    data = clicks()
    data["summary"]["q"] = {"trials": 5}
    with pytest.raises(ValueError, match="select one"):
        cmp.normalize(data)
    assert len(cmp.normalize(data, "p")[3]) == 5
