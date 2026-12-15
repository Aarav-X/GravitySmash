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
