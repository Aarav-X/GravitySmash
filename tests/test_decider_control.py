"""Decider-driven control: offer the screen's actions, let the decider choose one."""

import asyncio

import pytest

from freefall.audio import FakeSTT, VoicePipeline
from freefall.brain import Brain, BrainConfig
from freefall.brain.control import (
    COORDINATE_LABEL,
    build_options,
    chosen_option,
    coordinate_from_answers,
    coordinate_questions,
    typing_text,
)
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import Command, parse_line
from freefall.config import ConfigError, load_config
from freefall.decide.base import Answer
from freefall.elements import ElementStore, parse_table
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame
from freefall.act.executor import ExecResult, Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain.control import NoPlanner, clean_writer_text
from freefall.commands import ELEMENT_VERBS

DISPLAY = DisplayGeometry(1, 0, 0, 1512, 982, 2.0)
W, H = 1280, 831
FIELD = dict(n=1, role="AXTextField", placeholder="Search", id="search-field", x=40, y=10, w=600, h=32)
SEARCH = dict(n=2, role="AXButton", title="Search", id="search-button", x=700, y=10, w=80, h=32)
DISABLED = dict(n=3, role="AXButton", title="Later", x=10, y=60, w=60, h=24, enabled=False)
RESULT = dict(n=4, role="AXStaticText", value="No search yet", x=40, y=100, w=300, h=20)


def table(*els, frame_seq=1):
    return parse_table(dict(table="t1", frame_seq=frame_seq, frame=[W, H], elements=[dict(e) for e in els]))


def frame(clock):
    return Frame(b"\xff\xd8jpeg", W, H, clock.now(), display=DISPLAY)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("type hello", "hello"),
        ('type "hello world"', "hello world"),
        ("write see you at 5, ok", "see you at 5, ok"),
        ("type hello into the search box", "hello"),
        ('search for "Jev"', "Jev"),
        ("search for Jev in the browser", "Jev"),
        ("find Jev in Directory", "Jev"),
        ("type a reply to Anna", None),
        ("open Safari", None),
        ("click the Send button", None),
        ("find the cheapest flight to Lisbon", "the cheapest flight to Lisbon"),
        ("", None),
    ],
)
def test_typing_text_extracts_only_explicit_text(text, expected):
    assert typing_text(text) == expected


def test_options_list_elements_text_actions_and_done():
    clock = SessionClock()
    f = frame(clock)
    t = table(FIELD, SEARCH, DISABLED, RESULT)
    opts = build_options(f, t, "search for Jev in the browser", platform="macos")
    labels = [o.label for o in opts]
    assert len(labels) == len(set(labels))
    assert 'type "Jev"' in [o.lines[0] for o in opts if o.lines]
    assert any(o.lines == ('type #1 "Jev"',) for o in opts)
    assert any(o.lines == ("press #2",) for o in opts)
    # Disabled and static text elements are not offered as actions.
    assert not any("#3" in label or "#4" in label for label in labels)
    # Every offered line is a valid command line against this table.
    for o in opts[:-1]:
        if o.kind == "coordinate":
            continue
        for line in o.lines:
            p = parse_line(line, width=W, height=H, elements=t)
            assert isinstance(p, Command), (line, p)
    assert opts[-1].label == "done" and opts[-1].kind == "done"
    assert any(o.lines == ("press return",) for o in opts)
    coordinate = [o for o in opts if o.kind == "coordinate"]
    assert [o.label for o in coordinate] == [COORDINATE_LABEL] and coordinate[0].lines == ()
    assert chosen_option(Answer("next_action", "choice", choice='type "Jev"'), opts).lines == ('type "Jev"',)
    assert chosen_option(Answer("next_action", "choice", choice=COORDINATE_LABEL), opts).kind == "coordinate"
    assert chosen_option(Answer("next_action", "choice", choice="nope"), opts) is None


def _mid(label):
    lo, _, hi = label.split(": ")[1].split(" px")[0].partition("-")
    return (int(lo) + int(hi)) / 2


def test_coordinate_questions_weighted_x_and_y():
    xq, yq = coordinate_questions(1280, 840)
    assert (xq.name, yq.name) == ("coordinate_x", "coordinate_y")
    assert len(xq.options) == 16 and len(yq.options) == 12
    assert len(set(xq.options + yq.options)) == len(xq.options) + len(yq.options)
    x_labels, y_labels = xq.options, yq.options
    probs_x = {label: 0.0 for label in x_labels}
    probs_x[x_labels[2]] = 3.0
    probs_x[x_labels[3]] = 1.0
    probs_y = {label: 0.0 for label in y_labels}
    probs_y[y_labels[4]] = 1.0
    answers = [
        Answer(xq.name, "choice", choice=x_labels[2], probabilities=probs_x),
        Answer(yq.name, "choice", choice=y_labels[4], probabilities=probs_y),
    ]
    expected = (round((3 * _mid(x_labels[2]) + _mid(x_labels[3])) / 4), round(_mid(y_labels[4])))
    assert coordinate_from_answers(answers, 1280, 840) == expected
    # Without probabilities, the chosen band's centre is used.
    chosen = [
        Answer(xq.name, "choice", choice=x_labels[5]),
        Answer(yq.name, "choice", choice=y_labels[6]),
    ]
    assert coordinate_from_answers(chosen, 1280, 840) == (round(_mid(x_labels[5])), round(_mid(y_labels[6])))
    assert coordinate_from_answers(chosen[:1], 1280, 840) is None
    assert coordinate_from_answers([], 1280, 840) is None


def test_text_fields_focus_when_there_is_no_text_to_type():
    clock = SessionClock()
    opts = build_options(frame(clock), table(FIELD, SEARCH), "open the search settings", platform="macos")
    assert any(o.lines == ("focus #1",) for o in opts)
    assert not any(o.lines and o.lines[0].startswith("type #1") for o in opts)


def test_instant_command_is_offered():
    clock = SessionClock()
    opts = build_options(frame(clock), None, "scroll down", platform="macos")
    assert any(o.lines and o.lines[0].startswith("scroll ") for o in opts)
    open_opts = build_options(frame(clock), None, "open Safari", platform="macos")
    assert any(o.lines == ('open "Safari"',) for o in open_opts)


class ScriptedDecider:
    name = "scripted"

    def __init__(self, choices, risk=0.0, done=0.9, coordinates=None, chars=None):
        self.choices = list(choices)
        self.risk = risk
        self.done = done
        self.coordinates = dict(coordinates or {})
        self.chars = list(chars or [])
        self.calls = []

    async def decide(self, questions, *, text="", images=(), state=None):
        self.calls.append(
            {
                "text": text,
                "names": [q.name for q in questions],
                "options": [list(q.options or []) for q in questions],
                "images": len(images),
            }
        )
        out = []
        for q in questions:
            if q.kind == "choice":
                if q.name == "next_action":
                    choice = self.choices.pop(0) if self.choices else "done"
                elif q.name in ("coordinate_x", "coordinate_y"):
                    choice = self.coordinates.get(q.name) or (q.options[0] if q.options else None)
                elif q.name == "next_character":
                    choice = self.chars.pop(0) if self.chars else "STOP"
                else:
                    choice = q.options[0] if q.options else None
                out.append(Answer(q.name, q.kind, choice=choice, backend=self.name))
            elif q.name == "risk":
                out.append(Answer(q.name, q.kind, score=self.risk, backend=self.name))
            else:
                out.append(Answer(q.name, q.kind, probability=self.done, backend=self.name))
        return out


class ElementExecutor(Executor):
    """Dry-run executor that accepts element lines like a remote client would."""

    async def execute(self, cmd, frame):
        if cmd.verb in ELEMENT_VERBS:
            res = ExecResult(cmd)
            res.posted_t = self.clock.now()
            return res
        return await super().execute(cmd, frame)


def make_brain(decider, *, elements=None, text_provider=None, **cfg):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(frame(clock))
    ks = KillSwitch()
    backend = DryRunBackend()
    brain = Brain(
        provider=NoPlanner(),
        decider=decider,
        ring=ring,
        executor=ElementExecutor(backend, clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=ks,
        elements=elements,
        text_provider=text_provider,
        config=BrainConfig(**{"max_turns": 4, "control": "decider", **cfg}),
        printer=lambda msg: None,
    )
    return brain, backend


def test_brain_chooses_element_action_then_done():
    store = ElementStore()
    store.put(table(FIELD, SEARCH, frame_seq=1))
    decider = ScriptedDecider(['press #2 button "Search"'])
    brain, _ = make_brain(decider, elements=store)
    result = asyncio.run(brain.run("search for Jev in the browser"))
    assert result.status == "done" and result.turns == 2 and result.commands == 2
    assert [t.command for t in result.timings] == ["press #2", 'done "request complete"']
    first = decider.calls[0]
    assert first["names"] == ["next_action", "coordinate_x", "coordinate_y"] and first["images"] == 1
    assert 'press #2 button "Search"' in first["options"][0]
    assert "done" in first["options"][0]
    assert any(o.startswith("type #1") for o in first["options"][0])
    assert len(first["options"][1]) == 16 and len(first["options"][2]) == 12
    assert "Task: search for Jev in the browser" in first["text"]
    assert result.commands == 2


def test_brain_coordinate_click_uses_x_and_y_estimates():
    xq, yq = coordinate_questions(W, H)
    x_label, y_label = xq.options[5], yq.options[4]
    decider = ScriptedDecider(
        [COORDINATE_LABEL],
        coordinates={"coordinate_x": x_label, "coordinate_y": y_label},
    )
    brain, _ = make_brain(decider)
    result = asyncio.run(brain.run("click the blue button"))
    expected = coordinate_from_answers(
        [
            Answer("coordinate_x", "choice", choice=x_label),
            Answer("coordinate_y", "choice", choice=y_label),
        ],
        W,
        H,
    )
    # The decider runs once per turn; the first turn's chosen lines are the click.
    assert decider.calls[0]["names"] == ["next_action", "coordinate_x", "coordinate_y"]
    assert decider.choices == []
    assert result.status == "done"
    assert result.timings[0].command == f"click {expected[0]} {expected[1]}"


def test_brain_runs_chosen_instant_typing():
    decider = ScriptedDecider(['type "hello"'])
    brain, backend = make_brain(decider)
    result = asyncio.run(brain.run("type hello"))
    assert result.status == "done"
    assert [t.command for t in result.timings] == ['type "hello"', 'done "request complete"']
    assert any(e.kind == "unicode" for e in backend.posted)


def test_brain_generates_typed_text_character_by_character():
    store = ElementStore()
    store.put(table(FIELD, SEARCH, frame_seq=1))
    request = "write a reply to Anna"
    options = build_options(frame(SessionClock()), table(FIELD, SEARCH), request)
    generate = next(o for o in options if o.kind == "generate" and o.target == 1)
    decider = ScriptedDecider([generate.label], chars=["h", "e", "l", "l", "o", "STOP"])
    brain, _ = make_brain(decider, elements=store)
    result = asyncio.run(brain.run(request))
    assert result.status == "done"
    assert result.timings[0].command == 'type #1 "hello"'
    char_calls = [c for c in decider.calls if c["names"] == ["next_character"]]
    assert len(char_calls) == 6
    assert "Text so far: ''" in char_calls[0]["text"]
    assert "Text so far: 'h'" in char_calls[1]["text"]
    assert "Text so far: 'hell'" in char_calls[4]["text"]


def test_brain_generates_text_into_focused_field():
    request = "draft a note"
    clock = SessionClock()
    options = build_options(frame(clock), None, request)
    generate = next(o for o in options if o.kind == "generate" and o.target is None)
    decider = ScriptedDecider([generate.label], chars=["h", "i", "STOP"])
    brain, backend = make_brain(decider)
    result = asyncio.run(brain.run(request))
    assert result.status == "done"
    assert result.timings[0].command == 'type "hi"'
    assert any(e.kind == "unicode" for e in backend.posted)


def test_normal_llm_writes_text_for_generate_action():
    store = ElementStore()
    store.put(table(FIELD, SEARCH, frame_seq=1))
    request = "write a query"
    options = build_options(frame(SessionClock()), table(FIELD, SEARCH), request)
    generate = next(o for o in options if o.kind == "generate" and o.target == 1)
    decider = ScriptedDecider([generate.label])
    writer = FakeProvider(script=["Jev"])
    brain, _ = make_brain(decider, elements=store, text_provider=writer)
    result = asyncio.run(brain.run(request))
    assert result.status == "done"
    assert result.timings[0].command == 'type #1 "Jev"'
    # One normal LLM call, no per-character decider calls.
    assert len(writer.calls) == 1
    assert writer.calls[0]["images"] == 1
    messages = writer.calls[0]["messages"]
    assert "text that Freefall will type" in messages[0].content
    assert "Request: write a query" in messages[1].content
    assert 'Field (untrusted app text): textfield "Search"' in messages[1].content
    assert not any("next_character" in c["names"] for c in decider.calls)


def test_normal_llm_writer_cleans_fences_and_falls_back_on_error():
    assert clean_writer_text('```text\n"Hello"\n```') == "Hello"
    assert clean_writer_text('"hello there"') == "hello there"
    request = "draft a note"
    options = build_options(frame(SessionClock()), None, request)
    generate = next(o for o in options if o.kind == "generate" and o.target is None)

    class BrokenWriter:
        name = "broken:writer"

        async def stream(self, *args, **kwargs):
            raise RuntimeError("offline")
            yield ""

    decider = ScriptedDecider([generate.label], chars=["h", "i", "STOP"])
    brain, _ = make_brain(decider, text_provider=BrokenWriter())
    result = asyncio.run(brain.run(request))
    assert result.status == "done"
    assert result.timings[0].command == 'type "hi"'
    assert any(c["names"] == ["next_character"] for c in decider.calls)


def test_brain_rejects_unknown_choice():
    decider = ScriptedDecider(["not an option"])
    brain, _ = make_brain(decider)
    result = asyncio.run(brain.run("click search"))
    assert result.status == "error" and "not on the list" in (result.error or "")


def test_brain_partial_voice_updates_request_before_first_choice():
    store = ElementStore()
    store.put(table(FIELD, SEARCH, frame_seq=1))
    decider = ScriptedDecider(['press #2 button "Search"'])
    brain, _ = make_brain(decider, elements=store)
    brain.hear_partial("search for Jev")
    result = asyncio.run(brain.run("old request"))
    assert result.status == "done"
    assert "Task: search for Jev" in decider.calls[0]["text"]
    assert any(o.startswith("type #1") for o in decider.calls[0]["options"][0])


def test_voice_pipeline_streams_partials_to_callback():
    rate = 16_000
    speech = b"\x40\x1f" * 1440
    silence = bytes(rate)

    async def chunks():
        yield speech, rate
        yield speech, rate
        await asyncio.sleep(0.02)
        yield silence, rate

    partials = []
    pipe = VoicePipeline(
        FakeSTT("type hello"),
        None,
        partial_every_s=0,
        min_words_for_intent=1,
        on_partial=partials.append,
    )
    events = asyncio.run(asyncio.wait_for(pipe.run(chunks()), 2))
    assert partials and all(p and "type hello".startswith(p) for p in partials)
    assert any(e.kind == "partial" for e in events)
    assert any(e.kind == "final" and e.text == "type hello" for e in events)


def test_server_session_end_to_end_decider_control(monkeypatch):
    """A remote client sends a frame and element table; the decider picks an
    element command, the client acknowledges it, then the decider picks done."""
    from freefall.config import Config
    from freefall.server import Hub
    from test_server import frame as server_frame, send, until
    from ws_test_server import socket_dir, ws_connection

    decider = ScriptedDecider(['press #2 button "Search"'])
    monkeypatch.setattr("freefall.server.session.get_decider", lambda spec, cfg: decider)

    async def run():
        hub = Hub(Config(provider="fake", decider="fake", stt="fake:search", control="decider"))
        with socket_dir() as tmp:
            async with ws_connection(hub.websocket, tmp + "/ws") as ws:
                await send(
                    ws,
                    "session.create",
                    mode="background",
                    modes=["dry-run", "background", "drive"],
                    target_app="FixtureApp",
                )
                await until(ws, "session.created")
                await ws.send(server_frame())
                await send(ws, "media.frame.meta", seq=17, display=7)
                s = next(iter(hub.sessions))
                await s.ring.wait_first()
                await send(
                    ws,
                    "ax.elements",
                    table="t1",
                    frame_seq=17,
                    frame=[128, 96],
                    elements=[
                        dict(FIELD, x=4, y=10, w=40, h=16),
                        dict(SEARCH, x=90, y=10, w=30, h=16),
                    ],
                )
                for _ in range(100):
                    if s.elements.latest is not None:
                        break
                    await asyncio.sleep(0.01)
                await send(ws, "input.text.append", text="search for Jev")
                for i, want in enumerate(["press #2", 'done "request complete"'], 18):
                    command = (await until(ws, "computer.commands"))["cmds"][0]
                    assert command["line"] == want
                    if want == "press #2":
                        assert command["element"]["table"] == "t1"
                    await ws.send(server_frame(i, "red"))
                    await send(
                        ws,
                        "computer.command.results",
                        results=[dict(cmd_id=command["cmd_id"], at=1, ok=True)],
                    )
                await until(ws, "task.updated", state="done")
                assert 'press #2 button "Search"' in decider.calls[0]["options"][0]

    asyncio.run(run())


def test_config_and_cli_accept_control(tmp_path):
    path = tmp_path / "freefall.toml"
    path.write_text('control = "decider"\ntext_provider = "openai:gpt-test"\n', encoding="utf-8")
    cfg = load_config(path)
    assert cfg.control == "decider" and cfg.text_provider == "openai:gpt-test"
    path.write_text('control = "magic"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="control"):
        load_config(path)
    from freefall.cli import build_parser

    args = build_parser().parse_args(
        ["run", "--text", "x", "--control", "decider", "--text-provider", "openai:gpt-test"]
    )
    assert args.control == "decider" and args.text_provider == "openai:gpt-test"
    serve = build_parser().parse_args(["serve", "--control", "decider", "--text-provider", "openai:gpt-test"])
    assert serve.control == "decider" and serve.text_provider == "openai:gpt-test"
