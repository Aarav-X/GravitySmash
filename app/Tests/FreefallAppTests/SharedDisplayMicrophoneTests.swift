import Foundation
import Testing
import FreefallClient
import FreefallCore
@testable import FreefallApp

@MainActor
@Test func movingTheSharedWindowCancelsOnlyTheCurrentRecording() {
    let state = onboardingState()
    let current = ClientSession(config: SessionConfig())
    let previous = ClientSession(config: SessionConfig())
    state.wire(previous)
    state.wire(current)
    state.session = current
    // No audio device is opened. These flags stand in for a held key or Live.
    state.listening = true
    previous.events.willMoveCapture()
    #expect(state.listening)
    current.events.willMoveCapture()
    #expect(!state.listening)
    state.live = true
    current.events.willMoveCapture()
    #expect(!state.live)
    #expect(current.connection.sentEvents == 0)
}
