import Foundation
import FreefallClient
import FreefallCore

extension AppState {
    /// A blank field keeps the saved key only for the same profile and address.
    func saveCustomProvider(_ draft: CustomProvider, key: String, removeKey: Bool = false,
                            save: (String, String) -> Bool = KeychainStore.save,
                            delete: (String) -> Bool = KeychainStore.delete) -> String? {
        guard var profile = draft.normalized() else {
            return "Enter a name, a model ID and an HTTPS base URL. HTTP works on this Mac only. Leave credentials, queries and fragments out of the URL."
        }
        let taken = customProviders.filter { $0.id != draft.id }.map(\.name) + BrainLaunch.providers.map(\.name)
        guard !taken.contains(where: { $0.caseInsensitiveCompare(profile.name) == .orderedSame }) else {
            return "This provider name is already in use. Pick another name."
        }
        let old = customProviders.first { $0.id == profile.id }
        let value = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard value.rangeOfCharacter(from: .controlCharacters) == nil else { return "Enter the API key on one line." }
        profile.usesKey = !value.isEmpty || (!removeKey && old?.usesKey == true && old?.baseURL == profile.baseURL)
        if !value.isEmpty, !save(value, profile.account) { return "Could not save the API key to the Keychain." }
        if let old, old.usesKey, !profile.usesKey || old.account != profile.account, !delete(old.account) {
            if !value.isEmpty { _ = delete(profile.account) }
            return "Could not remove the previous key from the Keychain."
        }
        if let index = customProviders.firstIndex(where: { $0.id == profile.id }) {
            customProviders[index] = profile
        } else {
            customProviders.append(profile)
        }
        provider = profile.selection
        model = profile.model
        applyBrainSettings()
        return nil
    }

    func deleteCustomProvider(_ id: UUID, delete: (String) -> Bool = KeychainStore.delete) -> String? {
        guard let profile = customProviders.first(where: { $0.id == id }) else { return nil }
        if profile.usesKey, !delete(profile.account) { return "Could not remove the key from the Keychain." }
        if provider == profile.selection { chooseModel("Demo") }
        customProviders.removeAll { $0.id == id }
        return nil
    }
}
