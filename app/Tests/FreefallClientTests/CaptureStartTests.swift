import Foundation
import Testing
@testable import FreefallClient
import FreefallCore

/// No screen capture or system permission prompt. Only exercise the failure callback.
@MainActor
@Suite struct CaptureStartTests {
    @Test func reportsOneActionableErrorPerFailureAndAllowsRetry() {
        var config = SessionConfig()
        config.captureMode = .app
        config.targetApp = "PrivateTestTarget"
        let session = ClientSession(config: config)
        let source = ScreenCapturer(options: session.configCapture(), clock: session.clock) { _ in }
        session.capturer = source
        session.capturing = true
        var errors: [ErrorEvent] = []
        var logs: [String] = []
        session.events.error = { errors.append($0) }
        session.events.log = { logs.append($0) }
        let refused = NSError(domain: "Freefall", code: 2, userInfo: [NSLocalizedDescriptionKey: "PrivateTestTarget"])
        session.captureStartFailed(source, error: refused, permitted: false)
        session.captureStartFailed(source, error: refused, permitted: false)
        #expect(!session.capturing)
        #expect(errors == [ErrorEvent(code: "capture_start", message: "Check Screen Recording permission")])
        session.captureStartFailed(source, error: refused, permitted: true)
        #expect(errors.last?.message == "Show the shared app's window")
        #expect(!logs.joined().contains("PrivateTestTarget"))
        #expect(session.configCapture().mode == .app)
        #expect(session.configCapture().targetApp == config.targetApp)
    }

    @Test func distinguishesMissingSelectionFromOtherCaptureFailures() {
        var config = SessionConfig()
        config.captureMode = .app
        let session = ClientSession(config: config)
        let source = ScreenCapturer(options: session.configCapture(), clock: session.clock) { _ in }
        session.capturer = source
        var errors: [String] = []
        session.events.error = { errors.append($0.message) }
        session.captureStartFailed(source, error: NSError(domain: "Freefall", code: 2), permitted: true)
        session.captureStartFailed(source, error: NSError(domain: "Different", code: 2), permitted: true)
        #expect(errors == ["Choose an app to share", "Screen capture failed. Try reconnecting."])
        #expect(session.configCapture().mode == .app && session.configCapture().targetApp == nil)
    }

    @Test func ignoresLateFailureAfterReplacementOrClose() {
        let session = ClientSession(config: SessionConfig())
        let old = ScreenCapturer(options: CaptureOptions(), clock: session.clock) { _ in }
        let current = ScreenCapturer(options: CaptureOptions(), clock: session.clock) { _ in }
        session.capturer = current
        session.capturing = true
        var errors: [ErrorEvent] = []
        session.events.error = { errors.append($0) }
        let failure = NSError(domain: "Test", code: 1)
        session.captureStartFailed(old, error: failure, permitted: false)
        #expect(session.capturing && errors.isEmpty)
        session.close()
        session.captureStartFailed(current, error: failure, permitted: true)
        #expect(session.capturing && errors.isEmpty)
    }
}

extension CaptureStartTests {
    @Test func screenFollowsFrontWindowAcrossDisplaysWithoutMovingPointer() {
        let main = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 2560, heightPt: 1440, scale: 1)
        let left = DisplayGeometry(id: 2, x: -1512, y: 0, widthPt: 1512, heightPt: 982, scale: 2)
        let pointer = CGPoint(x: 200, y: 300)
        let browser = CGRect(x: -1400, y: 50, width: 1500, height: 800)
        let screens = [main, left]
        #expect(Displays.active(in: screens, window: nil, pointer: pointer) == 1)
        #expect(Displays.active(in: screens, window: browser, pointer: pointer) == 2)
        #expect(Displays.active(in: [main], window: browser, pointer: pointer) == 1)
    }

    @Test func onlyWholeScreenCaptureFollowsDisplayChanges() {
        var config = SessionConfig()
        let screen = ClientSession(config: config)
        screen.capturer = screen.newCapturer(displayID: 1)
        screen.capturing = true
        #expect(!screen.shouldSwitchDisplay(to: 1))
        #expect(screen.shouldSwitchDisplay(to: 2))
        screen.lastFrameSeq = 91
        let next = screen.newCapturer(displayID: 2)
        #expect(next.options.displayID == 2 && next.seq == 91)
        config.captureMode = .app
        config.targetApp = "PrivateTestTarget"
        let restricted = ClientSession(config: config)
        restricted.capturer = restricted.newCapturer()
        restricted.capturing = true
        #expect(!restricted.shouldSwitchDisplay(to: 2))
    }
}
