import Foundation
import Testing
@testable import FreefallApp
@testable import FreefallClient
@testable import FreefallCore

/// Issue #1220: when the app runs with Ollama and no OpenAI key saved, a
/// connected brain must never send screenshots to OpenAI without disclosure.
@MainActor
struct LocalIsolationTests {
    @Test func externalBrainReportingRemoteDeciderRePromptsDisclosureAndCloses() {
        let state = onboardingState()
        state.provider = "Local"
        state.model = "qwen2.5vl:7b"
        state.captureMode = .screen
        state.consent = Disclosure.Consent(accepted: [])  // "Stays on this Mac"
        #expect(state.disclosureAccepted)
        #expect(state.menuBarTitle == "Stays on this Mac")

        var disclosed = 0
        state.showDisclosure = { disclosed += 1 }
        state.pendingText = ["open Notes"]

        let s = ClientSession(config: SessionConfig())
        state.session = s
        state.status = .connecting
        state.wire(s)

        s.events.connected(SessionCreated(session: "s-ext", provider: "ollama:qwen2.5vl:7b", decider: "openai:gpt-6-luna"))

        #expect(state.recipients(includeLive: false) == ["OpenAI"])
        #expect(state.menuBarTitle != "Stays on this Mac")
        #expect(!state.disclosureAccepted)
        #expect(state.needsDisclosure)
        #expect(disclosed == 1)
        #expect(state.session == nil)
        #expect(state.status == .off)
        // Pending request stayed queued instead of firing against an unconsented OpenAI decider.
        #expect(state.pendingText == [PendingText(text: "open Notes")])
    }

    @Test func localBrainReportingLocalDeciderStaysOnThisMac() {
        let state = onboardingState()
        state.provider = "Local"
        state.model = "qwen2.5vl:7b"
        state.captureMode = .screen
        state.consent = Disclosure.Consent(accepted: [])

        let s = ClientSession(config: SessionConfig())
        state.session = s
        state.status = .connecting
        state.wire(s)

        s.events.connected(SessionCreated(session: "s-loc", provider: "ollama:qwen2.5vl:7b", decider: "local"))

        #expect(state.recipients(includeLive: false).isEmpty)
        #expect(state.menuBarTitle == "Stays on this Mac")
        #expect(state.disclosureAccepted)
        #expect(state.status == .connected)
        #expect(state.session === s)
    }
}
