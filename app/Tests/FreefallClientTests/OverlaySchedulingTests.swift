import Combine
import Foundation
import Testing
@testable import FreefallClient
import FreefallCore

/// Exercise the real timer transitions synchronously, without showing panels,
/// running the event loop, moving the pointer or sleeping for deadlines.
@MainActor @Suite(.serialized) struct OverlaySchedulingTests {
    private func overlay(visible: Bool = false, reduce: Bool = false) -> OverlayController {
        let model = BuddyModel(pointer: { .zero }, reduceMotion: { reduce })
        model.visible = visible
        let controller = OverlayController(model: model)
        controller.startScheduling()
        controller.step(pointer: .zero, now: 1)
        return controller
    }

    @Test func idleFrameBudget() throws {
        let o = overlay(visible: true)
        defer { o.hide() }
        // Advance one synthetic minute per mode using the installed interval.
        func frames(from start: Double) -> Int {
            var elapsed = 0.0, count = 0
            while let timer = o.timer, count < 3601 {
                elapsed += timer.timeInterval
                if elapsed > 60.000001 { break }
                o.step(pointer: .zero, now: start + elapsed)
                count += 1
            }
            return count
        }
        let polling = try #require(o.timer)
        #expect(o.cadence == .polling)
        let following = frames(from: 1)
        #expect(o.timer === polling)
        o.model.followPointer = false
        #expect(!polling.isValid)
        o.step(pointer: .zero, now: 62)
        #expect(o.cadence == .breathing)
        let stationary = frames(from: 62)
        o.model.visible = false
        o.step(pointer: .zero, now: 123)
        let hidden = frames(from: 123)
        #expect(o.timer == nil)
        #expect(following == 1800)
        #expect(stationary == 900)
        #expect(hidden == 0)
        print("Overlay scheduled frames / synthetic minute: fixed 3600, follow \(following), stationary \(stationary), hidden \(hidden)")
    }

    @Test func motionReturnsToFullRateUntilTheSpringSettles() throws {
        let o = overlay(visible: true)
        defer { o.hide() }
        let p = CGPoint(x: 400, y: 200)
        let rest = o.model.pose.tip
        o.step(pointer: p, now: 1 + 1.0 / 30)
        let active = try #require(o.timer)
        #expect(active.timeInterval == 1.0 / 60)
        #expect(o.model.pose.tip.x > rest.x && o.model.pose.tip.x < p.x + rest.x)
        o.step(pointer: p, now: 1.05)
        #expect(o.timer === active)
        for i in 4...120 { o.step(pointer: p, now: 1 + Double(i) / 60) }
        #expect(o.cadence == .polling)
        #expect(abs(o.model.pose.tip.x - p.x - rest.x) < 0.05)
        o.model.visible = false
        o.step(pointer: p, now: 4)
        #expect(o.timer == nil)
        o.model.visible = true
        #expect(o.cadence == .active)
        o.step(pointer: .zero, now: 100)
        #expect(o.model.pose.tip == rest && o.cadence == .polling)
    }

    @Test func breathingUsesElapsedTimeAndRespectsMotionChanges() {
        var reduce = false
        let model = BuddyModel(pointer: { .zero }, reduceMotion: { reduce })
        model.followPointer = false
        let o = OverlayController(model: model)
        defer { o.hide() }
        o.startScheduling()
        let peak = 2 + Theme.Buddy.breathPeriod / 2
        o.step(pointer: .zero, now: 2)
        #expect(model.pose.breath == 0)
        o.step(pointer: .zero, now: peak)
        #expect(model.pose.breath == 1 && o.cadence == .breathing)
        reduce = true
        o.step(pointer: .zero, now: peak + 0.1)
        #expect(model.pose.breath == 0)
        reduce = false
        o.step(pointer: .zero, now: peak + 0.2)
        #expect(model.pose.breath > 0)
    }

    @Test func flightWakesAndLandsOnceThenFinishesRippleWhileHidden() throws {
        var pointer = CGPoint.zero
        let model = BuddyModel(pointer: { pointer }, reduceMotion: { false })
        let o = OverlayController(model: model)
        defer { o.hide() }
        model.visible = false
        o.startScheduling()
        o.step(pointer: .zero, now: 1)
        #expect(o.timer == nil)
        pointer = CGPoint(x: 500, y: 100)
        let rest = model.pose.tip
        let target = CGPoint(x: 250, y: 350)
        var landed = 0
        o.model.fly(to: target) { landed += 1 }
        let f = try #require(o.model.flight)
        #expect(f.start == CGPoint(x: pointer.x + rest.x, y: pointer.y + rest.y))
        let end = f.startTime + f.duration
        #expect(o.cadence == .active)
        o.step(pointer: .zero, now: end - 0.1)
        #expect(!o.model.pose.trail.isEmpty)
        o.step(pointer: .zero, now: end)
        #expect(o.model.ripple?.point == target && landed == 0)
        o.step(pointer: .zero, now: end + 0.051)
        #expect(landed == 1 && o.cadence == .active)
        o.step(pointer: .zero, now: end + 0.61)
        #expect(landed == 1 && o.model.ripple == nil && o.timer == nil)
    }

    @Test func reducedMotionLandingCanStartMoreWorkWithoutAFlight() throws {
        let o = overlay(reduce: true)
        defer { o.hide() }
        let target = CGPoint(x: 100, y: 120)
        var count = 0
        o.model.fly(to: target) {
            count += 1
            o.model.draw(.init(shape: "circle", rect: .zero, color: .red, until: .infinity))
        }
        let due = try #require(o.model.landing.first?.0)
        #expect(o.model.flight == nil && o.model.pose.tip == target)
        o.step(pointer: .zero, now: due - 0.01)
        #expect(count == 0 && o.cadence == .active)
        o.step(pointer: .zero, now: due)
        #expect(count == 1 && o.cadence == .active && o.model.ripple == nil)
        o.model.clearInk()
        o.step(pointer: .zero, now: due + 1)
        #expect(count == 1 && o.timer == nil)
    }

    @Test func traceAndHoldSurviveTheGapAfterFlight() throws {
        let o = overlay()
        defer { o.hide() }
        let end = CGPoint(x: 200, y: 0)
        o.model.trace([.zero, end], duration: 1)
        let start = try #require(o.model.tracePath?.start)
        let release = try #require(o.model.holdUntil)
        o.step(pointer: .zero, now: start + 0.5)
        #expect(o.model.pose.tip.x == 100 && o.cadence == .active)
        o.step(pointer: .zero, now: start + 1.1)
        #expect(o.model.tracePath == nil && o.model.pose.tip == end && o.cadence == .active)
        o.step(pointer: .zero, now: release + 0.01)
        #expect(o.model.holdUntil == nil && o.timer == nil)
    }

    @Test func hiddenInkAndDirectRippleWakePublishAndExpire() throws {
        let o = overlay(reduce: true)
        defer { o.hide() }
        var times: [Double] = []
        let watch = o.model.$pose.dropFirst().sink { times.append($0.time) }
        defer { watch.cancel() }
        o.model.draw(.init(shape: "circle", rect: .zero, color: .red, until: 5))
        #expect(o.cadence == .active)
        o.step(pointer: .zero, now: 4.5)
        o.step(pointer: .zero, now: 5.1)
        #expect(times == [4.5, 5.1] && o.model.ink.isEmpty && o.timer == nil)
        o.model.clickRipple(at: .zero)
        let start = try #require(o.model.ripple?.time)
        o.step(pointer: .zero, now: start + 0.3)
        #expect(times.last == start + 0.3 && o.cadence == .active)
        o.step(pointer: .zero, now: start + 0.61)
        #expect(o.model.ripple == nil && o.timer == nil)
    }

    @Test func hidingAHoveredConfirmationResumesTimeoutAndClearsClickRouting() throws {
        let o = overlay(visible: true)
        defer { o.hide() }
        var answers: [Bool] = []
        o.model.onConfirm = { _, ok in answers.append(ok) }
        let rect = CGRect(x: 100, y: 200, width: 200, height: 40)
        o.model.pillRect = rect
        let start = BuddyModel.now - 4
        o.model.confirm = .init(id: "confirm", summary: "Test", total: 2, start: start, hoverStart: start + 1)
        o.step(pointer: rect.origin, now: start + 4)
        let hit = rect.insetBy(dx: -2, dy: -2)
        #expect(OwnWindows.snapshot().takingClicks.contains(hit) && answers.isEmpty)
        o.model.visible = false
        let c = try #require(o.model.confirm)
        #expect(c.hoverStart == nil && c.pausedFor >= 3)
        let due = start + c.total + c.pausedFor
        o.step(pointer: rect.origin, now: due - 0.1)
        #expect(!OwnWindows.snapshot().takingClicks.contains(hit) && o.cadence == .active)
        o.step(pointer: rect.origin, now: due + 0.01)
        #expect(answers == [false] && o.model.confirm == nil && o.timer == nil)
        o.model.visible = true
        o.step(pointer: rect.origin, now: due + 1)
        #expect(answers == [false] && !OwnWindows.snapshot().takingClicks.contains(hit))
    }

    @Test func timedSpeechAndStateResetKeepHiddenClockAlive() throws {
        let o = overlay()
        defer { o.hide() }
        o.model.say("Hello")
        let b = try #require(o.model.bubble)
        o.step(pointer: .zero, now: b.start + 0.05)
        #expect(o.cadence == .active && b.visible(at: o.model.pose.time) == 2)
        o.step(pointer: .zero, now: b.start + 3.3)
        #expect(b.opacity(at: o.model.pose.time) < 1 && o.cadence == .active)
        o.step(pointer: .zero, now: b.start + 4)
        #expect(o.model.bubble == nil && o.timer == nil)
        o.model.set(state: .done)
        let reset = try #require(o.model.stateReset)
        o.step(pointer: .zero, now: reset - 3)
        #expect(o.model.burstStart == nil && o.cadence == .active)
        o.step(pointer: .zero, now: reset + 0.01)
        #expect(o.model.state == .idle && o.timer == nil)
    }

    @Test func microphoneWakesSettlesAndDoesNotKeepAnIdleTimer() {
        let o = overlay()
        defer { o.hide() }
        o.model.setMicLevel(1)
        o.step(pointer: .zero, now: 2)
        #expect(o.cadence == .active && o.model.micLevel > 0 && o.model.micLevel < 1)
        for i in 1...60 { o.step(pointer: .zero, now: 2 + Double(i) / 60) }
        #expect(o.model.micLevel > 0.99 && o.timer == nil)
        o.model.setMicLevel(0)
        #expect(o.cadence == .active)
        for i in 1...120 { o.step(pointer: .zero, now: 3 + Double(i) / 60) }
        #expect(o.model.micLevel < 0.03 && o.timer == nil)
    }

    @Test func drawingAloneWakesHitTestsAndReleasesClicksOnExpiry() throws {
        let o = overlay()
        defer { o.hide() }
        let store = o.drawing.store
        let r = CGRect(x: 100, y: 100, width: 80, height: 60)
        let box = DrawItem(spec: DrawSpec(shape: .box), place: DrawPlacement(rect: r), start: 2, life: 1)
        try store.add(box)
        #expect(o.cadence == .active)
        o.step(pointer: CGPoint(x: 100, y: 130), now: 3)
        let close = DrawMetrics.closeRect(for: box)
        #expect(store.hover == box.id && OwnWindows.snapshot().takingClicks.contains(close))
        o.step(pointer: CGPoint(x: 140, y: 130), now: 3.1)
        #expect(store.hover == nil && o.cadence == .active)
        o.step(pointer: CGPoint(x: 100, y: 130), now: box.until + 0.1)
        #expect(store.hover == box.id && store.now == box.until + 0.1)
        o.step(pointer: .zero, now: box.until + DrawItem.fadeOut + 0.01)
        #expect(store.items.isEmpty && store.hover == nil && o.timer == nil)
        #expect(!OwnWindows.snapshot().takingClicks.contains(close))
    }

    @Test func explicitHideDisarmsWakesEvenInsideALanding() throws {
        let o = overlay(reduce: true)
        o.model.fly(to: .zero) { o.hide() }
        let due = try #require(o.model.landing.first?.0)
        o.step(pointer: .zero, now: due)
        o.model.visible = true
        o.model.say("Test")
        try o.drawing.store.add(.init(spec: DrawSpec(shape: .box), place: DrawPlacement(rect: .zero), start: due))
        #expect(o.timer == nil && o.cadence == .stopped)
        o.startScheduling()
        defer { o.hide() }
        o.step(pointer: .zero, now: due + 0.1)
        #expect(o.cadence == .active)
    }
}
