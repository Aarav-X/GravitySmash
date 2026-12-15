import Foundation

/// What `open "name"` means on this Mac: a plain folder or an app.
///
/// Pure: the file system is injected, so tests need no real apps. Paths
/// resolve only to existing plain folders (never a file, a package or a
/// program); names resolve to a well-known home folder ("downloads",
/// "desktop") or to `<name>.app` in the usual application folders,
/// case-insensitively. The client opens folders in Finder and apps with
/// NSWorkspace; nothing here launches anything.
public enum OpenTarget: Equatable, Sendable {
    case folder(path: String)
    case app(path: String)

    /// Spoken folder names -> path under the home folder ("" = home itself),
    /// or an absolute path.
    public static let folders: [String: String] = [
        "home": "", "home folder": "", "desktop": "Desktop", "documents": "Documents", "downloads": "Downloads",
        "pictures": "Pictures", "music": "Music", "movies": "Movies", "public": "Public",
        "applications": "/Applications",
    ]

    public static func appDirectories(home: String) -> [String] {
        ["/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities",
         home + "/Applications"]
    }

    /// - Parameters:
    ///   - isFolder: true when `path` is an existing plain folder (not a package).
    ///   - list: the entry names of a directory.
    public static func resolve(_ name: String, home: String, isFolder: (String) -> Bool,
                               list: (String) -> [String]) -> OpenTarget? {
        let n = name.trimmingCharacters(in: .whitespaces)
        guard !n.isEmpty, !n.contains("\0") else { return nil }
        if n.hasPrefix("/") || n == "~" || n.hasPrefix("~/") {
            let raw = n.hasPrefix("~") ? home + n.dropFirst() : n
            let path = (raw as NSString).standardizingPath
            return isFolder(path) ? .folder(path: path) : nil
        }
        let low = n.lowercased()
        if let sub = folders[low] {
            let path = sub.hasPrefix("/") ? sub : sub.isEmpty ? home : home + "/" + sub
            if isFolder(path) { return .folder(path: path) }
        }
        guard !n.contains("/") else { return nil }
        let want = low.hasSuffix(".app") ? low : low + ".app"
        let dirs = appDirectories(home: home)
        for dir in dirs {
            if let hit = list(dir).first(where: { $0.lowercased() == want }) { return .app(path: dir + "/" + hit) }
        }
        // Fallback for common short spoken names ("brave" -> "Brave Browser.app",
        // "chrome" -> "Google Chrome.app"): match a whole word inside an installed
        // .app bundle name when unambiguous.
        let stem = low.hasSuffix(".app") ? String(low.dropLast(4)) : low
        if stem.count >= 3 {
            let queryWords = stem.split(whereSeparator: { $0 == " " || $0 == "-" || $0 == "_" })
            var prefixHits: [String] = []
            var wordHits: [String] = []
            for dir in dirs {
                for entry in list(dir) where entry.lowercased().hasSuffix(".app") {
                    let base = String(entry.dropLast(4)).lowercased()
                    let words = base.split(whereSeparator: { $0 == " " || $0 == "-" || $0 == "_" })
                    if base.hasPrefix(stem + " ") || words.starts(with: queryWords) {
                        prefixHits.append(dir + "/" + entry)
                    } else if queryWords.count == 1 && words.contains(queryWords[0]) {
                        wordHits.append(dir + "/" + entry)
                    }
                }
            }
            if prefixHits.count == 1 { return .app(path: prefixHits[0]) }
            if prefixHits.isEmpty && wordHits.count == 1 { return .app(path: wordHits[0]) }
        }
        return nil
    }
}
