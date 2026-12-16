import CryptoKit
import Foundation

/// Non-secret settings only. A rename keeps the selection and changing the URL never reuses a key.
public struct CustomProvider: Codable, Equatable, Identifiable, Sendable {
    public let id: UUID
    public var name: String
    public var baseURL: String
    public var model: String
    public var usesKey: Bool

    public init(id: UUID = UUID(), name: String = "", baseURL: String = "", model: String = "", usesKey: Bool = false) {
        self.id = id
        self.name = name
        self.baseURL = baseURL
        self.model = model
        self.usesKey = usesKey
    }

    public static let prefix = "custom:"
    public var selection: String { Self.prefix + id.uuidString }
    public var account: String {
        let digest = SHA256.hash(data: Data(baseURL.utf8)).map { String(format: "%02x", $0) }.joined()
        return "\(selection):\(digest)"
    }

    /// Use the actual destination for consent, not the user-editable display name.
    public var recipient: String? {
        guard let url = URLComponents(string: baseURL), let host = url.host else { return nil }
        if Disclosure.isLoopback(host: host) { return nil }
        return "the custom server at " + host + (url.port.map { ":\($0)" } ?? "")
    }

    /// Accept a base URL or a pasted Chat Completions endpoint; the adapter adds the suffix once.
    public static func normalizeURL(_ input: String) -> String? {
        let s = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.contains("\\"), s.rangeOfCharacter(from: .controlCharacters) == nil,
              var url = URLComponents(string: s, encodingInvalidCharacters: false),
              url.query == nil, url.fragment == nil, url.user == nil, url.password == nil,
              let host = url.percentEncodedHost, !host.isEmpty, !host.contains("%"),
              url.port.map({ (1...65535).contains($0) }) ?? true,
              KeyCheck.brainAllows(baseURL: s) else { return nil }
        var path = url.percentEncodedPath
        let suffix = "/chat/completions"
        while path.hasSuffix("/") { path.removeLast() }
        if path.hasSuffix(suffix) { path.removeLast(suffix.count) }
        while path.hasSuffix("/") { path.removeLast() }
        url.percentEncodedPath = path
        return url.string
    }

    public func normalized() -> Self? {
        var copy = self
        copy.name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        copy.model = model.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !copy.name.isEmpty, !copy.model.isEmpty,
              (copy.name + copy.model).rangeOfCharacter(from: .controlCharacters) == nil,
              let base = Self.normalizeURL(baseURL) else { return nil }
        copy.baseURL = base
        return copy
    }
}
