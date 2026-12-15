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
    /// Longest accepted request text, in characters. The popover field shows
    /// only part of a long line, so the cap stays at what a person can read
    /// in full before pressing Return. Longer text is cut here.
    public static let maxTextLength = 500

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

        // Parse the encoded query (components.query is already decoded, so
        // %26 would look like a separator) so a "+" counts as a space
        // (launchers build query strings that way) while %2B stays a plus.
        var text: String?
        var ignored: [String] = []
        var malformed = false
        for pair in (components.percentEncodedQuery ?? "").split(separator: "&", omittingEmptySubsequences: false) {
            let parts = pair.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false)
            let rawName = parts.first.map(String.init) ?? ""
            let name = rawName.replacingOccurrences(of: "+", with: " ").removingPercentEncoding ?? rawName
            if name == "text" {
                if text == nil {
                    let rawValue = parts.count > 1 ? String(parts[1]) : ""
                    if let decoded = rawValue.replacingOccurrences(of: "+", with: " ").removingPercentEncoding {
                        text = decoded
                    } else {
                        malformed = true
                    }
                }
            } else {
                ignored.append(name)
            }
        }
        if malformed { return .ignored("malformed URL") }
        guard let raw = text else { return .ignored("missing text") }
        // One visible line: control characters and line separators become
        // spaces, format characters (bidi overrides, zero-width marks, BOM)
        // are dropped, and whitespace runs collapse to a single space. What
        // the user sees in the field is what Return sends.
        let clean = visibleLine(raw)
        guard !clean.isEmpty else { return .ignored("empty text") }

        let truncated = clean.count > maxTextLength
        let capped = truncated ? String(clean.prefix(maxTextLength)) : clean
        return .ask(Ask(text: capped, ignoredParameters: ignored, truncated: truncated))
    }

    /// Collapse decoded text to the single line the ask field can show.
    static func visibleLine(_ raw: String) -> String {
        var scalars: [Unicode.Scalar] = []
        for scalar in raw.unicodeScalars {
            switch scalar.properties.generalCategory {
            case .control:
                scalars.append(" ")
            case .format:
                continue
            default:
                if scalar.value == 0x2028 || scalar.value == 0x2029 {
                    scalars.append(" ")
                } else {
                    scalars.append(scalar)
                }
            }
        }
        let flat = String(String.UnicodeScalarView(scalars))
        return flat.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
    }
}
