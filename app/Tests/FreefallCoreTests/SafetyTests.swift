import Testing
@testable import FreefallCore

@Suite struct SafetyTests {
    @Test func escapeTwiceWithinOneSecond() {
        var k = KillSwitch()
        let first = k.onEscape(at: 1.0)
        let second = k.onEscape(at: 1.8)
        #expect(!first)
        #expect(second)
        #expect(k.stopped)
        var k2 = KillSwitch()
        let a = k2.onEscape(at: 1.0)
        let b = k2.onEscape(at: 2.5)
        #expect(!a && !b)
        #expect(!k2.stopped)
    }

    /// Feed a sequence of inputs, return the decisions.
    func run(_ a: inout InputArbiter, _ events: [(ObservedInput, Bool)]) -> [InputArbiter.Decision] {
        events.map { a.observe($0.0, agentBusy: $0.1) }
    }

    @Test func arbiterIgnoresOwnTaggedEvents() {
        var a = InputArbiter()
        let d = run(&a, [(ObservedInput(kind: .mouseDown, userData: Freefall.eventTag, time: 1), true)])
        #expect(d == [.ignore])
        #expect(a.lastUserInput == nil)
    }

    @Test func arbiterInterruptsOnUserInputOnlyWhenBusy() {
        var a = InputArbiter()
        let d = run(&a, [
            (ObservedInput(kind: .keyDown, keyCode: 0, time: 1), false),
            (ObservedInput(kind: .keyDown, keyCode: 0, time: 2), true),
            (ObservedInput(kind: .mouseDown, time: 3), true),
            (ObservedInput(kind: .scroll, time: 4), true),
            (ObservedInput(kind: .keyUp, keyCode: 0, time: 5), true),
        ])
        #expect(d == [.ignore, .interrupt, .interrupt, .interrupt, .ignore])
        #expect(a.idleFor(now: 6) == 1)
    }

    /// #371: Karabiner-Elements re-posts modifier state (untagged) when the
    /// front app changes; only a modifier the user newly holds is a takeover.
    @Test func modifierEventsInterruptOnlyWhenAModifierIsAdded() {
        let cmd: UInt64 = 0x0010_0000, shift: UInt64 = 0x0002_0000
        func flags(_ m: UInt64?, _ t: Double, ours: Bool = false) -> ObservedInput {
            ObservedInput(kind: .flagsChanged, userData: ours ? Freefall.eventTag : 0, time: t, modifiers: m)
        }
        var a = InputArbiter()
        let d = run(&a, [
            (flags(0, 1), true),            // same state as before (nothing held): a re-post
            (flags(0, 1.1), true),          // again
            (flags(cmd, 2, ours: true), true),  // Freefall presses Command for cmd+l
            (flags(cmd, 2.1), true),        // an untagged echo of that state
            (flags(0, 2.2, ours: true), true),  // Freefall lets go
            (flags(0, 2.3), true),          // echo of the release
            (flags(shift, 3), true),        // the user holds Shift: takeover
            (flags(shift, 3.1), true),      // repeat of that state
            (flags(shift | cmd, 3.2), true), // the user adds Command: takeover
            (flags(shift, 3.3), true),      // releases Command
            (flags(0, 3.4), true),          // releases Shift
            (flags(cmd, 4), false),         // idle: never interrupts
        ])
        #expect(d == [.ignore, .ignore, .ignore, .ignore, .ignore, .ignore,
                      .interrupt, .ignore, .interrupt, .ignore, .ignore, .ignore])
        // Without a known modifier state (older callers) a modifier event still interrupts, as before.
        var b = InputArbiter()
        #expect(b.observe(flags(nil, 1), agentBusy: true) == .interrupt)
        // Bits outside the modifier keys (device-specific, non-coalesced) do not count.
        var c = InputArbiter()
        #expect(c.observe(flags(0x0000_0100, 1), agentBusy: true) == .ignore)
        // Everything else is unchanged: a key press or click still interrupts.
        #expect(c.observe(ObservedInput(kind: .keyDown, keyCode: 0, time: 2), agentBusy: true) == .interrupt)
        #expect(c.observe(ObservedInput(kind: .mouseDown, time: 3), agentBusy: true) == .interrupt)
    }

    @Test func smallMouseJitterDoesNotInterrupt() {
        var a = InputArbiter()
        let d = run(&a, [
            (ObservedInput(kind: .mouseMove, time: 1.0), true),
            (ObservedInput(kind: .mouseMove, time: 1.5), true),
            (ObservedInput(kind: .mouseMove, time: 1.55), true),
            (ObservedInput(kind: .mouseMove, time: 1.6), true),
        ])
        #expect(d == [.ignore, .ignore, .ignore, .interrupt])
    }

    @Test func escapeTwiceKillsEvenWhenIdle() {
        var a = InputArbiter()
        let esc = Keys.escapeKeyCode
        let d = run(&a, [
            (ObservedInput(kind: .keyDown, keyCode: esc, time: 1.0), false),
            (ObservedInput(kind: .keyDown, keyCode: esc, time: 1.4), false),
        ])
        #expect(d == [.ignore, .killAll])
    }

    @Test func staleTargets() {
        var h = FrameHistory(staleMs: 1500)
        h.record(seq: 1, ts: 0.0, changedRect: nil)
        h.record(seq: 2, ts: 1.0, changedRect: [0, 0, 100, 100])
        // young command: never stale
        #expect(!h.isStale(seq: 1, now: 1.0))
        // old, and the screen changed since: stale
        #expect(h.isStale(seq: 1, now: 2.0))
        // old, but the change is far from the target: still fresh
        #expect(!h.isStale(seq: 1, now: 2.0, point: (900, 700)))
        #expect(h.isStale(seq: 1, now: 2.0, point: (120, 120)))
        // newest frame, nothing changed since
        #expect(!h.isStale(seq: 2, now: 9.0))
        // unknown seq or none: keep
        #expect(!h.isStale(seq: 99, now: 9.0))
        #expect(!h.isStale(seq: nil, now: 9.0))
    }

    @Test func heartbeatsNeverMakeACommandStale() {
        var h = FrameHistory(staleMs: 1500)
        h.record(seq: 1, ts: 0.0, changedRect: [0, 0, 872, 576])
        h.record(seq: 2, ts: 1.0, changedRect: [])  // heartbeat: same picture
        h.record(seq: 3, ts: 2.0, changedRect: [])
        #expect(!h.isStale(seq: 1, now: 3.0, point: (100, 100)))
        h.record(seq: 4, ts: 2.5, changedRect: nil)  // unknown region still counts
        #expect(h.isStale(seq: 1, now: 3.0, point: (100, 100)))
    }
}
