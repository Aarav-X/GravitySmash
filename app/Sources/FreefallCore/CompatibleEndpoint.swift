import Foundation

/// A Chat Completions base URL. Keep the full path in the consent identity
/// and Keychain account because gateways may host several tenants.
public struct CompatibleEndpoint: Equatable, Sendable {
    public static let name = "OpenAI Compatible"
    public static let baseVariable = "FREEFALL_OPENAI_COMPATIBLE_BASE_URL"
    public static let keyVariable = "OPENAI_COMPATIBLE_API_KEY"
    public let base: String
    public var account: String { Self.keyVariable + "|" + base }
    public var recipient: String { "the compatible server at " + base }

    public init?(_ input: String) {
        var value = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.contains("\\"),
              var parts = URLComponents(string: value, encodingInvalidCharacters: false),
              let host = parts.host, !host.isEmpty, parts.user == nil, parts.password == nil,
              parts.query == nil, parts.fragment == nil,
              parts.port.map({ (1...65535).contains($0) }) ?? true,
              parts.scheme == "https" || (parts.scheme == "http" && Disclosure.isLoopback(host: host)),
              parts.url != nil else { return nil }
        parts.host = host.lowercased()
        guard let normalized = parts.string else { return nil }
        value = normalized
        while value.hasSuffix("/") { value.removeLast() }
        base = value
    }

    public func environment(read: (String) -> String?) -> [String: String] {
        var values = [Self.baseVariable: base]
        values[Self.keyVariable] = read(account)
        return values
    }
}
