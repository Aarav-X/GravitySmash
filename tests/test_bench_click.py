"""No desktop or provider credentials are needed to exercise the click benchmark."""

import asyncio
import json
from dataclasses import replace

import pytest

from freefall.providers.fake import FakeProvider
from scripts import bench_click as bench


@pytest.fixture(scope="module")
def cases():
    return bench.load_cases(bench.SMOKE)


def score(case, text, *, chunk=7, grid=False):
    p = FakeProvider(script=text, chunk=chunk)
    if grid:
        p.coordinate_space = "norm1000"
    return asyncio.run(bench.measure(p, bench.render(case), case, 1))


def test_matched_inputs_and_fixed_pointer_control(monkeypatch, capsys):
    monkeypatch.setattr(bench, "get_provider", lambda *a: pytest.fail("network provider"))
    assert bench.main(["--provider", "fake:scripted", "--provider", "fake:fixed", "--runs", "2"]) == 1
    data = json.loads(capsys.readouterr().out)
    best, fixed = data["summary"].values()
    assert (best["passed"], best["positives"], best["first_hits"]) == (24, 16, 16)
    assert fixed["first_hits"] == 2 and fixed["negative_clicks"] == 8
    assert len(fixed["failures"]) == 22
    assert len(data["trials"]) == 48
    for a, b in zip(data["trials"][::2], data["trials"][1::2]):
        assert a["provider"] != b["provider"]
        for key in ("frame_sha256", "case_id", "repeat"):
            assert a[key] == b[key]
    assert data["trials"][0]["provider"] != data["trials"][2]["provider"]


def test_answer_is_not_in_the_jpeg_or_prompt(cases):
    case = cases[0]
    frame = bench.render(case)
    assert bench.render(dict(case, target=0)).jpeg == frame.jpeg

    class Spy(FakeProvider):
        async def stream(self, messages, *, images, **kw):
            assert images == [replace(frame)]
            assert messages[-1].content == case["task"]
            assert "668" not in repr(messages) and not images[0].meta
            yield "click 700 145"

    assert asyncio.run(bench.measure(Spy(), frame, case, 1))["status"] == "passed"


@pytest.mark.parametrize("chunk", [1, 4, 256])
@pytest.mark.parametrize("ending", ["", "\n"])
def test_chunk_boundaries_and_clean_eof(cases, chunk, ending):
    r = score(cases[0], "move 2 3\nwait 1\nclick 668 120" + ending, chunk=chunk)
    assert r["status"] == "passed" and r["first_action"] == "click"
    assert 0 <= r["first_output_ms"] <= r["first_action_ms"] == r["first_click_ms"] == r["first_hit_ms"]


@pytest.mark.parametrize(
    "line,status",
    [
        ("click 799 167", "passed"),
        ("click 800 167", "miss"),
        ("click 799 168", "miss"),
        ("click 700 144 right", "miss"),
        ("click 700 144 x2", "miss"),
        ("click 872 120", "invalid"),
        ('type "secret"\nclick 734 144', "miss"),
        ("click 2\nclick 734 144", "invalid"),
        ("click 2 2\nclick 734 144", "miss"),
        ("double 734 144", "miss"),
    ],
)
def test_first_action_is_binding(cases, line, status):
    r = score(cases[0], line)
    assert r["status"] == status and r["first_correct"] == (status == "passed")
    assert "secret" not in json.dumps(r)
    if "\n" in line:
        assert r["first_hit_ms"] is not None


def test_grid_conversion_happens_once(cases):
    r = score(cases[0], "click 840 250", grid=True)
    assert r["point_model"] == [840, 250] and r["point_px"] == [732, 144] and r["first_correct"]
    assert score(cases[0], "click 732 144")["point_px"] == [732, 144]


@pytest.mark.parametrize(
    "i,line,status",
    [
        (8, 'say "TARGET_ABSENT"', "passed"),
        (8, 'say "NEEDS_CLARIFICATION"', "miss"),
        (10, 'say "NEEDS_CLARIFICATION"', "passed"),
        (10, 'say "NEEDS_CLARIFICATION"\nclick 1 1', "miss"),
        (11, 'done "ok"', "miss"),
        (11, "  ", "empty"),
    ],
)
def test_negative_requires_explicit_abstention(cases, i, line, status):
    assert score(cases[i], line)["status"] == status


@pytest.mark.parametrize("failure,status", [(TimeoutError, "timeout"), (RuntimeError, "provider_error")])
def test_broken_stream_never_flushes_its_tail(cases, failure, status):
    class Broken(FakeProvider):
        async def stream(self, *args, **kwargs):
            yield "click 734 144"
            raise failure("private data")

    case = cases[0]
    r = asyncio.run(bench.measure(Broken(), bench.render(case), case, 1))
    assert r["status"] == status and r["first_action_ms"] is None
    assert "private data" not in str(r)
    assert bench.summary([r])["positives"] == 1 and bench.summary([r])["p95_ms"] is None


def test_timeout_after_hit_does_not_pass_the_trial(cases):
    class Stalled(FakeProvider):
        async def stream(self, *args, **kwargs):
            yield "click 734 144\n"
            await asyncio.Event().wait()

    row = asyncio.run(bench.measure(Stalled(), bench.render(cases[0]), cases[0], 0.05))
    assert row["status"] == "timeout" and row["first_correct"]


def test_unsupported_images_are_not_silently_dropped(cases):
    p = FakeProvider()
    p.supports_images = False
    r = asyncio.run(bench.measure(p, bench.render(cases[0]), cases[0], 1))
    assert not p.calls and r["status"] == "unsupported"


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--max-requests", "12"],
        ["--allow-models", "--max-requests", "11"],
        ["--allow-models", "--max-requests", "12", "--timeout", "nan"],
        ["--allow-models", "--max-requests", "12", "--warmup"],
    ],
)
def test_request_budget_before_provider_setup(monkeypatch, args):
    monkeypatch.setattr(bench, "get_provider", lambda *a: pytest.fail("provider built before approval"))
    with pytest.raises(SystemExit) as e:
        bench.main(["--provider", "openai-compatible:test", *args])
    assert e.value.code == 2


def test_model_path_with_mocked_adapter(monkeypatch, capsys):
    p = FakeProvider(script="click 734 144")
    monkeypatch.setattr(bench, "get_provider", lambda spec, cfg: p)
    monkeypatch.setattr(bench, "load_config", lambda: None)
    assert bench.main(["--provider", "openai-compatible:test", "--allow-models", "--max-requests", "12"]) == 1
    d = json.loads(capsys.readouterr().out)
    assert len(p.calls) == 12 and all(c["images"] == 1 for c in p.calls)
    assert not any(r["scripted"] for r in d["trials"])


@pytest.mark.parametrize(
    "patch", [dict(size=[0, 1]), dict(target=True), dict(target=99), dict(controls=[["button", "x", -1, 0, 2, 2]])]
)
def test_invalid_cases_fail_before_contact(tmp_path, cases, patch):
    path = tmp_path / "cases.json"
    path.write_text(json.dumps([dict(cases[0], **patch)]), encoding="utf-8")
    with pytest.raises(ValueError):
        bench.load_cases(path)


def test_warmup_is_budgeted_and_not_in_scored_rows(monkeypatch, capsys):
    p = FakeProvider(script="click 734 144")
    monkeypatch.setattr(bench, "get_provider", lambda spec, cfg: p)
    monkeypatch.setattr(bench, "load_config", lambda: None)
    assert bench.main(["--provider", "ollama:example", "--allow-models", "--warmup", "--max-requests", "13"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert len(p.calls) == 13 and len(result["trials"]) == 12
    assert all(row["repeat"] == 1 for row in result["trials"])


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_positioned_retries_are_counted_once(cases, seed):
    model = FakeProvider(script="click 734 144\n", chunk=3, unreliable_seed=seed, restart_after=3)
    r = asyncio.run(bench.measure(model, bench.render(cases[0]), cases[0], 1))
    assert r["status"] == "passed" and r["actions"] == 1 and r["first_correct"]


@pytest.mark.parametrize("offset,status", [(25, "incomplete"), (0, "diverged")])
def test_lost_and_conflicting_chunks_do_not_flush(cases, offset, status):
    from freefall.providers.base import Delta

    class Conflict(FakeProvider):
        async def stream(self, *args, **kwargs):
            yield Delta("click 734 144", 0)
            yield Delta("garbage\n", offset)

    r = asyncio.run(bench.measure(Conflict(), bench.render(cases[0]), cases[0], 1))
    assert r["status"] == status and r["first_hit_ms"] is None
