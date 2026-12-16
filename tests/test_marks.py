"""Set-of-Mark numbered frame annotations: config, prompt, session and bench.

Offline only: synthetic frames, FakeProvider/FakeDecider/scripted providers, no OS input.
"""

import asyncio
import base64
import json

import pytest
from PIL import Image, ImageDraw

from freefall.bench_marks import DEFAULT_CASES, MarksCase, evaluate_marks, load_cases
from freefall.brain.prompt import build_context, system_prompt
from freefall.cli import _config_from_args, build_parser, main
from freefall.config import Config, load_config
from freefall.providers.fake import FakeProvider
from freefall.server import Hub
from freefall.server.session import Session
from freefall.types import Frame

from test_elements import FIELD, RESULT, SEARCH, SEND, payload
from test_server import frame, send, until
from ws_test_server import socket_dir, ws_connection


# ------------------------------------------------------------------ config
def test_marks_config_default_toml_env_and_validation(tmp_path, monkeypatch):
    assert Config().marks is False
    path = tmp_path / "freefall.toml"
    path.write_text("marks = true\n", encoding="utf-8")
    assert load_config(path).marks is True
    path.write_text('marks = "yes"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="marks"):
        load_config(path)
    path.write_text("", encoding="utf-8")
    monkeypatch.setenv("FREEFALL_MARKS", "1")
    assert load_config(path).marks is True
    monkeypatch.setenv("FREEFALL_MARKS", "0")
    assert load_config(path).marks is False


def test_marks_cli_flag_is_only_on_serve(tmp_path):
    parser = build_parser()
    assert not hasattr(parser.parse_args(["run", "--text", "x"]), "marks")
    with pytest.raises(SystemExit):
        parser.parse_args(["run", "--text", "x", "--marks"])
    assert parser.parse_args(["serve"]).marks is None
    assert parser.parse_args(["serve", "--marks"]).marks is True
    path = tmp_path / "freefall.toml"
    path.write_text("marks = true\n", encoding="utf-8")
    cfg = _config_from_args(parser.parse_args(["run", "--config", str(path), "--text", "x"]))
    assert cfg.marks is True
    cfg = _config_from_args(parser.parse_args(["serve", "--config", str(path)]))
    assert cfg.marks is True


# ------------------------------------------------------------------ prompt
def test_prompt_mentions_numbered_tags_only_when_marks_are_on():
    off = system_prompt(elements=True)
    on = system_prompt(elements=True, marks=True)
    assert "numbered tags" not in off.lower()
    assert "numbered tags" in on.lower()
    assert "numbered tags" not in system_prompt(guide=True, elements=True).lower()
    assert "numbered tags" in system_prompt(guide=True, elements=True, marks=True).lower()

    f = Frame(jpeg=b"", width=128, height=96, t=0.0)
    common = dict(
        task="x",
        frame=f,
        turn=1,
        max_turns=2,
        held="none",
        confirmed=[],
        feedback=[],
        elements=['#1 button "Search" @20,20'],
    )
    ctx_off = build_context(**common)
    ctx_on = build_context(**common, marks=True)
    assert "numbered tags" not in ctx_off.lower()
    assert "numbered tags" in ctx_on.lower()


# ------------------------------------------------------------------ protocol/session
async def until_event(ws, kind, **fields):
    async with asyncio.timeout(3):
        while True:
            event = json.loads(await ws.recv())
            assert event["session"] and event["id"] and event["ts"] >= 0
            if event["type"] == kind and fields.items() <= event["data"].items():
                return event


def test_frame_meta_marks_and_marks_table_are_validated_and_gated_by_config():
    async def run(marks, meta):
        s = Session(Config(provider="fake", decider="fake", marks=marks))
        try:
            s.media(frame())
            for bad in (
                {"seq": 17, "marks": "yes"},
                {"seq": 17, "marks_table": 7},
                {"seq": 17, "marks": True, "marks_table": None},
            ):
                with pytest.raises(ValueError):
                    await s.receive(json.dumps({"type": "media.frame.meta", "data": bad}))
            await s.receive(json.dumps({"type": "media.frame.meta", "data": meta}))
            f = s.ring.newest()
            return f.marks, f.marks_table, f.meta.get("marks"), f.meta.get("marks_table")
        finally:
            s.tasks.close()

    wire = {"seq": 17, "marks": True, "marks_table": "t1"}
    assert asyncio.run(run(False, wire)) == (False, None, None, None)
    assert asyncio.run(run(True, wire)) == (True, "t1", True, "t1")
    assert asyncio.run(run(True, {"seq": 17, "marks": True})) == (True, None, True, None)


async def run_marks_session(
    marks: bool,
    planner: FakeProvider,
    *,
    meta_marks_table: str | None = "t1",
    table_id: str = "t1",
    elements: tuple[dict, ...] = (FIELD, SEARCH, SEND, RESULT),
    want_line: str = "press #2",
    want_element: dict | None = None,
) -> dict:
    hub = Hub(Config(provider="fake", decider="fake", stt="fake:search", marks=marks))
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await send(
                ws, "session.create", mode="dry-run", modes=["dry-run", "background", "drive"], target_app="FixtureApp"
            )
            created = await until_event(ws, "session.created", brain="freefall/0.2")
            await until(ws, "computer.label.updated", label="Listening")
            await ws.send(frame())
            meta = dict(seq=17, display=7)
            if marks:
                meta["marks"] = True
                if meta_marks_table is not None:
                    meta["marks_table"] = meta_marks_table
            await send(ws, "media.frame.meta", **meta)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            await send(ws, "ax.elements", **payload(*elements, table=table_id))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="press search")
            cmds = []
            for _ in range(2):
                c = (await until(ws, "computer.commands"))["cmds"][0]
                cmds.append(c)
                await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)])
            await until(ws, "task.updated", state="done")
            assert cmds[0]["line"] == want_line
            assert cmds[0]["element"] == (want_element or {"table": table_id, "n": 2})
            assert cmds[1]["line"].startswith("done")
            assert planner.calls
            return {
                "created": created["data"],
                "system": planner.calls[0]["messages"][0].content,
                "context": planner.calls[0]["messages"][1].content,
                "element": cmds[0]["element"],
            }


def test_marks_on_and_off_resolve_press_n_to_the_same_element(monkeypatch):
    results = {}
    for marks in (False, True):
        planner = FakeProvider(script=['press #2\ndone "ok"\n'])
        monkeypatch.setattr("freefall.server.session.get_provider", lambda *_, p=planner: p)
        results[marks] = asyncio.run(run_marks_session(marks, planner))

    assert results[False]["element"] == results[True]["element"] == {"table": "t1", "n": 2}
    assert "marks" not in results[False]["created"]
    assert results[True]["created"]["marks"] is True
    assert "numbered tags" not in results[False]["system"].lower()
    assert "numbered tags" in results[True]["system"].lower()
    assert '#2 button "Search"' in results[False]["context"]
    assert '#2 button "Search"' in results[True]["context"]
    assert "numbered tags" not in results[False]["context"].lower()
    assert "numbered tags" in results[True]["context"].lower()


def test_marks_hint_is_dropped_when_table_is_renumbered_or_id_missing(monkeypatch):
    # Frame was tagged from table t1; by the turn the app changed and the
    # brain has renumbered table t2 (ids 1 and 2 swapped). The prompt must not
    # claim the drawn numbers match the list.
    swapped = ({**FIELD, "n": 2}, {**SEARCH, "n": 1}, SEND, RESULT)
    planner = FakeProvider(script=['press #1\ndone "ok"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_, p=planner: p)
    renumbered = asyncio.run(
        run_marks_session(
            True,
            planner,
            meta_marks_table="t1",
            table_id="t2",
            elements=swapped,
            want_line="press #1",
            want_element={"table": "t2", "n": 1},
        )
    )
    assert renumbered["created"]["marks"] is True
    assert "numbered tags" not in renumbered["system"].lower()
    assert "numbered tags" not in renumbered["context"].lower()
    assert '#1 button "Search"' in renumbered["context"]

    # Frame marked without a table id: no hint either.
    planner = FakeProvider(script=['press #2\ndone "ok"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_, p=planner: p)
    no_table = asyncio.run(run_marks_session(True, planner, meta_marks_table=None))
    assert "numbered tags" not in no_table["system"].lower()
    assert "numbered tags" not in no_table["context"].lower()


# ------------------------------------------------------------------ bench
class RecordingProvider:
    """Scripted async provider that records every call and streams answers."""

    supports_images = True
    supports_audio_in = False

    def __init__(self, answers: list[str], name: str = "scripted:marks-bench"):
        self.name = name
        self.answers = list(answers)
        self.calls: list[dict] = []

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.calls.append({"messages": messages, "images": list(images)})
        answer = self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]
        for i in range(0, len(answer), 5):
            yield answer[i : i + 5]


def target_center(case: MarksCase) -> tuple[int, int]:
    el = next(e for e in case.elements if e["n"] == case.target_n)
    return el["x"] + el["w"] // 2, el["y"] + el["h"] // 2


def test_bench_marks_runs_provider_twice_per_case_with_real_frames_and_prompts():
    cases = DEFAULT_CASES[:2]
    answers = []
    for case in cases:
        cx, cy = target_center(case)
        answers.append("click 1270 790\n")  # unmarked: misses the target
        if case.target_n == 1:
            answers.append(f"press #{case.target_n}\n")
        else:
            answers.append(f"click {cx} {cy}\n")
    provider = RecordingProvider(answers)
    summary = asyncio.run(evaluate_marks(provider, cases))

    assert len(provider.calls) == 2 * len(cases)
    assert summary.provider == "scripted:marks-bench"
    assert summary.cases == 2
    assert summary.unmarked_correct == 0 and summary.marked_correct == 2
    assert summary.unmarked_accuracy == 0.0 and summary.marked_accuracy == 1.0
    assert "without marks 0/2 (0%)" in summary.format()
    assert "with marks 2/2 (100%)" in summary.format()

    for i, case in enumerate(cases):
        off_call, on_call = provider.calls[2 * i], provider.calls[2 * i + 1]
        off_img, on_img = off_call["images"][0], on_call["images"][0]
        assert len(off_call["images"]) == len(on_call["images"]) == 1
        assert off_img.jpeg.startswith(b"\xff\xd8") and on_img.jpeg.startswith(b"\xff\xd8")
        assert off_img.jpeg != on_img.jpeg  # PIL drew real tags on the marked copy
        assert off_img.width == on_img.width == case.width
        assert off_img.marks is False and off_img.marks_table is None
        assert on_img.marks is True and on_img.marks_table == case.table
        assert "numbered tags" not in off_call["messages"][0].content.lower()
        assert "numbered tags" not in off_call["messages"][1].content.lower()
        assert "numbered tags" in on_call["messages"][0].content.lower()
        assert "numbered tags" in on_call["messages"][1].content.lower()

    assert [row["prompt_has_marks"] for row in summary.details] == [False, True, False, True]
    assert [row["correct"] for row in summary.details] == [False, True, False, True]
    assert summary.details[0]["pick"] == "click 1270 790"


def test_bench_marks_accuracy_comes_from_provider_replies():
    cases = DEFAULT_CASES[:2]

    def run(answers):
        provider = RecordingProvider(answers)
        return asyncio.run(evaluate_marks(provider, cases)), provider

    wrong = "click 1270 790\n"
    # 0% from both prompts.
    zero, provider = run([wrong] * 4)
    assert (zero.unmarked_correct, zero.marked_correct) == (0, 0)
    assert (zero.unmarked_accuracy, zero.marked_accuracy) == (0.0, 0.0)
    assert len(provider.calls) == 4

    # 50% with marks: one marked case right, the other wrong.
    fifty, _ = run([wrong, f"press #{cases[0].target_n}\n", wrong, wrong])
    assert (fifty.unmarked_correct, fifty.marked_correct) == (0, 1)
    assert (fifty.unmarked_accuracy, fifty.marked_accuracy) == (0.0, 0.5)
    assert "with marks 1/2 (50%)" in fifty.format()

    # 100% from both prompts.
    answers = []
    for case in cases:
        right = f"press #{case.target_n}\n"
        answers.extend([right, right])
    hundred, _ = run(answers)
    assert (hundred.unmarked_correct, hundred.marked_correct) == (2, 2)
    assert (hundred.unmarked_accuracy, hundred.marked_accuracy) == (1.0, 1.0)
    assert "without marks 2/2 (100%)" in hundred.format()
    assert "with marks 2/2 (100%)" in hundred.format()


def test_bench_marks_loads_recorded_cases_from_json_and_jsonl(tmp_path):
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    img = Image.new("RGB", (160, 100), (240, 240, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle((20, 20, 70, 50), fill=(255, 255, 255), outline=(0, 0, 0))
    draw.rectangle((90, 20, 140, 50), fill=(255, 255, 255), outline=(0, 0, 0))
    frame_path = fixtures / "screen.jpg"
    img.save(frame_path, "JPEG", quality=90)
    case_dict = {
        "name": "recorded",
        "task": "Click Open",
        "target_n": 2,
        "width": 160,
        "height": 100,
        "elements": [
            {"n": 1, "role": "AXButton", "title": "Cancel", "x": 20, "y": 20, "w": 50, "h": 30},
            {"n": 2, "role": "AXButton", "title": "Open", "x": 90, "y": 20, "w": 50, "h": 30},
        ],
        "frame": "screen.jpg",
    }
    (fixtures / "cases.jsonl").write_text(json.dumps(case_dict) + "\n", encoding="utf-8")
    inline = dict(case_dict, name="inline", frame=None)
    inline.pop("frame")
    inline["frame_b64"] = base64.b64encode(frame_path.read_bytes()).decode("ascii")
    (fixtures / "more.json").write_text(json.dumps({"cases": [inline]}), encoding="utf-8")

    cases = load_cases(fixtures)
    assert [c.name for c in cases] == ["recorded", "inline"]
    assert cases[0].jpeg == frame_path.read_bytes()

    provider = RecordingProvider(["click 5 5\n", "press #2\n", "click 5 5\n", "click 115 35\n"])
    summary = asyncio.run(evaluate_marks(provider, cases))
    assert (summary.unmarked_correct, summary.marked_correct) == (0, 2)
    off_img = provider.calls[0]["images"][0]
    on_img = provider.calls[1]["images"][0]
    assert off_img.jpeg == frame_path.read_bytes()  # recorded bytes untouched without marks
    assert on_img.jpeg != off_img.jpeg  # tags drawn on a copy of the recorded frame
    assert on_img.marks is True and on_img.marks_table == "t1"

    with pytest.raises(ValueError):
        load_cases(tmp_path / "missing")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_cases(bad)


def test_cli_bench_marks_uses_the_provider_flag_and_real_results(tmp_path, monkeypatch, capsys):
    specs = []

    def fake_get_provider(spec, cfg):
        specs.append(spec)
        # Always misses, with a real parsed coordinate click: 0% both ways.
        return RecordingProvider(["click 1270 790\n"] * 8, name=f"provider-for-{spec}")

    monkeypatch.setattr("freefall.providers.get_provider", fake_get_provider)
    assert main(["bench", "marks", "--provider", "fake:custom"]) == 0
    out = capsys.readouterr().out
    assert specs == ["fake:custom"]
    assert "provider-for-fake:custom" in out
    assert "without marks 0/4 (0%)" in out and "with marks 0/4 (0%)" in out

    case_path = tmp_path / "one.jsonl"
    case = {
        "name": "one",
        "task": "Click Search",
        "target_n": 2,
        "width": 1280,
        "height": 800,
        "elements": DEFAULT_CASES[0].elements,
    }
    case_path.write_text(json.dumps(case) + "\n", encoding="utf-8")

    def fake_get_provider_cases(spec, cfg):
        specs.append(spec)
        return RecordingProvider(["press #2\n", "press #2\n"], name="provider-two")

    monkeypatch.setattr("freefall.providers.get_provider", fake_get_provider_cases)
    assert main(["bench", "marks", "--provider", "fake:two", "--cases", str(case_path)]) == 0
    out = capsys.readouterr().out
    assert specs == ["fake:custom", "fake:two"]
    assert "provider-two" in out
    assert "without marks 1/1 (100%)" in out and "with marks 1/1 (100%)" in out

    monkeypatch.setattr(
        "freefall.providers.get_provider",
        lambda spec, cfg: (_ for _ in ()).throw(ValueError("unknown provider vendor")),
    )
    assert main(["bench", "marks", "--provider", "nope:x"]) == 2
    assert "provider unavailable" in capsys.readouterr().err
