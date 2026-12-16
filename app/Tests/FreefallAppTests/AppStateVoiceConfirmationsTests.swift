import Foundation
import Testing
@testable import FreefallApp

@MainActor
@Test func voiceConfirmationsDefaultsOnAndPersistsInUserDefaults() {
    let suite = "freefall-test-\(UUID().uuidString)"
    let d = UserDefaults(suiteName: suite)!
    d.removePersistentDomain(forName: suite)
    defer { d.removePersistentDomain(forName: suite) }
    let key = "voiceConfirmations"

    let state = AppState(store: d)
    #expect(state.voiceConfirmations)
    #expect(state.overlay.model.voiceConfirmations)

    state.voiceConfirmations = false
    #expect(d.object(forKey: key) as? Bool == false)
    #expect(!state.overlay.model.voiceConfirmations)

    let reopened = AppState(store: d)
    #expect(!reopened.voiceConfirmations)
    #expect(!reopened.overlay.model.voiceConfirmations)
}
