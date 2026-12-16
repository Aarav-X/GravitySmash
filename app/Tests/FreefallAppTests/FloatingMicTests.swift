import Foundation
import FreefallClient
import FreefallCore
import Testing
@testable import FreefallApp

@MainActor @Test func turningOffBeforePermissionArrivesKeepsTheMicClosed() async throws {
    let state = onboardingState()
    state.consent = Disclosure.Consent(accepted: Set(state.recipients(includeLive: false)))
    state.session = ClientSession(config: SessionConfig())
    state.status = .connected
    var permission: ((Bool) -> Void)?
    var starts = 0
    state.requestFloatingMicAccess = { permission = $0 }
    state.startFloatingMicInput = { starts += 1 }
    state.toggleFloatingMic()
    #expect(permission == nil && !state.floatingRequested)
    state.supportsHandsFree = true
    state.toggleFloatingMic()
    #expect(state.floatingRequested && !state.listening)
    state.stopFloatingMic()
    permission?(true)
    await withCheckedContinuation { finished in DispatchQueue.main.async { finished.resume() } }
    #expect(starts == 0 && !state.listening && !state.floatingRequested)

    state.toggleFloatingMic()
    permission?(true)
    await withCheckedContinuation { finished in DispatchQueue.main.async { finished.resume() } }
    #expect(starts == 1 && state.listening && state.floatingMicLabel == "Mic on")
    state.stopListening()  // A push-to-talk key release belongs to another input mode.
    #expect(state.listening)
    state.stopFloatingMic()
    #expect(!state.listening && state.floatingMicLabel == "Mic off")
}

@MainActor @Test func changingModeWhileHandsFreeIsArmedClosesTheMicAndReconnects() async {
    let state = onboardingState()
    state.mode = .dryRun
    state.autoStartBrain = true
    state.brainURL = "ws://127.0.0.1:8765/v1/session"
    state.supportsHandsFree = true
    state.session = ClientSession(config: SessionConfig())
    state.status = .connected
    var connects = 0
    var starts = 0
    state.ensureBrain = { _, _ in connects += 1 }
    state.requestFloatingMicAccess = { $0(true) }
    state.startFloatingMicInput = { starts += 1 }
    state.toggleFloatingMic()
    await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
    #expect(state.listening && starts == 1)

    state.mode = .guide
    #expect(!state.floatingRequested && !state.listening)
    #expect(connects == 1 && state.status == .connecting)
    #expect(starts == 1)
}
