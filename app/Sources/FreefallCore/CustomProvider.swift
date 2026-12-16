import Foundation

/// Configuration for the app's custom OpenAI-compatible planner.
public enum CustomProvider {
    public static let name = "Custom"
    public static let vendor = "openai-compatible"
    public static let keyAccount = "OPENAI_COMPATIBLE_API_KEY"
    public static let baseURLEnvironment = "FREEFALL_OPENAI_COMPATIBLE_BASE_URL"
    public static let defaultBaseURL = "http://localhost:8000/v1"

    public static func normalizedBaseURL(_ value: String) -> String {
        var url = value.trimmingCharacters(in: .whitespacesAndNewlines)
        while url.hasSuffix("/") { url.removeLast() }
        return url
    }

    public static func environment(baseURL: String) -> [String: String] {
        let url = normalizedBaseURL(baseURL)
        return url.isEmpty ? [:] : [baseURLEnvironment: url]
    }

    public static func issue(baseURL: String, model: String, allowCleartext: Bool = false) -> String? {
        let url = normalizedBaseURL(baseURL)
        guard !url.isEmpty else { return "Enter the base URL of your OpenAI-compatible server." }
        guard KeyCheck.brainAllows(baseURL: url, allowCleartext: allowCleartext) else {
            return "Enter an http:// or https:// base URL without credentials. Remote servers must use HTTPS."
        }
        guard !model.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return "Enter the model name expected by your server."
        }
        return nil
    }
}
