import Foundation
import Testing
@testable import FreefallApp

/// A link fills the ask field, but a Return that lands right after the fill
/// (possibly meant for another app) must not submit it, and a link never
/// replaces a draft the user already typed.

@MainActor
@Test func linkFillThenImmediateSubmitDoesNotAsk() {
    let state = onboardingState()
    state.status = .connecting  // ask() queues instead of connecting in tests
    #expect(state.fillFromLink("open my calendar"))
    #expect(state.draft == "open my calendar")
    #expect(state.draftFromLink)

    state.ask(state.draft)  // still within the first second
    #expect(state.pendingText.isEmpty)
    #expect(state.draft == "open my calendar")
    #expect(state.draftFromLink)  // still there for the user to read and send

    // Once the moment has passed, Return sends it like any typed request.
    state.linkFilledAt = Date(timeIntervalSinceNow: -2)
    state.ask(state.draft)
    #expect(state.pendingText.map(\.text) == ["open my calendar"])
    #expect(!state.draftFromLink)
}

@MainActor
@Test func linkNeverReplacesATypedDraft() {
    let state = onboardingState()
    state.draft = "my own words"
    #expect(!state.fillFromLink("from a link"))
    #expect(state.draft == "my own words")
    #expect(!state.draftFromLink)
}
