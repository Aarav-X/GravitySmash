import Testing
@testable import FreefallCore

@Suite struct SpeechInputTests {
    @Test func appleAlwaysStaysOnThisMac() {
        #expect(SpeechInput.apple.usesAppleSpeech(hasOpenAIKey: false))
        #expect(SpeechInput.apple.usesAppleSpeech(hasOpenAIKey: true))
    }

    @Test func cloudNeverDoes() {
        #expect(!SpeechInput.cloud.usesAppleSpeech(hasOpenAIKey: false))
        #expect(!SpeechInput.cloud.usesAppleSpeech(hasOpenAIKey: true))
    }

    @Test func automaticKeepsCloudForPeopleWhoAlreadySavedAnOpenAIKey() {
        #expect(SpeechInput.auto.usesAppleSpeech(hasOpenAIKey: false))  // Anthropic-only: no second key needed
        #expect(!SpeechInput.auto.usesAppleSpeech(hasOpenAIKey: true))  // existing behaviour is unchanged
    }

    @Test func savedValuesRoundTripAndUnknownOnesFallBackToAutomatic() {
        for m in SpeechInput.allCases { #expect(SpeechInput(rawValue: m.rawValue) == m) }
        #expect((SpeechInput(rawValue: "") ?? .auto) == .auto)
        #expect((SpeechInput(rawValue: "whisper") ?? .auto) == .auto)
    }
}
