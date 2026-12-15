import Foundation

/// Parser for links that open Freefall with a request typed into the ask field.
///
///     freefall://ask?text=open%20my%20calendar
///
/// Parsing only turns a URL into the text to place in the field. Nothing here
/// submits a task, connects to the brain or changes app state: the app fills
/// the field and the user still has to press Return.
public enum AppLink {
    public static let scheme = "freefall"
    public static let askHost = "ask"
    /// Longest accepted request text, in characters. Longer text is cut here.
    public static let maxTextLength = 4000

    public struct Ask: Equatable, Sendable {
        public let text: String
        /// Query parameters other than `text`, ignored and kept for a log line.
        public let ignoredParameters: [String]
        /// True when the decoded text was longer than `maxTextLength`.
        public let truncated: Bool

        public init(text: String, ignoredParameters: [String] = [], truncated: Bool = false) {
            self.text = text
            self.ignoredParameters = ignoredParameters
            self.truncated = truncated
        }

        /// Short, single-line notes for ignored parameters or a cap, safe to log.
        public var notes: [String] {
            var out: [String] = []
            if !ignoredParameters.isEmpty {
                let names = ignoredParameters.prefix(5).map(Self.logName)
                let more = ignoredParameters.count - names.count
                let plural = ignoredParameters.count == 1 ? "" : "s"
                out.append("ignored link parameter\(plural): " + names.joined(separator: ", ")
                    + (more > 0 ? " (+\(more) more)" : ""))
            }
            if truncated { out.append("link text truncated to \(maxTextLength) characters") }
            return out
        }

        private static func logName(_ raw: String) -> String {
            let flat = raw.components(separatedBy: .controlCharacters).joined(separator: " ")
            return flat.isEmpty ? "(empty)" : String(flat.prefix(32))
        }
    }

    public enum Outcome: Equatable, Sendable {
        case ask(Ask)
        /// The link did not ask to fill the field. The reason is safe to log.
        case ignored(String)
    }

    /// Parse a URL delivered by macOS. Unknown hosts, paths and schemes are ignored.
    public static func parse(_ url: URL) -> Outcome {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return .ignored("malformed URL")
        }
        return parse(components)
    }

    /// Parse a raw link string. Malformed strings are ignored, never trapped.
    public static func parse(_ string: String) -> Outcome {
        guard let components = URLComponents(string: string) else {
            return .ignored("malformed URL")
        }
        return parse(components)
    }

    private static func parse(_ components: URLComponents) -> Outcome {
        guard let urlScheme = components.scheme?.lowercased(), urlScheme == scheme else {
            return .ignored("unsupported scheme")
        }
        guard let host = components.host?.lowercased(), !host.isEmpty else {
            return .ignored("missing host")
        }
        guard host == askHost else { return .ignored("unknown host") }
        guard components.path.isEmpty || components.path == "/" else {
            return .ignored("unknown path")
        }

        var text: String?
        var ignored: [String] = []
        for item in components.queryItems ?? [] {
            if item.name == "text" {
                if text == nil { text = item.value ?? "" }
            } else {
                ignored.append(item.name)
            }
        }
        guard let raw = text else { return .ignored("missing text") }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return .ignored("empty text") }

        let truncated = trimmed.count > maxTextLength
        let capped = truncated ? String(trimmed.prefix(maxTextLength)) : trimmed
        return .ask(Ask(text: capped, ignoredParameters: ignored, truncated: truncated))
    }
}
