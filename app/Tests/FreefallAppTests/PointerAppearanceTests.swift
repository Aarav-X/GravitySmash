import Foundation
import FreefallClient
import Testing
@testable import FreefallApp

@MainActor
@Test func pointerAppearanceUpdatesTheOverlayAndSurvivesRelaunch() throws {
    let suite = "ai.freefall.app.pointer-tests.\(UUID().uuidString)"
    let store = try #require(UserDefaults(suiteName: suite))
    defer { store.removePersistentDomain(forName: suite) }

    let state = AppState(store: store)
    #expect(state.pointerAppearance == BuddyAppearance())
    #expect(state.overlay.model.appearance == BuddyAppearance())

    let custom = BuddyAppearance(icon: .arrow, rgb: 0)
    state.pointerAppearance = custom
    #expect(state.overlay.model.appearance == custom)

    let reopened = AppState(store: store)
    #expect(reopened.pointerAppearance == custom)
    #expect(reopened.overlay.model.appearance == custom)

    reopened.pointerAppearance = BuddyAppearance()
    #expect(store.object(forKey: "pointerColor") == nil)
    #expect(AppState(store: store).pointerAppearance == BuddyAppearance())
}
