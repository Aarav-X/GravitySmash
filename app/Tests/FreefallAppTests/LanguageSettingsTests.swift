import Foundation
import FreefallCore
import Testing
@testable import FreefallApp

@MainActor
@Test func uiLanguageDefaultsToEnglishInIsolatedStoresAndPersistsChanges() {
    let suite = "ai.freefall.app.language-settings-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }

    let state = AppState(store: store)
    #expect(state.uiLanguage == AppLocale.en.rawValue)
    #expect(state.locale == .en)
    #expect(state.overlay.model.locale == .en)

    var callbackCount = 0
    state.languageChanged = { callbackCount += 1 }
    state.uiLanguage = AppLocale.zhHans.rawValue

    #expect(callbackCount == 1)
    #expect(state.locale == .zhHans)
    #expect(state.overlay.model.locale == .zhHans)
    #expect(store.string(forKey: "uiLanguage") == AppLocale.zhHans.rawValue)
    #expect(state.t("settings.pane.general") == "通用")

    let reloaded = AppState(store: store)
    #expect(reloaded.uiLanguage == AppLocale.zhHans.rawValue)
    #expect(reloaded.locale == .zhHans)
    #expect(reloaded.overlay.model.locale == .zhHans)
}

@MainActor
@Test func updateMenuTitleFollowsActiveLanguage() {
    let suite = "ai.freefall.app.language-update-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }

    let state = AppState(store: store)
    let updater = UpdateController(state: state, appURL: URL(fileURLWithPath: "/nonexistent/Freefall.app"), current: "0.2.0")
    #expect(updater.menuTitle == "Check for Updates…")

    state.uiLanguage = AppLocale.zhHans.rawValue
    #expect(updater.menuTitle == "检查更新…")
}
