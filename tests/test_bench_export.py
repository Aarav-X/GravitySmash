import json
import hashlib
from dataclasses import asdict
from pathlib import Path

import pytest

from freefall.bench_live import RunResult, summary
from scripts import bench_export as bench


def sample():
    return {
        "args": {"runs": 2, "seed": 1},
        "results": {
            "search": [
                {"run": 1, "ok": True, "action_ms": 200, "acted": ["type fixture"]},
                {"run": 2, "ok": False, "action_ms": 100, "state": "failure"},
            ]
        },
    }


@pytest.mark.parametrize("place", ["metadata", "action", "state", "filename"])
@pytest.mark.parametrize("kind", ["credential", "mail", "home", "typed", "title", "url", "jpeg", "audio"])
def test_only_derived_fields_leave_the_fixture(tmp_path, kind, place):
    marker = "DO_NOT_COPY_" + kind
    doc = sample()
    if place == "metadata":
        doc["machine"] = marker
    if place == "action":
        doc["results"]["search"][0]["acted"] = [{"nested": marker}]
    if place == "state":
        doc["results"]["search"][1]["state"] = marker
    source = tmp_path / (marker if place == "filename" else "data")
    raw = json.dumps(doc)
    source.write_text(raw)
    out = tmp_path / "public.json"
    bench.export(source, out)
    assert source.read_text() == raw
    assert marker not in out.read_text()
    assert json.loads(out.read_text()) == bench.summary(sample())


def test_all_committed_suites_and_optional_synthetic_reproduction():
    paths = list((Path(__file__).resolve().parents[1] / "benchmarks").glob("*.json"))
    assert paths
    for path in paths:
        doc = json.loads(path.read_text(encoding="utf-8"))
        clean = bench.summary(doc)
        assert clean["summary"]["attempted"] == sum(len(r) for r in doc["results"].values())
        assert clean["summary_sha256"] == hashlib.sha256(bench.encoded(clean["summary"])).hexdigest()
    r = bench.summary(sample(), True)["summary"]
    assert r["failed_fixture_runs"] == [["search", 2]]
    assert r["timed_successes"] == 1 and r["median_ms"] == 200


def test_live_drops_free_text_and_handles_guards():
    r = RunResult("planner", 1, notes=["placeholder note"], actions=["placeholder command"])
    doc = {"summary": summary([r]), "runs": [asdict(r)]}
    assert "placeholder" not in json.dumps(bench.summary(doc))
    with pytest.raises(ValueError):
        bench.summary(doc, True)
    doc["runs"][0]["guard_tripped"] = "blocked"
    with pytest.raises(ValueError):
        bench.summary(doc)


def test_click_summaries_do_not_copy_provider_or_case_names():
    doc = {
        "schema": "click-v1",
        "summary": {"private": {"trials": 1}},
        "trials": [{"case_id": "private", "provider": "private", "repeat": 1, "status": "timeout"}],
    }
    result = bench.summary(doc)
    assert "private" not in json.dumps(result) and result["summary"]["failed"] == 1


@pytest.mark.parametrize("field,value", [("action_ms", float("nan")), ("ok", "yes"), ("run", 2), ("unknown", 42)])
def test_invalid_rows_are_not_shared(field, value):
    d = sample()
    d["results"]["search"][0][field] = value
    with pytest.raises(ValueError):
        bench.summary(d)


def test_no_overwrite_or_partial_export(tmp_path, monkeypatch):
    path = tmp_path / "raw"
    path.write_text(json.dumps(sample()))
    out = tmp_path / "summary"
    out.write_text("preserve")
    with pytest.raises(FileExistsError):
        bench.export(path, out)
    assert out.read_text() == "preserve"

    def failed(*a):
        raise OSError

    monkeypatch.setattr(bench.os, "link", failed)
    with pytest.raises(OSError):
        bench.export(path, tmp_path / "new")
    assert {p.name for p in tmp_path.iterdir()} == {"raw", "summary"}


def test_one_file_only_no_unknown_fields_or_duplicate_keys(tmp_path, capsys):
    src = tmp_path / "private-name"
    src.write_text('{"results":{},"results":{}}')
    out = tmp_path / "clean"
    for path in (src, tmp_path):
        with pytest.raises(SystemExit):
            bench.main([str(path), "--out", str(out)])
    assert "private-name" not in capsys.readouterr().err
    assert not out.exists()


def test_match_synthetic_failure_without_copying_the_original(tmp_path, capsys):
    source = tmp_path / "report.json"
    dest = tmp_path / "public.json"
    data = sample()
    source.write_text(json.dumps(data))
    assert bench.main([str(source), "--fixture-ids", "--out", str(dest)]) == 0
    assert hashlib.sha256(dest.read_bytes()).hexdigest() in capsys.readouterr().out
    card = json.loads(dest.read_bytes())
    assert card["summary"]["reproduction"] == "synthetic_fixture_ids"
    assert card["summary"]["failed_fixture_runs"] == [["search", 2]]
    check = [str(source), "--fixture-ids", "--match", card["summary_sha256"]]
    assert bench.main(check) == 0
    data["args"]["seed"] += 1
    source.write_text(json.dumps(data))
    assert bench.main(check) == 1
    assert set(tmp_path.iterdir()) == {source, dest}
    assert "report.json" not in capsys.readouterr().out


def test_aggregate_cannot_be_mistaken_for_a_fixture_reference(tmp_path):
    src = tmp_path / "input"
    src.write_text(json.dumps(sample()))
    card = bench.derive(src)
    assert card["summary"]["reproduction"] == "aggregate_only"
    assert "failed_fixture_runs" not in card["summary"]
    assert bench.main([str(src), "--fixture-ids", "--match", card["summary_sha256"]]) == 1
    with pytest.raises(SystemExit):
        bench.main([str(src), "--match", "not-a-digest"])


@pytest.mark.parametrize("invalid", ["NaN", "Infinity", "-Infinity", "1e500"])
def test_rejects_nonfinite_numbers_even_in_omitted_fields(tmp_path, invalid):
    src = tmp_path / "input"
    src.write_text(json.dumps(sample()).replace('"failure"', invalid))
    with pytest.raises(ValueError):
        bench.derive(src)
