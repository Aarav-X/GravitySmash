import Foundation
import FreefallCore
import Testing
@testable import FreefallApp

@MainActor
@Test func customProviderSettingsPersistAndRestoreItsModel() {
    let suite = "ai.freefall.app.custom-provider-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }

    store.set(CustomProvider.name, forKey: "provider")
    store.set("my/model", forKey: "customModel")
    store.set("https://gw.example/v1/", forKey: "customBaseURL")
    let state = AppState(store: store)

    #expect(state.provider == CustomProvider.name)
    #expect(state.model == "my/model")
    #expect(state.providerSpec == "openai-compatible:my/model")
    #expect(state.brainEnvironment[CustomProvider.baseURLEnvironment] == "https://gw.example/v1")
    #expect(state.customConfigIssue == nil)
    #expect(state.missingKey == nil)

    state.chooseModel("OpenAI")
    state.chooseModel(CustomProvider.name)
    #expect(state.model == "my/model")

    state.model = "another/model"
    #expect(store.string(forKey: "customModel") == "another/model")
    state.customBaseURL = "http://gw.example/v1"
    #expect(state.customConfigIssue != nil)
    #expect(state.brainEnvironment[CustomProvider.baseURLEnvironment] == "http://gw.example/v1")
}
