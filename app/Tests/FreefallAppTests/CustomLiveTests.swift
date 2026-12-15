import FreefallClient
import Foundation
import Testing
import FreefallCore
@testable import FreefallApp

@MainActor @Test func customLiveNeedsBothServicesAndUsesSavedPhrase() throws {
    let suite = "ai.freefall.test.live.\(UUID())"
    let store = try #require(UserDefaults(suiteName: suite))
    defer { store.removePersistentDomain(forName: suite) }
    store.set(CustomServer.name, forKey: "provider")
    let state = AppState(store: store)
    state.wakeWord = "Echo"
    #expect(state.sessionLiveProvider == CustomServer.live)
    #expect(state.customEnvironment["FREEFALL_LIVE_WAKE_WORD"] == "Echo")
    #expect(AppState(store: store).wakeWord == "Echo")
    state.setLive(true)
    #expect(!state.live)
    #expect(state.liveProblem != nil)
    state.provider = "Demo"
    #expect(state.sessionLiveProvider != CustomServer.live)
    #expect(state.customEnvironment.isEmpty)
}

@MainActor @Test func speechConsentIsExplicitAndBoundToOneServer() throws {
    let state = onboardingState()
    state.provider = CustomServer.name
    state.customLLM = CustomServer(service: .llm, endpoint: "https://vision.example/v1", model: "x")
    let remote = try #require(CustomServer(service: .stt, endpoint: "https://speech.example:9443/v1", model: "y"))
    let local = try #require(CustomServer(service: .stt, endpoint: BrainLaunch.Voice.localURL, model: "z"))
    state.customSTT = remote
    state.consent.accept(state.shownRecipients)
    #expect(!state.live && state.livePrompt == nil)
    state.setLive(true)
    #expect(!state.live && !state.mic.running)
    #expect(state.livePrompt == remote)
    #expect(remote.liveNotice.contains("speech.example:9443"))
    #expect(remote.liveNotice.contains("background speech"))
    #expect(local.liveNotice.contains("on this Mac"))
    state.setLive(false)
    state.confirmLive(remote)
    #expect(!state.live && state.livePrompt == nil)
    state.setLive(true)
    state.customSTT = local
    state.confirmLive(remote)
    #expect(!state.live && !state.mic.running)
    state.setLive(false)
    state.consent.accept(state.shownRecipients)
    state.setLive(true)
    #expect(state.livePrompt == local)
    // Without a functioning input tap the user cannot use the emergency stop.
    state.session = ClientSession(config: SessionConfig())
    state.status = .connected
    state.confirmLive(local)
    #expect(!state.live && !state.mic.running)
    #expect(state.liveProblem?.contains("Input Monitoring") == true)
}

@MainActor @Test func listeningPanelDoesNotDependOnBuddyOrFocus() {
    let state = onboardingState()
    state.showBuddy = false
    let panel = LiveIndicator.make(state: state)
    #expect(panel.styleMask.contains(.nonactivatingPanel))
    #expect(panel.collectionBehavior.contains(.canJoinAllSpaces))
    #expect(panel.collectionBehavior.contains(.fullScreenAuxiliary))
    #expect(!panel.hidesOnDeactivate)
    #expect(panel.frame.width > 0 && panel.frame.height > 0)
    state.live = true
    state.stop()
    #expect(!state.live && !state.mic.running)
}
