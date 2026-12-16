import Foundation
import FreefallClient
import Testing
@testable import FreefallApp

@MainActor
@Test func talkingWhileConnectingKeepsTheConnectionAttemptAndTheMicClosed() {
    let state = onboardingState()
    state.autoStartBrain = true
    state.brainURL = "ws://127.0.0.1:8765/v1/session"
    var connects = 0
    var recordings = 0
    state.ensureBrain = { _, _ in connects += 1 }
    state.startTalkInput = { recordings += 1 }

    state.startListening()
    state.stopListening()
    state.startListening()
    #expect(connects == 1)
    #expect(recordings == 0)
    #expect(!state.listening)
    #expect(state.status == .connecting)
    #expect(state.overlay.model.state != .listening)
}

@MainActor
@Test func aNewConnectionDiscardsTheUnfinishedTalk() {
    let state = onboardingState()
    state.autoStartBrain = true
    state.brainURL = "ws://127.0.0.1:8765/v1/session"
    state.ensureBrain = { _, done in done(.failed("Test connection unavailable")) }
    state.session = ClientSession(config: SessionConfig())
    state.status = .connected
    state.startTalkInput = {}
    state.startListening()
    #expect(state.listening)

    state.connect()
    state.stopListening()  // release the shortcut after the old session has closed
    #expect(!state.listening)
    #expect(state.status == .unreachable("Test connection unavailable"))
    #expect(state.overlay.model.state != .thinking)
}
