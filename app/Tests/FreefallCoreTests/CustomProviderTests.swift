import Foundation
import Testing
@testable import FreefallCore

@Suite struct CustomProviderTests {
    @Test func acceptsGatewayPrefixesAndNormalizesTheEndpoint() {
        for suffix in ["", "/", "/chat/completions", "/chat/completions/"] {
            let base = "https://gateway.example.org/team/v1"
            #expect(CustomProvider.normalizeURL(" \(base)\(suffix) ") == base)
        }
        #expect(CustomProvider.normalizeURL("https://chat/completions") == "https://chat/completions")
        for url in ["http://127.0.0.1:8000/v1", "http://localhost:1234/v1", "http://[::1]:8000/v1"] {
            #expect(CustomProvider.normalizeURL(url) == url)
            #expect(CustomProvider(baseURL: url).recipient == nil)
        }
    }

    @Test func refusesUnsafeOrAmbiguousAddresses() {
        for url in ["", "file:///v1", "https://", "gateway.example.org", "http://gateway.example.org/v1",
                    "https://user@example.org/v1", "https://example.org:70000", "https://example.org/v1?token=x",
                    "https://example.org/v1#fragment", "https://bad\\name/v1", "https://example.org/\nv1"] {
            #expect(CustomProvider.normalizeURL(url) == nil)
        }
    }

    @Test func scopesKeyAndDisclosureToTheSelectedServer() {
        let a = CustomProvider(name: "First", baseURL: "https://a.example.org:8443/v1", model: "vision", usesKey: true)
        var b = a
        b.baseURL = "https://b.example.org/v1"
        #expect(a.account != b.account)
        #expect(a.account != CustomProvider(baseURL: a.baseURL).account)
        let recipients = Disclosure.recipients(provider: a.selection, liveProvider: nil, openAIKey: true, custom: a)
        #expect(recipients == ["the custom server at a.example.org:8443", "OpenAI"])
        let consent = Disclosure.Consent(accepted: Set(recipients))
        #expect(!consent.covers(Disclosure.recipients(provider: b.selection, liveProvider: nil, openAIKey: false, custom: b)))
        let base = "FREEFALL_APP_COMPATIBLE_BASE_URL", key = "FREEFALL_APP_COMPATIBLE_API_KEY"
        let inherited = [base: a.baseURL, key: "previous"]
        let env = BrainLaunch.childEnvironment(base: inherited, keys: [a.account: "a", b.account: "b"], profile: b)
        #expect(env[base] == b.baseURL && env[key] == "b")
        #expect(env[a.account] == nil && env[b.account] == nil)
        #expect(env["FREEFALL_APP_KEYS"] == key)
        b.usesKey = false
        let keyless = BrainLaunch.childEnvironment(base: inherited, keys: [a.account: "a"], profile: b)
        #expect(keyless[base] == b.baseURL && keyless[key] == nil)
        let builtin = BrainLaunch.childEnvironment(base: inherited, keys: [:])
        #expect(builtin[base] == nil && builtin[key] == nil)
    }
}
