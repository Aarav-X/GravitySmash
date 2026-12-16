import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// A simulated Private Drive session. No screen capture, AX reads or OS events.
@Suite struct DriveKeyboardTests {
    let target = ProcessIdentity(pid: 42, startSec: 10, startUsec: 5)

    func privateDrive(_ poster: RecordingPoster) -> Executor {
        let e = Executor(mode: .drive, targetApp: "FixtureApp", poster: poster)
        e.driveKeyboardTarget = .captured(target)
        e.processIdentity = { _ in target }
        e.frontmostPID = { target.pid }
        return e
    }

    @Test func onlyAppCaptureRequiresABoundProcess() {
        var cfg = SessionConfig()
        cfg.mode = .drive
        cfg.driveConsent = true
        cfg.captureMode = .app
        #expect(ClientSession(config: cfg).driveKeyboardTarget == .captured(nil))
        cfg.targetApp = "FixtureApp"
        let session = ClientSession(config: cfg)
        #expect(session.driveKeyboardTarget == .captured(nil))
        let capture = ScreenCapturer(options: cfg.capture, clock: session.clock) { _ in }
        session.capturer = capture
        session.capturing = true
        capture.bound = target
        #expect(session.driveKeyboardTarget == .captured(target))
        session.capturing = false
        #expect(session.driveKeyboardTarget == .captured(nil))
        cfg.captureMode = .screen  // a target name alone is not a Private session
        #expect(ClientSession(config: cfg).driveKeyboardTarget == .unrestricted)
    }

    @Test func refusesMissingCaptureExitedAppAndReusedPID() {
        let poster = RecordingPoster()
        let e = privateDrive(poster)
        e.driveKeyboardTarget = .captured(nil)
        #expect(!e.execute(.press(keys: ["return"]), mapping: nil).ok)
        e.driveKeyboardTarget = .captured(target)
        e.processIdentity = { _ in nil }
        #expect(!e.execute(.type(text: "hello"), mapping: nil).ok)
        e.processIdentity = { ProcessIdentity(pid: $0, startSec: target.startSec, startUsec: target.startUsec + 1) }
        #expect(!e.execute(.type(text: "hello"), mapping: nil).ok)
        #expect(poster.log.isEmpty)
    }

    @Test func allowsFocusedKeysAndReleasesAfterFocusLoss() {
        let poster = RecordingPoster()
        let e = privateDrive(poster)
        #expect(e.execute(.type(text: "hello"), mapping: nil).ok)
        #expect(e.execute(.press(keys: ["return"]), mapping: nil).ok)
        #expect(e.execute(.hold(key: "shift"), mapping: nil).ok)
        e.frontmostPID = { 99 }
        #expect(e.execute(.release(key: "shift"), mapping: nil).ok)
        #expect(e.held.isEmpty && poster.log.last?.0.kind == .keyUp)
        e.driveKeyboardTarget = .unrestricted
        #expect(e.execute(.type(text: "whole screen"), mapping: nil).ok)
        #expect(poster.log.allSatisfy { $0.1 == .system })
    }

    @Test func refusesTypingReturnAndHoldInAnotherApp() {
        let poster = RecordingPoster()
        let e = privateDrive(poster)
        e.frontmostPID = { 99 }
        for cmd in [Command.type(text: "hello"), .press(keys: ["return"]), .hold(key: "shift")] {
            let result = e.execute(cmd, mapping: nil)
            #expect(!result.ok && result.error?.hasPrefix("off_target_app") == true)
        }
        #expect(poster.log.isEmpty && e.held.isEmpty)
    }

    @Test func releasesModifierIfFocusMovesDuringShortcut() {
        let poster = RecordingPoster()
        let e = privateDrive(poster)
        e.frontmostPID = { poster.log.isEmpty ? target.pid : 99 }
        #expect(!e.execute(.press(keys: ["cmd", "l"]), mapping: nil).ok)
        #expect(poster.log.map { $0.0.kind } == [.keyDown, .keyUp])
        #expect(poster.log.map { $0.0.key } == ["cmd", "cmd"])
        #expect(e.held.isEmpty)
    }

    @Test func stopsBetweenTextChunks() {
        let poster = RecordingPoster()
        let e = privateDrive(poster)
        e.frontmostPID = { poster.log.isEmpty ? target.pid : nil }
        let first = String(repeating: "a", count: EventPlanner.typeChunk)
        let result = e.execute(.type(text: first + "b"), mapping: nil)
        #expect(!result.ok)
        #expect(poster.log.map { $0.0.text } == [first])
    }
}
