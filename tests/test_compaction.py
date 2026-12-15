import asyncio

import pytest

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig
from freefall.brain.prompt import COMPACTION_PROMPT
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.config import ConfigError, load_config
from freefall.decide.fake import FakeDecider
from freefall.providers.base import StreamTiming
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.telemetry import Telemetry, read_run
from freefall.types import DisplayGeometry, Frame

DISPLAY = DisplayGeometry(1, 0, 0, 1512, 982, 2.0)


class CompactingFakeProvider(FakeProvider):
    """FakeProvider that answers compaction requests separately from planner turns."""

    def __init__(
        self,
        *,
        scripts: list[str],
        summary_reply: str = "- Goal: long workflow\n- Steps done: early clicks finished\n- Open: finish remaining steps",
        context_window: int | None = None,
        fail_summary: bool = False,
        report_input_tokens: list[int] | None = None,
    ):
        super().__init__(script=scripts, context_window=context_window)
        self.summary_reply = summary_reply
        self.fail_summary = fail_summary
        self.report_input_tokens = list(report_input_tokens or [])
        self.planner_prompts: list[str] = []
        self.summary_prompts: list[str] = []

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.timing = StreamTiming()
        if messages and messages[0].content == COMPACTION_PROMPT:
            self.summary_prompts.append(messages[-1].content)
            if self.fail_summary:
                raise RuntimeError("summary endpoint unavailable")
            self.timing.mark_headers()
            self.timing.mark_token()
            yield self.summary_reply
            self.timing.mark_done()
            return
        self.planner_prompts.append(messages[-1].content)
        idx = min(len(self.planner_prompts) - 1, len(self.scripts) - 1)
        text = self.scripts[idx]
        self.timing.mark_headers()
        self.timing.mark_token()
        yield text
        if idx < len(self.report_input_tokens):
            self.timing.input_tokens = self.report_input_tokens[idx]
        self.timing.mark_done()


def _make_brain(provider, tmp_path, **cfg):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
    ks = KillSwitch()
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    tele = Telemetry(tmp_path, clock, session_id="compact-test", enabled=True)
    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=Executor(DryRunBackend(), clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        telemetry=tele,
        killswitch=ks,
        config=BrainConfig(**cfg),
        printer=lambda _: None,
    )
    return brain, tele


def test_compaction_triggers_shrinks_prompt_and_preserves_tasks_and_notes(tmp_path):
    scripts = [
        'task add "submit quarterly report"\nnote "account id is 4815"\nclick 100 100\n',
        *[f"click {100 + i * 5} 200\n" for i in range(1, 19)],
        'done "finished all 20 turns"\n',
    ]
    provider = CompactingFakeProvider(
        scripts=scripts,
        summary_reply="- Goal: finish 20-step workflow\n- Done: completed early clicks\n- Open: submit quarterly report",
        context_window=2600,
    )
    brain, tele = _make_brain(
        provider,
        tmp_path,
        max_turns=20,
        compaction_threshold=0.7,
        compaction_keep_turns=2,
    )

    result = asyncio.run(brain.run("complete the 20-step report workflow"))
    tele.close()

    assert result.status == "done"
    assert result.turns == 20
    assert len(provider.summary_prompts) >= 1

    events = read_run(tele.path)
    turn_events = [e for e in events if e["type"] == "turn"]
    turn_done_events = [e for e in events if e["type"] == "turn_done"]
    compactions = [e for e in events if e["type"] == "compaction"]

    assert len(turn_events) == 20
    assert all(isinstance(e.get("prompt_tokens"), int) and e["prompt_tokens"] > 0 for e in turn_events)
    assert all(isinstance(e.get("prompt_tokens"), int) and e["prompt_tokens"] > 0 for e in turn_done_events)
    assert len(compactions) >= 1

    first_c = compactions[0]
    assert first_c["after_tokens"] < first_c["before_tokens"]
    assert first_c["compacted_turns"] >= 1
    assert first_c["kept_turns"] == 2

    # Prompt sent right after compaction carries the summary block, tasks, and notes.
    post_prompt = provider.planner_prompts[first_c["turn"] - 1]
    assert "Earlier progress (compacted):" in post_prompt
    assert "completed early clicks" in post_prompt
    assert "submit quarterly report" in post_prompt
    assert "account id is 4815" in post_prompt
    # Latest turn before compaction stayed intact in Recent turns.
    assert f"Turn {first_c['turn'] - 1}:" in post_prompt


def test_compaction_redacts_secrets_in_summary_and_log(tmp_path):
    secret = "sk-live-supersecret987654321"
    scripts = [
        f'type "{secret}"\nclick 100 100\n',
        *[f"click {100 + i * 5} 200\n" for i in range(1, 10)],
        'done "ok"\n',
    ]
    provider = CompactingFakeProvider(
        scripts=scripts,
        # Even if the model tries to echo a token shape back, Brain scrubs it.
        summary_reply=f"- Done: typed [redacted] and echoed {secret}",
        context_window=2500,
    )
    brain, tele = _make_brain(
        provider,
        tmp_path,
        max_turns=11,
        compaction_threshold=0.7,
        compaction_keep_turns=2,
    )

    result = asyncio.run(brain.run("enter token and proceed"))
    tele.close()

    assert result.status == "done"
    assert len(provider.summary_prompts) >= 1
    assert secret not in provider.summary_prompts[0]
    assert "[redacted]" in provider.summary_prompts[0]
    assert brain.compacted_summary is not None
    assert secret not in brain.compacted_summary
    assert "[redacted]" in brain.compacted_summary

    compactions = [e for e in read_run(tele.path) if e["type"] == "compaction"]
    assert compactions
    assert all(secret not in str(e.get("summary", "")) for e in compactions)


def test_compaction_falls_back_when_summary_provider_fails(tmp_path):
    scripts = [
        *[f"click {100 + i * 5} 200\n" for i in range(8)],
        'done "ok"\n',
    ]
    provider = CompactingFakeProvider(
        scripts=scripts,
        context_window=2500,
        fail_summary=True,
    )
    brain, tele = _make_brain(
        provider,
        tmp_path,
        max_turns=9,
        compaction_threshold=0.7,
        compaction_keep_turns=2,
    )

    result = asyncio.run(brain.run("keep going despite summary error"))
    tele.close()

    assert result.status == "done"
    events = read_run(tele.path)
    assert any(e["type"] == "compaction_error" for e in events)
    assert any(e["type"] == "compaction" for e in events)
    assert brain.compacted_summary is not None


def test_compaction_uses_provider_reported_input_tokens(tmp_path):
    scripts = [
        "click 100 100\n",
        "click 120 120\n",
        "click 140 140\n",
        "click 160 160\n",
        'done "ok"\n',
    ]
    # Window is huge relative to estimated tokens, but turn 3 reports 9000 input_tokens (> 70% of 10000).
    provider = CompactingFakeProvider(
        scripts=scripts,
        summary_reply="- Compacted after reported usage spike",
        report_input_tokens=[1000, 2000, 9000, 1500, 1600],
    )
    brain, tele = _make_brain(
        provider,
        tmp_path,
        max_turns=5,
        context_window=10_000,
        compaction_threshold=0.7,
        compaction_keep_turns=2,
    )

    result = asyncio.run(brain.run("test reported usage"))
    tele.close()

    assert result.status == "done"
    compactions = [e for e in read_run(tele.path) if e["type"] == "compaction"]
    assert len(compactions) == 1
    assert compactions[0]["turn"] == 4
    assert compactions[0]["before_tokens"] == 9000


def test_compaction_config_per_provider_and_validation(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        """
context_window = 32000
compaction_threshold = 0.75
compaction_keep_turns = 3

[context_windows]
ollama = 8192
"ollama:qwen2.5-vl:7b" = 4096

[compaction_thresholds]
ollama = 0.6
"ollama:qwen2.5-vl:7b" = 0.55
""",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    assert cfg.context_window_for("ollama:qwen2.5-vl:7b") == 4096
    assert cfg.context_window_for("ollama:llama3.2-vision") == 8192
    assert cfg.context_window_for("openai:gpt-6.1-terra") == 32000
    assert cfg.compaction_threshold_for("ollama:qwen2.5-vl:7b") == pytest.approx(0.55)
    assert cfg.compaction_threshold_for("ollama:llama3.2-vision") == pytest.approx(0.6)
    assert cfg.compaction_threshold_for("openai:gpt-6.1-terra") == pytest.approx(0.75)
    assert cfg.compaction_keep_turns == 3

    bad = tmp_path / "bad.toml"
    bad.write_text('compaction_threshold = 1.5\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(bad)

    bad_win = tmp_path / "bad_win.toml"
    bad_win.write_text('[context_windows]\nollama = -10\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(bad_win)
