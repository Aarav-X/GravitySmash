import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// The brain's resting label is "Listening" whether or not the microphone is
/// open. The companion shows it only while the microphone is capturing.
/// Offline: an overlay that is never shown, no microphone.
@Suite struct RestingLabelTests {
    func session() -> ClientSession {
        var cfg = SessionConfig()
        cfg.mode = .dryRun
        cfg.inputTap = false
        cfg.captureEnabled = false
        return ClientSession(config: cfg, overlay: OverlayController())
    }

    func label(_ s: ClientSession, _ label: String, detail: String? = nil) {
        let data: JSONValue = detail.map { ["label": .string(label), "detail": .string($0)] } ?? ["label": .string(label)]
        s.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: data))
    }

    @Test func listeningMapsToIdleOnlyWithTheMicrophoneClosed() {
        #expect(BuddyState(label: "Listening", microphoneOpen: false) == .idle)
        #expect(BuddyState(label: "Listening", microphoneOpen: true) == .listening)
        for other in ["Thinking", "Working", "Paused", "Waiting for you", "Idle", "whatever"] {
            #expect(BuddyState(label: other, microphoneOpen: false) == BuddyState(label: other))
            #expect(BuddyState(label: other, microphoneOpen: true) == BuddyState(label: other))
        }
    }

    @MainActor @Test func restingLabelWithTheMicrophoneClosedShowsIdleNotListening() throws {
        let s = session()
        let model = try #require(s.overlay?.model)
        label(s, "Listening")  // what the brain sends on connect and after each task
        #expect(model.state == .idle && model.labelText.isEmpty)
        label(s, "Working", detail: "Typing in Search")
        #expect(model.state == .working && model.labelText == "Typing in Search")
        label(s, "Listening")
        #expect(model.state == .idle && model.labelText.isEmpty)
    }

    @MainActor @Test func restingLabelWhilePushToTalkIsHeldKeepsListening() throws {
        let s = session()
        let model = try #require(s.overlay?.model)
        var held = true
        s.microphoneOpen = { held }
        model.set(state: .listening)  // the app, when the talk shortcut goes down
        label(s, "Listening")
        #expect(model.state == .listening && model.labelText == "Listening")
        held = false
        label(s, "Thinking")
        label(s, "Listening")  // nothing was heard: back to rest
        #expect(model.state == .idle && model.labelText.isEmpty)
    }

    @MainActor @Test func restingLabelInLiveModeShowsListening() throws {
        let s = session()
        let model = try #require(s.overlay?.model)
        s.handle(Envelope(type: EventType.liveState, ts: 0, data: ["on": true]))
        label(s, "Listening")
        #expect(model.state == .listening && model.labelText == "Listening")
        s.handle(Envelope(type: EventType.liveState, ts: 1, data: ["on": false]))
        #expect(model.state == .idle)
        label(s, "Thinking")
        label(s, "Listening")
        #expect(model.state == .idle && model.labelText.isEmpty)
    }

    /// The label still ends the task on the client, whatever the companion shows.
    @MainActor @Test func restingLabelStillEndsPlanningWithTheMicrophoneClosed() {
        var cfg = SessionConfig()
        cfg.mode = .dryRun
        let s = ClientSession(config: cfg, overlay: OverlayController())
        label(s, "Thinking")
        #expect(s.acceptsTakeover)
        label(s, "Listening")
        #expect(!s.acceptsTakeover)
    }
}
