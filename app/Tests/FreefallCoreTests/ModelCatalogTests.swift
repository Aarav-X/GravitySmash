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
    for name in ["OpenAI", "Anthropic", "Gemini", "DeepSeek", "Local", "Demo"] {
        #expect(ModelCatalog.entries(for: name).isEmpty, "\(name)")
    }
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
    let typed = ModelCatalog.current(provider: "OpenAI", model: "gpt-6-luna")
    #expect(!typed.listed && typed.title == "gpt-6-luna" && typed.price == nil)
}

@Test func theOldOpenRouterDefaultIsStillListed() {
    // Someone who saved the previous default keeps a priced, listed choice.
    #expect(ModelCatalog.current(provider: "OpenRouter", model: "google/gemini-3.1-flash-lite").listed)
}
