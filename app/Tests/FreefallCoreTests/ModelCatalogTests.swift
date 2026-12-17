import Foundation
import Testing
@testable import FreefallCore

/// The priced model menu in setup and Settings.

@Test func everyCatalogModelCanSeeTheScreen() {
    for provider in BrainLaunch.providers {
        for e in ModelCatalog.entries(for: provider.name) {
            #expect(e.seesImages, "\(provider.name): \(e.id) cannot see images")
        }
    }
}

@Test func bestValueIsFirstAndIsTheProviderDefault() {
    var withCatalog = 0
    for provider in BrainLaunch.providers {
        let entries = ModelCatalog.entries(for: provider.name)
        guard let first = entries.first else { continue }
        withCatalog += 1
        #expect(first.tag == ModelCatalog.bestValue, "\(provider.name)")
        #expect(first.id == provider.defaultModel, "\(provider.name)")
        #expect(entries.dropFirst().allSatisfy { $0.tag != ModelCatalog.bestValue }, "\(provider.name): two best values")
        #expect(Set(entries.map(\.id)).count == entries.count, "\(provider.name): a model listed twice")
    }
    #expect(withCatalog >= 1)
}

@Test func openRouterListsItsThreeModelsInOrder() {
    let entries = ModelCatalog.entries(for: "OpenRouter")
    #expect(entries.map(\.id) == ["deepseek/deepseek-v4.1-flash", "anthropic/claude-haiku-5.5", "google/gemini-3.1-flash-lite"])
    #expect(entries.map(\.name) == ["DeepSeek V4.1 Flash", "Claude Haiku 5.5", "Gemini 3.1 Flash Lite"])
    #expect(entries.map(\.price) == [
        "$0.05 in · $0.48 out per million tokens",
        "$0.10 in · $0.50 out per million tokens",
        "$0.25 in · $1.50 out per million tokens",
    ])
    #expect(BrainLaunch.provider(named: "OpenRouter").defaultModel == "deepseek/deepseek-v4.1-flash")
}

@Test func providersWithoutACatalogKeepTheTypedField() {
    for name in [ChatGPTPlan.providerName, "Demo"] {
        #expect(ModelCatalog.entries(for: name).isEmpty, "\(name)")
    }
}

@Test func everyKeyedProviderAndLocalHasAMenu() {
    for name in ["OpenRouter", "OpenAI", "Anthropic", "Gemini", "DeepSeek", "Local"] {
        #expect(!ModelCatalog.entries(for: name).isEmpty, "\(name)")
    }
}

@Test func eachProvidersFirstEntryIsItsDefault() {
    for name in ["OpenRouter", "OpenAI", "Anthropic", "Gemini", "DeepSeek", "Local"] {
        #expect(ModelCatalog.entries(for: name).first?.id == BrainLaunch.provider(named: name).defaultModel, "\(name)")
    }
}

@Test func openAIAnthropicGeminiAndDeepSeekListTheirModelsInOrder() {
    func check(_ provider: String, _ rows: [(String, String, String)]) {
        let entries = ModelCatalog.entries(for: provider)
        #expect(entries.map(\.id) == rows.map { $0.0 }, "\(provider)")
        #expect(entries.map(\.name) == rows.map { $0.1 }, "\(provider)")
        #expect(entries.map(\.price) == rows.map { "\($0.2) per million tokens" }, "\(provider)")
        #expect(entries.map(\.tag) == [ModelCatalog.bestValue] + Array(repeating: nil, count: rows.count - 1), "\(provider)")
    }
    check("OpenAI", [
        ("gpt-6-luna", "GPT-6 Luna", "$0.10 in · $0.50 out"),
        ("gpt-6.1-terra", "GPT-6.1 Terra", "$1 in · $5 out"),
        ("gpt-6.2-sol", "GPT-6.2 Sol", "$2 in · $10 out"),
    ])
    check("Anthropic", [
        ("claude-haiku-5-5", "Claude Haiku 5.5", "$0.10 in · $0.50 out"),
        ("claude-sonnet-5-5", "Claude Sonnet 5.5", "$2 in · $10 out"),
        ("claude-opus-5-5", "Claude Opus 5.5", "$4 in · $20 out"),
    ])
    check("Gemini", [
        ("gemini-3.1-flash-lite", "Gemini 3.1 Flash Lite", "$0.25 in · $1.50 out"),
        ("gemini-3.5-flash-lite", "Gemini 3.5 Flash Lite", "$0.30 in · $2.50 out"),
        ("gemini-3.8-flash", "Gemini 3.8 Flash", "$0.825 in · $4.125 out"),
    ])
    check("DeepSeek", [("deepseek-flash", "DeepSeek V4.1 Flash", "$0.05 in · $0.48 out")])
}

@Test func localListsWhatOllamaReportedElseTheDefault() {
    let fallback = ModelCatalog.entries(for: "Local")
    #expect(fallback.map(\.id) == ["qwen2.5vl:7b"])
    #expect(fallback.first?.price == "Free · runs on this Mac")
    let found = [ModelCatalog.Entry.local("gemma4:26b")]
    #expect(ModelCatalog.entries(for: "Local", local: found) == found)
    // Only Local takes discovered models.
    #expect(ModelCatalog.entries(for: "OpenAI", local: found).first?.id == "gpt-6-luna")
    let c = ModelCatalog.current(provider: "Local", model: "gemma4:26b", local: found)
    #expect(c.listed && c.title == "gemma4:26b" && c.price == "Free · runs on this Mac")
    // A saved model Ollama no longer lists keeps its id.
    let gone = ModelCatalog.current(provider: "Local", model: "llava:13b", local: found)
    #expect(!gone.listed && gone.id == "llava:13b" && gone.price == nil)
}

@Test func priceTextDropsTrailingZeros() {
    func d(_ s: String) -> Decimal { Decimal(string: s)! }
    #expect(ModelCatalog.dollars(d("1")) == "$1")
    #expect(ModelCatalog.dollars(d("1.00")) == "$1")
    #expect(ModelCatalog.dollars(d("5")) == "$5")
    #expect(ModelCatalog.dollars(d("0.825")) == "$0.825")
    #expect(ModelCatalog.dollars(d("4.125")) == "$4.125")
    #expect(ModelCatalog.dollars(d("4.1250")) == "$4.125")
    #expect(ModelCatalog.dollars(d("0.05")) == "$0.05")
    #expect(ModelCatalog.dollars(d("0.1")) == "$0.10")
    #expect(ModelCatalog.dollars(d("1.50")) == "$1.50")
    #expect(ModelCatalog.dollars(d("15")) == "$15")
    #expect(ModelCatalog.price(input: d("1"), output: d("4.125")) == "$1 in · $4.125 out per million tokens")
}

@Test func priceTextIgnoresTheUsersLocale() {
    // A comma-decimal locale must not turn $0.05 into $0,05.
    #expect(ModelCatalog.usd("0.05") == Decimal(string: "0.05"))
    #expect(ModelCatalog.dollars(ModelCatalog.usd("0.48")) == "$0.48")
}

@Test func aListedModelResolvesToItsNameAndPrice() {
    let c = ModelCatalog.current(provider: "OpenRouter", model: "anthropic/claude-haiku-5.5")
    #expect(c.listed)
    #expect(c.title == "Claude Haiku 5.5")
    #expect(c.price == "$0.10 in · $0.50 out per million tokens")
    #expect(c.id == "anthropic/claude-haiku-5.5")
}

@Test func anUnknownSavedIdStillResolvesByItsId() {
    let c = ModelCatalog.current(provider: "OpenRouter", model: "x-ai/grok-5")
    #expect(!c.listed)
    #expect(c.id == "x-ai/grok-5")
    #expect(c.title == "x-ai/grok-5")
    #expect(c.price == nil)
    // A provider with no catalog resolves the same way.
    let typed = ModelCatalog.current(provider: "Demo", model: "demo")
    #expect(!typed.listed && typed.title == "demo" && typed.price == nil)
    // As does an id another provider lists.
    let other = ModelCatalog.current(provider: "OpenAI", model: "claude-opus-5-5")
    #expect(!other.listed && other.title == "claude-opus-5-5")
}

@Test func theOldOpenRouterDefaultIsStillListed() {
    // Someone who saved the previous default keeps a priced, listed choice.
    #expect(ModelCatalog.current(provider: "OpenRouter", model: "google/gemini-3.1-flash-lite").listed)
}
