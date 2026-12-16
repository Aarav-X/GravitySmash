"""Exercise the accounting checks without invoking a model or running any command."""

import json

import pytest

from scripts import bench_regressions as bench


def sample():
    return dict(
        args=dict(runs=2, scenario="click"),
        results={
            "click": [
                dict(run=1, ok=False, feedback_ms=None, action_ms=None),
                dict(run=2, ok=True, feedback_ms=6, action_ms=12),
            ]
        },
    )


def test_current_raw_reports_and_page_reconcile():
    checks = bench.published(bench.ROOT)
    assert checks and all(row["passed"] for row in checks)
    assert checks[-1]["id"] == "published-page"


def test_failed_trial_is_valid_data_but_a_missing_trial_is_not():
    data = sample()
    assert bench.raw(data) == dict(samples=2, recorded_failures=1)
    data["results"]["click"].reverse()
    assert bench.raw(data)["recorded_failures"] == 1
    data["results"]["click"].pop()
    with pytest.raises(ValueError, match="planned count"):
        bench.raw(data)


@pytest.mark.parametrize(
    "key,value", [("run", 1), ("run", 0), ("ok", 1), ("action_ms", True), ("feedback_ms", float("nan"))]
)
def test_bad_measurement_identifies_the_trial(key, value):
    data = sample()
    data["results"]["click"][1][key] = value
    with pytest.raises(ValueError, match="click trial 2"):
        bench.raw(data)


def test_endpoint_without_speech_end_remains_visible():
    data = dict(args=dict(replay=True, runs=1), results={"voice": [dict(no_end=True, cut_off=False, endpoint_ms=None)]})
    assert bench.raw(data)["recorded_failures"] == 1
    data["results"]["voice"][0]["endpoint_ms"] = 0
    with pytest.raises(ValueError, match="missingness"):
        bench.raw(data)


def test_control_values_are_typed_and_fail_independently(tmp_path):
    path = tmp_path / "suite.json"
    expected = [dict(path=["data"], length=2), dict(path=["data", 0, "ok"], equals=True)]
    tests = [
        dict(id="a", file="observed.json", values=expected),
        dict(id="b", file="unavailable.json", values=expected),
    ]
    path.write_text(json.dumps({"checks": tests}))
    result = tmp_path / "observed.json"
    result.write_text(json.dumps(dict(data=[dict(ok=True), None])))
    assert [r["passed"] for r in bench.local_checks(path)] == [True, False]
    result.write_text(json.dumps(dict(data=[dict(ok=1), None])))
    checks = bench.local_checks(path)
    assert not checks[0]["passed"] and "assertion 2" in checks[0]["reason"]


@pytest.mark.parametrize("bad", ["../outside.json", "run.txt", "/absolute/path.json"])
def test_suite_cannot_escape_its_directory(tmp_path, bad):
    spec = tmp_path / "test.json"
    spec.write_text(json.dumps({"checks": [dict(id="a", file=bad, values=[dict(path=[], length=1)])]}))
    with pytest.raises(ValueError):
        bench.local_checks(spec)


@pytest.mark.parametrize("content", ['{"n":1,"n":2}', '{"n":NaN}', '{"n":1e1000}'])
def test_duplicate_keys_and_invalid_numeric_values_fail(tmp_path, content):
    path = tmp_path / "out.json"
    path.write_text(content)
    with pytest.raises(ValueError):
        bench.read(path)


def test_cli_reports_a_failed_extra_check(tmp_path, capsys):
    path = tmp_path / "suite.json"
    path.write_text(json.dumps({"checks": [dict(id="custom", file="absent.json", values=[dict(path=[], length=1)])]}))
    assert bench.main(["--suite", str(path)]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["passed"] + 1 == data["total"]
    assert data["checks"][-1] == dict(id="custom", passed=False, reason="report unavailable")
