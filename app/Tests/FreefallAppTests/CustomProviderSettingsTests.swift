import Foundation
import FreefallClient
import FreefallCore
import Testing
@testable import FreefallApp

@MainActor
@Suite struct CustomProviderSettingsTests {
    let a = CustomProvider(name: "Work", baseURL: "https://a.example.org/v1", model: "org/vision:7b")
    let b = CustomProvider(name: "Home", baseURL: "http://127.0.0.1:8000/v1", model: "org/vision:7b")

    @Test func switchesProfilesAndRestoresTheSelectedOne() throws {
        let suite = "ai.freefall.profiles.\(UUID())"
        let store = try #require(UserDefaults(suiteName: suite))
        defer { store.removePersistentDomain(forName: suite) }
        let state = AppState(store: store)
        var restarts = 0
        state.applyBrainSettings = { restarts += 1 }
        let marker = UUID().uuidString
        #expect(state.saveCustomProvider(a, key: marker, save: { $0 == marker && $1 == a.account }) == nil)
        let metadata = try #require(store.data(forKey: "customProviders"))
        #expect(!String(decoding: metadata, as: UTF8.self).contains(marker))
        #expect(state.keyAccountsForBrain.contains(a.account))
        #expect(state.saveCustomProvider(b, key: "") == nil)
        #expect(!state.keyAccountsForBrain.contains(a.account))
        #expect(state.customProvider == b)
        #expect(state.modelOffer == nil && state.notesRecipient == nil)
        state.chooseModel(a.selection)
        #expect(restarts == 3)
        #expect(state.providerSpec == "openai-compatible:org/vision:7b")
        #expect(state.notesRecipient == a.recipient)
        let restored = AppState(store: store)
        #expect(restored.customProviders.count == 2 && restored.customProvider?.id == a.id)
        #expect(restored.keyAccountsForBrain.contains(a.account))
        restored.setUseChatGPTPlan(true)
        restored.setUseChatGPTPlan(false)
        #expect(restored.customProvider?.id == a.id)
        restored.chooseModel("Local")
        #expect(restored.customProvider == nil && restored.providerSpec.hasPrefix("ollama:"))
        #expect(!restored.keyAccountsForBrain.contains(a.account))
    }

    @Test func editsNeverMoveAKeyAndFailedWritesDoNotSelectAProfile() throws {
        let suite = "ai.freefall.profiles.\(UUID())"
        let store = try #require(UserDefaults(suiteName: suite))
        defer { store.removePersistentDomain(forName: suite) }
        let state = AppState(store: store)
        var keys: [String: String] = [:]
        func save(_ key: String, _ account: String) -> Bool { keys[account] = key; return true }
        func delete(_ account: String) -> Bool { keys.removeValue(forKey: account) != nil }
        #expect(state.saveCustomProvider(a, key: "one", save: { _, _ in false }) != nil)
        #expect(state.provider == "OpenAI" && state.customProviders.isEmpty)
        #expect(state.saveCustomProvider(a, key: "one", save: save) == nil)
        var duplicate = b
        duplicate.name = "work"
        #expect(state.saveCustomProvider(duplicate, key: "two", save: save) != nil)
        var edited = a
        edited.name = "Office"
        edited.model = "vision-next"
        #expect(state.saveCustomProvider(edited, key: "") == nil)
        #expect(state.model == edited.model && state.customProvider?.usesKey == true)
        edited.baseURL = "https://new.example.org/v1"
        #expect(state.saveCustomProvider(edited, key: "", delete: delete) == nil)
        #expect(keys.isEmpty && state.customProvider?.usesKey == false)
        #expect(state.saveCustomProvider(edited, key: "new", save: save) == nil)
        #expect(keys == [edited.account: "new"])
        #expect(state.saveCustomProvider(edited, key: "", removeKey: true, delete: delete) == nil)
        #expect(keys.isEmpty && !state.keyAccountsForBrain.contains(edited.account))
        #expect(state.saveCustomProvider(edited, key: "new", save: save) == nil)
        #expect(state.deleteCustomProvider(a.id, delete: { _ in false }) != nil)
        #expect(state.customProvider?.id == a.id)
        #expect(state.deleteCustomProvider(a.id, delete: delete) == nil)
        #expect(state.customProviders.isEmpty && keys.isEmpty && state.provider == "Demo")
    }

    @Test func refusesExternalBrainsAndMissingProfiles() throws {
        let suite = "ai.freefall.profiles.\(UUID())"
        let store = try #require(UserDefaults(suiteName: suite))
        defer { store.removePersistentDomain(forName: suite) }
        let state = AppState(store: store)
        state.ensureBrain = { _, _ in Issue.record("Must not start the brain") }
        state.autoStartBrain = false
        #expect(state.saveCustomProvider(a, key: "") == nil)
        state.connect()
        #expect(state.session == nil && state.brainNote?.contains("automatically") == true)
        state.autoStartBrain = true
        state.brainURL = "wss://external.example.org/v1/session"
        state.connect()
        #expect(state.session == nil && state.brainNote?.contains("local brain") == true)
        store.removeObject(forKey: "customProviders")
        let missing = AppState(store: store)
        missing.connect()
        #expect(missing.session == nil && missing.brainNote?.contains("saved provider") == true)
    }
}
