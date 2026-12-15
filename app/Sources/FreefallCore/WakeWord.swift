import Foundation

/// Hands-free listening: only a sentence that starts with "Freefall" is a
/// request. Pure, so what counts as addressed to Freefall is testable.
///
/// "Freefall, open gmail.com" -> command("open gmail.com")
/// "Hey Freefall" -> wakeOnly (the next sentence is the request)
/// "I fell free yesterday", "we tested Freefall today" -> notForUs
public enum WakeWord {
    public enum Heard: Equatable, Sendable {
        case notForUs
        case wakeOnly
        case command(String)
    }

    /// Words that may come before the wake word ("hey Freefall", "ok Freefall").
    static let fillers: Set<String> = ["hey", "hi", "ok", "okay", "so", "um", "uh", "oh"]

    public static func parse(_ text: String) -> Heard {
        let words = text.split(whereSeparator: { $0.isWhitespace }).map(String.init)
        var i = 0
        while i < words.count, i < 2, fillers.contains(norm(words[i])) { i += 1 }
        guard i < words.count else { return .notForUs }
        // Recognizers write it as "Freefall", "Free fall" or "Free-fall".
        let first = norm(words[i])
        if first == "freefall" {
            i += 1
        } else if first == "free", i + 1 < words.count, norm(words[i + 1]) == "fall" {
            i += 2
        } else {
            return .notForUs
        }
        let rest = words[i...].joined(separator: " ")
            .trimmingCharacters(in: CharacterSet(charactersIn: ",.:;!?-– ").union(.whitespaces))
        return rest.isEmpty ? .wakeOnly : .command(rest)
    }

    /// Does a partial transcript so far start with the wake word? (overlay hint)
    public static func addressed(_ partial: String) -> Bool {
        parse(partial) != .notForUs
    }

    static func norm(_ word: String) -> String {
        word.lowercased().filter { $0.isLetter }
    }
}
