import Foundation

/// API keys live in a private JSON file on this Mac
/// (`~/.config/freefall/app-keys.json`, owner-only 0600) as
/// environment-variable name -> key. They are never read back into the UI,
/// only "Saved in the local key file", and never sent over the network.
/// `FREEFALL_KEY_STORE_PATH` points tests and `--render-onboarding` at a
/// throwaway file.
public enum KeyStore {
    public static var filePath: String =
        ProcessInfo.processInfo.environment["FREEFALL_KEY_STORE_PATH"]
            ?? (NSHomeDirectory() + "/.config/freefall/app-keys.json")

    /// Every stored key (empty values are treated as absent).
    static func load() -> [String: String] {
        guard let data = try? Data(contentsOf: URL(fileURLWithPath: filePath)),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: String] else { return [:] }
        return obj.filter { !$0.value.isEmpty }
    }

    /// Write the whole map atomically with owner-only permissions (0600).
    static func write(_ keys: [String: String]) -> Bool {
        let url = URL(fileURLWithPath: filePath)
        let dir = url.deletingLastPathComponent()
        let tmp = dir.appendingPathComponent(".\(url.lastPathComponent).\(UUID().uuidString).tmp")
        do {
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true,
                                                    attributes: [.posixPermissions: 0o700])
            let data = try JSONSerialization.data(withJSONObject: keys, options: [.prettyPrinted, .sortedKeys])
            guard FileManager.default.createFile(atPath: tmp.path, contents: data,
                                                 attributes: [.posixPermissions: 0o600]) else { return false }
            guard rename(tmp.path, url.path) == 0 else {
                try? FileManager.default.removeItem(at: tmp)
                return false
            }
            return true
        } catch {
            try? FileManager.default.removeItem(at: tmp)
            return false
        }
    }

    @discardableResult
    public static func save(_ value: String, account: String) -> Bool {
        guard !value.isEmpty else { return false }
        var keys = load()
        keys[account] = value
        return write(keys)
    }

    /// Only for handing the key to the brain process the app starts; never shown in the UI.
    public static func read(account: String) -> String? {
        load()[account]
    }

    public static func has(account: String) -> Bool {
        load()[account] != nil
    }

    @discardableResult
    public static func delete(account: String) -> Bool {
        var keys = load()
        guard keys.removeValue(forKey: account) != nil else { return true }
        return write(keys)
    }

    /// The keys for `accounts` that are saved, as env var name -> value.
    public static func keys(for accounts: [String], read: (String) -> String? = KeyStore.read) -> [String: String] {
        var out: [String: String] = [:]
        for a in accounts { if let v = read(a), !v.isEmpty { out[a] = v } }
        return out
    }
}

/// Editable state for a credential form. The submitted text is retained until
/// the key file accepts the replacement.
public struct KeyDraft {
    public var value = ""
    public private(set) var replacing = false
    public private(set) var saveFailed = false

    public init() {}

    public var canSave: Bool { !trimmedValue.isEmpty }

    public mutating func beginReplacement() {
        replacing = true
        saveFailed = false
    }

    @discardableResult
    public mutating func save(using persist: (String) -> Bool) -> Bool {
        let key = trimmedValue
        guard !key.isEmpty else { return false }
        guard persist(key) else {
            saveFailed = true
            return false
        }
        self = KeyDraft()
        return true
    }

    private var trimmedValue: String {
        value.trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
