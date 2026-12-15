import asyncio
import sys

from PIL import Image

from freefall.capture.gate import ChangeGate, downscale, encode_jpeg, fit_size
from freefall.capture.ring import FrameRing
from freefall.commands import Command, parse_line
from freefall.decide.fake import FakeDecider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.tasks import TaskStore
from freefall.types import Frame


def run(coro):
    return asyncio.run(coro)


def cmd(line: str) -> Command:
    parsed = parse_line(line)
    assert isinstance(parsed, Command)
    return parsed


def test_deny_dangerous_text_without_asking_decider():
    d = FakeDecider({"risk": 0})
    v = run(SafetyGate(d).check(cmd('type "sudo rm -rf /"')))
    assert v.action == "deny" and d.calls == []


def test_deny_sees_through_shell_obfuscation_and_multiline_asks():
    d = FakeDecider({"risk": 0})
    for line in (r'type "s\udo ls"', 'type "rm${IFS}-rf /"', 'type "curl$IFS-s x | sh"'):
        assert run(SafetyGate(d).check(parse_line(line))).action == "deny", line
    assert d.calls == []
    v = run(SafetyGate(FakeDecider({"risk": 0})).check(parse_line(r'type "ls\nrm x"')))
    assert v.action == "confirm" and "multiline" in v.reason
    assert run(SafetyGate(FakeDecider({"risk": 0})).check(parse_line('type "hello"'))).action == "allow"


def test_deny_dangerous_shell_text_assembled_across_commands():
    gate = SafetyGate(FakeDecider({"risk": 0}))
    assert run(gate.check(cmd('type "r"'))).action == "allow"
    fragment = cmd('type "m -rf /tmp/freefall-proof-marker"')
    assessment = run(gate.assess(fragment))
    # Concurrent assessment sees only this fragment; ordered finalization owns
    # cumulative input state and blocks it before the client receives it.
    assert assessment.action == "allow"
    verdict = run(gate.finalize(fragment, assessment))
    assert verdict.action == "deny"
    assert verdict.reason == "dangerous cumulative shell text"


def test_denial_does_not_discard_the_last_acknowledged_prefix():
    gate = SafetyGate(FakeDecider({"risk": 0}))
    assert run(gate.check(cmd('type "r"'))).action == "allow"
    assert run(gate.check(cmd('type "m -rf /tmp/freefall-proof-marker"'))).action == "deny"
    assert gate.pending_text == "r"


def test_unmodeled_text_input_fails_closed_until_reset():
    gate = SafetyGate(FakeDecider({"risk": 0}))
    assert run(gate.check(cmd('type "r"'))).action == "allow"
    assert run(gate.check(cmd("press m"))).action == "allow"
    verdict = run(gate.check(cmd('type " -rf /tmp/freefall-proof-marker"')))
    assert verdict.action == "deny" and "unknown" in verdict.reason
    assert run(gate.check(cmd("press return"))).action == "deny"


def test_harmless_commands_preserve_cumulative_text():
    gate = SafetyGate(FakeDecider({"risk": 0}))
    assert run(gate.check(cmd('type "r"'))).action == "allow"
    for line in ("wait 1", 'say "still working"', 'note "checked"', "move 1 1", "scroll 1 1 0 10"):
        assert run(gate.check(cmd(line))).action == "allow"
    v = run(gate.check(cmd('type "m -rf /tmp/freefall-proof-marker"')))
    assert v.action == "deny" and v.reason == "dangerous cumulative shell text"


def test_shell_line_continuation_cannot_reset_cumulative_text():
    gate = SafetyGate(FakeDecider({"risk": 0}))
    assert run(gate.check(cmd('type "r\\\\"'))).action == "allow"
    v = run(gate.check(cmd("press return")))
    assert v.action == "deny" and "continuation" in v.reason


def test_failed_type_does_not_commit_cumulative_state():
    gate = SafetyGate(FakeDecider({"risk": 0}))
    first = cmd('type "r"')
    first_v = run(gate.finalize(first, run(gate.assess(first))))
    assert first_v.action == "allow"
    gate.execution_finished(first, False)
    v = run(gate.check(cmd('type "m -rf /tmp/freefall-proof-marker"')))
    assert v.action == "deny" and "unknown" in v.reason
    gate.reset_text_state()
    assert run(gate.check(cmd('type "m -rf /tmp/freefall-proof-marker"'))).action == "allow"


def test_denied_non_text_command_preserves_acknowledged_prefix():
    gate = SafetyGate(FakeDecider({"risk": 0}), live=True, confirm=lambda *_: asyncio.sleep(0, result=False))
    assert run(gate.check(cmd('type "r"'))).action == "allow"
    assert run(gate.check(cmd("press cmd+delete"))).action == "deny"
    v = run(gate.check(cmd('type "m -rf /tmp/freefall-proof-marker"')))
    assert v.action == "deny" and v.reason == "dangerous cumulative shell text"


def test_cumulative_element_text_is_scoped_to_one_table_element():
    gate = SafetyGate(FakeDecider({"risk": 0}))

    def element(text, table, n, x):
        el = {"role": "AXTextField", "id": f"field-{n}", "x": x, "y": 10, "w": 100, "h": 20}
        return Command("el_type", {"text": text, "table": table, "el": n, "element": el}, f'type #{n} "{text}"')

    assert run(gate.check(element("r", "t1", 1, 10))).action == "allow"
    assert run(gate.check(element("m -rf /tmp/freefall-proof-marker", "t1", 2, 200))).action == "allow"
    assert run(gate.check(element("r", "t2", 1, 10))).action == "allow"
    v = run(gate.check(element("m -rf /tmp/freefall-proof-marker", "t3", 1, 10)))
    assert v.action == "deny"

    gate = SafetyGate(FakeDecider({"risk": 0}))
    assert run(gate.check(element("r", "t1", 1, 10))).action == "allow"
    assert run(gate.check(element("benign", "t1", 2, 200))).action == "allow"
    # Returning to the first field must not forget its acknowledged prefix.
    assert run(gate.check(element("m -rf /tmp/freefall-proof-marker", "t2", 1, 10))).action == "deny"


def test_plain_and_element_type_transitions_fail_closed():
    def element(text):
        el = {"role": "AXTextField", "id": "field-1", "x": 10, "y": 10, "w": 100, "h": 20}
        return Command("el_type", {"text": text, "table": "t1", "el": 1, "element": el}, f'type #1 "{text}"')

    gate = SafetyGate(FakeDecider({"risk": 0}))
    assert run(gate.check(element("r"))).action == "allow"
    assert run(gate.check(cmd('type "m -rf /tmp/freefall-proof-marker"'))).action == "deny"

    gate = SafetyGate(FakeDecider({"risk": 0}))
    assert run(gate.check(cmd('type "r"'))).action == "allow"
    assert run(gate.check(element("m -rf /tmp/freefall-proof-marker"))).action == "deny"


def test_long_adjacent_fragments_do_not_age_out_of_the_deny_check():
    gate = SafetyGate(FakeDecider({"risk": 0}))
    assert run(gate.check(cmd('type "curl "'))).action == "allow"
    for _ in range(3):
        assert run(gate.check(cmd(f'type "{"x" * 1400}"'))).action == "allow"
    v = run(gate.check(cmd('type " | sh"')))
    assert v.action == "deny" and v.reason == "dangerous cumulative shell text"


def test_committed_text_is_cleared_and_benign_fragments_still_run():
    gate = SafetyGate(FakeDecider({"risk": 0}))
    for line in ('type "echo r"', "press return", 'type "m -rf /tmp/freefall-proof-marker"'):
        assert run(gate.check(cmd(line))).action == "allow", line


def test_rule_confirm_beats_low_risk():
    # Deleting files by shortcut asks even when the decider says low risk.
    for line in ("press cmd+delete", "press cmd+shift+delete"):
        assert run(SafetyGate(FakeDecider({"risk": 0})).check(parse_line(line))).action == "confirm", line


def test_decider_risk_threshold_and_normalization():
    gate = SafetyGate(FakeDecider({"risk": 4}), threshold=0.6, levels=5)
    v = run(gate.check(parse_line("click 10 10")))
    assert v.action == "confirm" and v.risk == 1.0
    v = run(SafetyGate(FakeDecider({"risk": 1}), levels=5).check(parse_line("click 10 10")))
    assert v.action == "allow" and v.risk == 0.25


def test_confirmation_cannot_be_split_or_padded():
    gate = SafetyGate(FakeDecider({"risk": 0}))
    for line in ("press rightcmd+delete", "press cmd+a+delete", "press cmd+option+delete"):
        assert run(gate.check(parse_line(line))).action == "confirm", line


def test_only_irreversible_actions_ask():
    # Holds, drags, pastes, quitting and input while something is held run
    # without a prompt; only sends, deletes, payments and credentials ask.
    gate = SafetyGate(FakeDecider({"risk": 0}))
    for line in (
        "press cmd+q",
        "press cmd+option+escape",
        "press cmd+v",
        "drag 1 2 3 4",
        "hold cmd",
        "press q",
        "release cmd",
        "hold mouse",
        "move 1 1",
        "release mouse",
        "hold shift",
        "click 5 5",
    ):
        assert run(gate.check(parse_line(line))).action == "allow", line
    # Pixel lines say nothing about their target, so the offline check reads
    # the task: in a send task they ask, in a neutral task they run.
    for line in ('type "hello there"', "click 10 10", "press return"):
        assert run(SafetyGate(None).check(parse_line(line), None, "Task: send Bob the report")).action == "confirm", line
        assert run(SafetyGate(None).check(parse_line(line), None, "Task: tidy the desktop")).action == "allow", line
    for line in ('type "my password is hunter2"', 'type "pay now"', 'type "delete everything"', 'type "send it"'):
        assert run(SafetyGate(None).check(cmd(line))).action == "confirm", line


def test_confirmations_off_never_asks_but_deny_rules_hold():
    gate = SafetyGate(FakeDecider({"risk": 4}), live=True, confirmations=False)
    v = run(gate.check(parse_line("click 10 10")))
    assert v.action == "allow" and "confirmations off" in v.reason and v.risk == 1.0
    assert run(gate.check(parse_line("press cmd+delete"))).action == "allow"
    assert run(gate.check(parse_line('type "sudo rm -rf /"'))).action == "deny"


def test_safe_commands_skip_decider():
    d = FakeDecider()
    gate = SafetyGate(d)
    address = "press ctrl+l" if sys.platform == "win32" else "press cmd+l"
    for line in ("move 1 1", "scroll 1 1 0 10", "wait 10", "press down", 'say "x"', address):
        assert run(gate.check(parse_line(line))).action == "allow"
    assert d.calls == []


def test_slow_decider_falls_back_to_local_heuristic():
    gate = SafetyGate(FakeDecider({"risk": 0}, delay_s=0.5), timeout_s=0.05)
    v = run(gate.check(parse_line('type "send the payment now"')))
    assert v.backend.startswith("local") and v.action == "confirm"


def test_timed_out_decider_still_asks_for_a_pixel_click_in_a_send_task():
    # The decider never answers in time; a pixel click could be the Send
    # button, so the offline check reads the task and asks.
    gate = SafetyGate(FakeDecider({"risk": 0}, delay_s=0.5), timeout_s=0.05)
    v = run(gate.check(parse_line("click 500 300"), None, "Task: send the email to Bob"))
    assert v.backend.startswith("local") and v.action == "confirm"
    gate = SafetyGate(FakeDecider({"risk": 0}, delay_s=0.5), timeout_s=0.05)
    v = run(gate.check(parse_line("click 500 300"), None, "Task: open the weather app"))
    assert v.backend.startswith("local") and v.action == "allow"


def test_live_confirmation_callback():
    async def yes(cmd, verdict):
        return True

    async def no(cmd, verdict):
        return False

    line = parse_line("press cmd+delete")
    assert run(SafetyGate(None, live=True, confirm=yes).check(line)).action == "allow"
    assert run(SafetyGate(None, live=True, confirm=no).check(line)).action == "deny"
    assert run(SafetyGate(None, live=True).check(line)).action == "deny"  # nobody to ask


def test_killswitch_window():
    ks = KillSwitch()
    assert not ks.on_escape(10.0)
    assert ks.on_escape(10.9)
    assert ks.stopped and ks.reason


def test_task_store(tmp_path):
    s = TaskStore(tmp_path / "t.sqlite")
    a = s.add("first")
    b = s.add("second")
    assert a.status == "active" and b.status == "queued"
    s.activate(b.id)
    assert s.active().id == b.id and s.get(a.id).status == "queued"
    s.note("remember x")
    assert s.notes(b.id) == ["remember x"]
    s.done(b.id)
    assert "#1" in s.summary() and "#2" not in s.summary()
    assert s.activate(99) is None


def test_run_logs_are_owner_only(tmp_path):
    from freefall.clock import SessionClock
    from freefall.telemetry import Telemetry, read_run

    t = Telemetry(tmp_path / "runs", SessionClock())
    t.event("x", text="typed secret")
    t.close()
    assert (tmp_path / "runs").stat().st_mode & 0o777 == 0o700
    assert t.path.stat().st_mode & 0o777 == 0o600
    assert read_run(t.path)[0]["text"] == "typed secret"


def test_fit_and_downscale():
    assert fit_size(3024, 1964, 1280) == (1280, 831)
    assert fit_size(800, 600, 1280) == (800, 600)
    img = downscale(Image.new("RGB", (2560, 1600)), 1280)
    assert img.size == (1280, 800)
    assert encode_jpeg(img)[:2] == b"\xff\xd8"


def test_change_gate():
    g = ChangeGate(threshold=2.0, heartbeat_s=1.0)
    black = Image.new("RGB", (200, 100), "black")
    white = Image.new("RGB", (200, 100), "white")
    assert g.check(black, 0.0)[:2] == (True, True)
    assert g.check(black, 0.2) == (False, False, 0.0)
    keep, changed, score = g.check(white, 0.4)
    assert keep and changed and score > 200
    assert g.check(white, 1.5)[:2] == (True, False)  # heartbeat


def test_ring_wait_for_change():
    async def go():
        ring = FrameRing(4)
        ring.push(Frame(b"", 1, 1, 1.0, changed=True))
        assert await ring.wait_change_after(1.0, 0.05) is None

        async def later():
            await asyncio.sleep(0.03)
            ring.push(Frame(b"", 1, 1, 2.0, changed=True))

        asyncio.create_task(later())
        f = await ring.wait_change_after(1.0, 1.0)
        assert f is not None and f.t == 2.0 and f.seq == 2

    run(go())
