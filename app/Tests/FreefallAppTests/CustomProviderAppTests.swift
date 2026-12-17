import Foundation
import FreefallCore
import Testing
@testable import FreefallApp

/// The Custom provider's key and http:// opt-in belong to one server, and a
/// change reaches the running brain once.

@MainActor
func customState(_ url: String) -> AppState {
    let s = onboardingState()
    s.provider = CustomEndpoint.providerName
    s.model = "qwen2.5-vl-7b-instruct"
    s.customBaseURL = url
    return s
}

@MainActor
@Test func theCustomKeyGoesOnlyToTheServerItWasSavedFor() {
    let s = customState("https://gw-a.example/v1")
    s.customKeyOrigin = CustomEndpoint.origin("https://gw-a.example/v1")
    #expect(s.keyAccountsForBrain.contains(CustomEndpoint.keyAccount))
    s.customBaseURL = "https://gw-b.example/v1"
    #expect(!s.customKeyApplies)
    #expect(!s.keyAccountsForBrain.contains(CustomEndpoint.keyAccount))
    s.customBaseURL = ""  // no server: never handed to the brain
    #expect(!s.keyAccountsForBrain.contains(CustomEndpoint.keyAccount))
}

@MainActor
@Test func allowingHTTPCoversOneServerOnly() {
    let s = customState("http://box.lan:8000/v1")
    s.customAllowCleartext = true
    #expect(s.brainEnvironment[CustomEndpoint.cleartextEnv] == "http://box.lan:8000")
    s.customBaseURL = "http://other.lan:8000/v1"
    #expect(!s.customAllowCleartext)
    #expect(s.brainEnvironment[CustomEndpoint.cleartextEnv] == nil)
    s.customBaseURL = "http://box.lan:8000/v1"  // back to the allowed server
    #expect(s.customAllowCleartext)
}

@MainActor
@Test func aCustomChangeRestartsTheBrainOnce() {
    let s = customState("https://gw.example/v1")
    var applied = 0
    s.applyBrainSettings = { applied += 1 }
    s.noteCustomApplied()
    s.applyCustomSettings()
    #expect(applied == 0)  // nothing changed
    s.model = "other-model"
    s.applyCustomSettings()
    s.applyCustomSettings()
    #expect(applied == 1)
    s.customThinking = .low
    s.applyCustomSettings()
    #expect(applied == 2)
}

@MainActor
@Test func aCredentialInTheAddressIsNotKept() {
    let s = customState("https://user:s3cret@example.com/v1")
    let saved = UserDefaults(suiteName: "ai.freefall.app.onboarding-tests")?.string(forKey: "customBaseURL")
    #expect(saved == "https://example.com/v1")
    #expect(s.customBaseURL.contains("s3cret"))  // still in the field, flagged by problem()
    #expect(CustomEndpoint.problem(baseURL: s.customBaseURL, allowCleartext: false) != nil)
}
