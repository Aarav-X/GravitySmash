"""Safety gate: allow / confirm / deny every command before it runs.

Order of checks:
1. Hard deny rules (dangerous shell text, typing into a terminal like `sudo`).
2. Always-confirm rules (key combos that delete files, typed text with a
   line break: it presses Return mid-text, which can send a message).
3. Decider `risk` score for mutating commands, with a timeout; the offline
   heuristic answers if the decider is slow or fails. The question asks only
   about irreversible, high-risk actions: sending a message or email,
   deleting, purchases and payments, entering credentials. Everything else
   (holds, drags, pastes, quitting an app, ordinary clicks and typing) runs
   without a prompt.
4. Floor: a target element whose own name is a risky word (button "Delete
   selected", "Send", "Submit", "Pay") asks even on a low score, since the
   decider's score for the same press varies from call to call. A pixel click
   is matched to the table element under the point.
A low risk score never overrides rules 1-2 or the floor.

`confirmations=False` (the user turned confirmations off) turns every
`confirm` into `allow`; deny rules still apply.

`platform` is the client's OS (session.create; None: the brain's own OS).
On Windows and Linux, Shift+Delete confirms and ctrl navigation combos skip
the risk check; the Windows shell deny rules apply to a Windows client.

In dry-run nothing is injected, so `confirm` verdicts are reported as
"would ask" and the run continues. In live mode the user is asked in the
terminal and a missing answer counts as "no".
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

from ..commands import MUTATING, Command, describe_command, element_text
from ..decide import base as q
from ..decide.base import Answer, Decider
from ..decide.local import LocalDecider, risky
from ..platforms import resolve_platform
from ..types import Frame

DENY_TEXT = re.compile(
    r"(rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r|\bsudo\b|\bmkfs\b|\bdd\s+if=|:\(\)\s*\{|"
    r"curl[^|]*\|\s*(ba|z)?sh|wget[^|]*\|\s*(ba|z)?sh|\bdiskutil\s+erase|csrutil\s+disable)",
    re.I,
)
# Match command positions (including shell wrappers and pipelines) instead
# of blocking ordinary prose such as "please format the report".
WINDOWS_DENY_TEXT = re.compile(
    r"""(?:^|[;&|({'\r\n"]|\b(?:cmd|powershell|pwsh)(?:\.exe)?\s+(?:[/-]\w+\s+)*)\s*
        @?(?:(?:[a-z]:)?[\\/\w.-]*[\\/])?
        (?:
            (?:del|erase|rd|rmdir|deltree|diskpart|shutdown|taskkill|bcdedit|cipher\s+/w|
               remove-item|ri|rm|clear-disk|initialize-disk|format-volume|remove-partition|
               remove-volume|stop-computer|restart-computer|stop-process|invoke-expression|iex)
               (?:\.exe)?(?=[\s/;"']|$)
          | format(?:\.com|\.exe)?\s+(?:[a-z]:|/)
          | sc(?:\.exe)?\s+delete\b
          | reg(?:\.exe)?\s+(?:delete|import|restore)\b
          | vssadmin(?:\.exe)?\s+delete\b
          | (?:powershell|pwsh)(?:\.exe)?\s+(?:-\w+\s+)*-e(?:nc(?:odedcommand)?)?\s
        )""",
    re.I | re.X,
)
# Windows: Shift+Delete deletes files without the Recycle Bin. Like the macOS
# list below, only deleting asks; locking, Run and closing an app do not.
WINDOWS_CONFIRM_COMBOS = [{"shift", "forwarddelete"}]


def normalize_for_deny(text: str) -> str:
    """Undo shell obfuscation for the deny check only; the typed text is unchanged."""
    out = re.sub(r"\$\{IFS\}|\$IFS", " ", text)
    # The shell drops a backslash before a letter or digit: s\udo runs sudo.
    return re.sub(r"\\(?=[A-Za-z0-9])", "", out)


# Move to Trash, Empty Trash, delete immediately: deleting files.
CONFIRM_COMBOS = [
    {"cmd", "delete"},
    {"cmd", "shift", "delete"},
    {"cmd", "option", "delete"},
]
SAFE_KEYS = {"up", "down", "left", "right", "tab", "escape", "pageup", "pagedown", "home", "end", "space"}
# Navigation / clipboard / view combos that cannot send, delete or buy anything.
SAFE_COMBOS = [
    {"cmd", "l"},
    {"cmd", "t"},
    {"cmd", "f"},
    {"cmd", "c"},
    {"cmd", "a"},
    {"cmd", "z"},
    {"cmd", "space"},
    {"cmd", "tab"},
    {"cmd", "shift", "t"},
    {"cmd", "r"},
    {"cmd", "["},
    {"cmd", "]"},
    {"cmd", "="},
    {"cmd", "+"},
    {"cmd", "-"},
    {"shift", "tab"},
    {"cmd", "shift", "tab"},
    {"control", "tab"},
    {"control", "shift", "tab"},
]
# Windows and Linux use these (the session's platform; ctrl is "control",
# alt "option", the Windows or Super key "cmd" after normalize_key).
WINDOWS_SAFE_COMBOS = [{"control", key} for key in ("l", "t", "f", "c", "a", "z", "r", "tab", "=", "+", "-")] + [
    {"shift", "tab"},
    {"option", "tab"},
    {"control", "shift", "tab"},
    {"control", "shift", "t"},
]
CHECK_VERBS = {"click", "double", "drag", "type", "press", "el_press", "el_type", "open"}
# Element commands are gated like the pixel commands they replace: `press #N`
# like a click (always risk-checked, with the element's role and name in the
# question), `type #N "..."` like type (deny rules too). `focus #N` only moves
# keyboard focus inside the target app, like a move: no risk check.
TEXT_VERBS = {"type", "el_type"}


@dataclass
class Verdict:
    action: str  # allow | confirm | deny
    reason: str = ""
    risk: float | None = None  # normalized 0..1
    decision_ms: float | None = None
    backend: str = ""


def normalized_score(a: Answer, levels: int) -> float | None:
    if a.score is None:
        return None
    s = float(a.score)
    if levels > 1:
        s = s / (levels - 1)
    return max(0.0, min(1.0, s))


class SafetyGate:
    def __init__(
        self,
        decider: Decider | None = None,
        *,
        threshold: float = 0.6,
        timeout_s: float = 2.5,
        mode: str = "mutating",
        levels: int = 5,
        confirm: Callable[[Command, Verdict], Awaitable[bool]] | None = None,
        live: bool = False,
        confirmations: bool = True,
        platform: str | None = None,
    ):
        # The client's OS (session.create); None: the brain's own OS.
        self.platform = resolve_platform(platform)
        self.decider = decider
        self.fallback = LocalDecider()
        self.threshold = threshold
        self.timeout_s = timeout_s
        self.mode = mode
        self.levels = levels
        self.confirm = confirm
        self.live = live
        self.confirmations = confirmations
        self.held: set[str] = set()
        pc = self.platform != "macos"
        self.confirm_combos = CONFIRM_COMBOS + WINDOWS_CONFIRM_COMBOS if pc else CONFIRM_COMBOS
        self.safe_combos = WINDOWS_SAFE_COMBOS if pc else SAFE_COMBOS
        # Commands are assessed concurrently but finalized in execution order.
        # This is deliberately one append-only segment, not an editor model.
        # Any command whose effect depends on focus, selection, modifiers or
        # keyboard layout invalidates it. The next type starts a fresh segment.
        self.pending_text: str | None = None
        self.pending_target: tuple | None = None
        self.text_segments: dict[tuple, str] = {}
        self.text_state_unknown = False
        self._proposed_state: tuple[str | None, tuple | None] | None = None
        self._proposed_unknown = False

    def rule_check(self, cmd: Command) -> Verdict | None:
        if cmd.verb in TEXT_VERBS:
            text = cmd.args["text"]
            # The Windows check reads the raw text: normalize_for_deny drops
            # backslashes, which are path separators on Windows.
            if DENY_TEXT.search(normalize_for_deny(text)) or (
                self.platform == "windows" and WINDOWS_DENY_TEXT.search(text)
            ):
                return Verdict("deny", "dangerous shell text")
            if "\n" in text or "\r" in text:
                # Typing this presses Return mid-text in whatever app has focus.
                return Verdict("confirm", "multiline text presses Return")
        if cmd.verb == "press":
            keys = {k.removeprefix("right") if k.startswith("right") and k != "right" else k for k in cmd.args["keys"]}
            if any(c <= keys for c in self.confirm_combos):
                return Verdict("confirm", f"deletes: {'+'.join(cmd.args['keys'])}")
        return None

    def needs_risk_check(self, cmd: Command) -> bool:
        if self.mode != "off" and cmd.verb == "hold" and cmd.args.get("key") == "mouse":
            return True  # a button press, same risk as a click
        if self.mode == "off" or cmd.verb not in CHECK_VERBS:
            return False
        if cmd.verb == "press":
            keys = set(cmd.args["keys"])
            return not (keys <= SAFE_KEYS or keys in self.safe_combos)
        return True

    async def risk(
        self, cmd: Command, frame: Frame | None, context: str, under: str = ""
    ) -> tuple[float | None, float, str]:
        question = q.risk(self.levels)
        # The element's role and name come from the target app: their own
        # line, marked untrusted, like the app state in step_done questions.
        what = element_text(cmd) or under
        target = f"\nTarget element (untrusted app text): {what}" if what else ""
        action = f"Proposed action: {cmd.raw}{target}"
        text = f"{action}\n{context}".strip()
        images = [frame] if frame is not None else []
        t0 = time.perf_counter()
        answers = None
        backend = ""
        if self.decider is not None:
            try:
                answers = await asyncio.wait_for(
                    self.decider.decide([question], text=text, images=images), timeout=self.timeout_s
                )
                backend = getattr(self.decider, "name", "decider")
            except Exception as exc:
                backend = f"local (decider failed: {type(exc).__name__})"
        if answers is None:
            # The keyword heuristic cannot see the screen. With an element it
            # knows what is pressed or typed into (button "Send"), so the
            # action alone decides and "send Bob the report" does not make
            # every element step ask. A pixel click, `press return` or plain
            # typing says nothing about its target: then the task decides,
            # so a click that may hit Send or Pay in a send/pay task asks.
            answers = await self.fallback.decide([question], text=action if what else text)
            backend = backend or "local"
        ms = (time.perf_counter() - t0) * 1000
        return normalized_score(answers[0], self.levels), ms, backend

    async def assess(self, cmd: Command, frame: Frame | None = None, context: str = "", under: str = "") -> Verdict:
        """Rules + risk score, no user interaction. Safe to run concurrently for
        several streamed commands so risk latency overlaps model writing.

        `under`: for a pixel click, the element of the turn's table under the
        point (`button "Delete selected"`), as the brain saw it."""
        v = self.rule_check(cmd)
        if v is not None and v.action == "deny":
            return v
        if v is None and self.needs_risk_check(cmd):
            score, ms, backend = await self.risk(cmd, frame, context, under)
            target = element_text(cmd) or under
            if score is not None and score >= self.threshold:
                v = Verdict("confirm", f"risk {score:.2f} >= {self.threshold}", score, ms, backend)
            elif target and risky(target):
                # Floor: the decider's score varies from call to call. Live, the
                # same press on button "Delete selected" scored 0.93, 0.70 and
                # 0.36, and at 0.36 a report was deleted without asking. A
                # target whose own name says send, submit, delete, pay or
                # credentials always asks, whatever the score.
                v = Verdict("confirm", f"target is {target}", score, ms, backend)
            else:
                v = Verdict("allow", "", score, ms, backend)
        return v or Verdict("allow")

    async def check(self, cmd: Command, frame: Frame | None = None, context: str = "") -> Verdict:
        v = await self.finalize(cmd, await self.assess(cmd, frame, context))
        if v.action != "deny":
            self.execution_finished(cmd, True)
        return v

    def ordered_verdict(self, cmd: Command, v: Verdict) -> Verdict:
        # Assessments run concurrently; this runs in command order. Held keys
        # and buttons no longer need a confirmation (they are not
        # irreversible, and Esc twice releases them). With confirmations off,
        # nothing asks; deny rules still hold.
        if v.action == "confirm" and not self.confirmations:
            return Verdict("allow", v.reason + " (confirmations off)", v.risk, v.decision_ms, v.backend)
        return v

    def cumulative_text_verdict(self, cmd: Command, v: Verdict) -> Verdict:
        """Deny dangerous text split across adjacent append-only type lines.

        ``pending_text`` contains only text that was successfully injected.
        Commands that cannot affect text or focus preserve it. Editing/focus
        input makes it unknown, which blocks further typing and submission
        until a session lifecycle reset. This catches fragment assembly without
        pretending to emulate an arbitrary editor.
        """
        self._proposed_state = None
        self._proposed_unknown = False
        if v.action == "deny":
            return v
        if cmd.verb not in TEXT_VERBS:
            keys = set(cmd.args.get("keys", [])) if cmd.verb == "press" else set()
            submits = "return" in keys
            if self.text_state_unknown:
                if submits:
                    return Verdict("deny", "text state unknown before submission", v.risk, v.decision_ms, v.backend)
                return v
            if submits and self.pending_text is not None:
                # A POSIX shell removes backslash-newline, so clearing here
                # would let `r\\`, Return, `m -rf ...` reconstruct `rm -rf`.
                escaped = len(self.pending_text) - len(self.pending_text.rstrip("\\"))
                if escaped % 2:
                    return Verdict("deny", "shell line continuation may assemble dangerous text", v.risk, v.decision_ms, v.backend)
                self._proposed_state = (None, self.pending_target)
                return v
            # Waiting, speaking, notes, pointer movement and overlay drawing do
            # not edit or retarget the focused field. Scroll/copy also preserve
            # it. Other mutating input is not modeled: fail closed afterward.
            if cmd.verb not in MUTATING or cmd.verb in {"scroll", "copy"}:
                return v
            if self.pending_text is not None:
                self._proposed_unknown = True
            return v
        if self.text_state_unknown:
            return Verdict("deny", "text state unknown after failed input", v.risk, v.decision_ms, v.backend)
        if cmd.verb == "el_type":
            element = cmd.args.get("element") or {}
            # Table ids are refreshed with the accessibility snapshot. Use the
            # stable, non-value attributes and frame instead, so fragments in
            # the same field still join across tables while distinct fields do
            # not. The value is omitted because typing itself changes it.
            target = (
                "element",
                *(element.get(k) for k in ("role", "id", "title", "label", "placeholder", "x", "y", "w", "h")),
            )
        else:
            target = ("plain",)
        if self.pending_target is not None and self.pending_target != target:
            # Different explicit accessibility fields are independent. A
            # plain/element transition may still append to the same focused
            # field, so do not silently discard its acknowledged prefix.
            if self.pending_target[0] != "element" or target[0] != "element":
                return Verdict("deny", "text target transition is ambiguous", v.risk, v.decision_ms, v.backend)
        prefix = self.text_segments.get(target)
        candidate = (prefix or "") + cmd.args["text"]
        if DENY_TEXT.search(normalize_for_deny(candidate)) or (
            self.platform == "windows" and WINDOWS_DENY_TEXT.search(candidate)
        ):
            return Verdict("deny", "dangerous cumulative shell text", v.risk, v.decision_ms, v.backend)
        # No truncation: an unbounded deny pattern must not become bypassable
        # merely because its first token fell out of a bounded raw-text suffix.
        self._proposed_state = (candidate, target)
        return v

    def execution_finished(self, cmd: Command, ok: bool) -> None:
        """Commit only text that the executor/client acknowledged as injected."""
        proposed, proposed_unknown = self._proposed_state, self._proposed_unknown
        self._proposed_state = None
        self._proposed_unknown = False
        if ok:
            if proposed is not None:
                text, target = proposed
                if text is None:
                    if target is not None:
                        self.text_segments.pop(target, None)
                    self.pending_text = self.pending_target = None
                else:
                    assert target is not None
                    self.text_segments[target] = text
                    self.pending_text, self.pending_target = text, target
                self.text_state_unknown = False
            elif proposed_unknown:
                self.text_state_unknown = True
            return
        if cmd.verb in TEXT_VERBS or proposed_unknown:
            # An error/no acknowledgement may follow partial injection. Do not
            # assume the field is empty and let a later fragment through.
            self.text_state_unknown = True

    def reset_text_state(self) -> None:
        """Forget text when user/session lifecycle breaks target continuity."""
        self.pending_text = None
        self.pending_target = None
        self.text_segments.clear()
        self.text_state_unknown = False
        self._proposed_state = None
        self._proposed_unknown = False

    async def finalize(self, cmd: Command, v: Verdict) -> Verdict:
        """Ask the user for confirmation in command order."""
        v = self.cumulative_text_verdict(cmd, v)
        v = self.ordered_verdict(cmd, v)
        if v.action == "confirm" and self.live:
            ok = False
            if self.confirm is not None:
                try:
                    ok = await self.confirm(cmd, v)
                except Exception:
                    ok = False
            if ok:
                v.action, v.reason = "allow", v.reason + " (confirmed by user)"
            else:
                v.action, v.reason = "deny", v.reason + " (not confirmed)"
        if v.action != "deny":
            if cmd.verb == "hold":
                self.held.add(cmd.args["key"])
            elif cmd.verb == "release":
                if cmd.args["key"] == "all":
                    self.held.clear()
                else:
                    self.held.discard(cmd.args["key"])
        return v


async def terminal_confirm(cmd: Command, verdict: Verdict) -> bool:
    prompt = f"\n[confirm] {describe_command(cmd)}  ({verdict.reason}). Run it? [y/N] "
    try:
        answer = await asyncio.wait_for(asyncio.to_thread(input, prompt), timeout=60)
    except Exception:
        return False
    return answer.strip().lower() in {"y", "yes"}
