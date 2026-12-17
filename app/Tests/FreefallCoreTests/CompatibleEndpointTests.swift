import Testing
@testable import FreefallCore

@Suite struct CompatibleEndpointTests {
    @Test func validation() {
        for raw in ["http://remote.example/v1", "https://u:p@example.org", "https://a.example?key=a",
                    "https://a.example/#fragment", "bad", "https://example.org:70000"] {
            #expect(CompatibleEndpoint(raw) == nil)
        }
        #expect(CompatibleEndpoint("http://127.0.0.1:8000/v1/")?.base == "http://127.0.0.1:8000/v1")
    }

    @Test func scopedEnvironmentAndConsent() throws {
        let a = try #require(CompatibleEndpoint(" https://A.example/v1/ "))
        let b = try #require(CompatibleEndpoint("https://a.example/other/v1"))
        let name = CompatibleEndpoint.name
        #expect(a.base == "https://a.example/v1")
        #expect(BrainLaunch.spec(provider: name, model: "vision") == "openai-compatible:vision")
        let saved = [a.account: "synthetic"]
        let keys = a.environment { saved[$0] }
        #expect(b.environment { saved[$0] }[CompatibleEndpoint.keyVariable] == nil)
        let env = BrainLaunch.childEnvironment(base: [:], keys: keys)
        #expect(env[CompatibleEndpoint.keyVariable] == "synthetic")
        #expect(env[CompatibleEndpoint.baseVariable] == a.base)
        #expect(env["FREEFALL_APP_KEYS"] == CompatibleEndpoint.keyVariable)
        func recipients(_ endpoint: CompatibleEndpoint) -> [String] {
            Disclosure.recipients(provider: name, liveProvider: nil, openAIKey: false, localBaseURL: endpoint.base)
        }
        var consent = Disclosure.Consent()
        consent.accept(recipients(a))
        #expect(recipients(a) == [a.recipient])
        #expect(!consent.covers(recipients(b)))
        #expect(Disclosure.notesRecipient(provider: name, model: nil, localBaseURL: b.base) == b.recipient)
    }
}
