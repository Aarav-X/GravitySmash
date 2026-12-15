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
        let stem = low.hasSuffix(".app") ? String(low.dropLast(4)) : low
        let want = stem + ".app"
        let dirs = appDirectories(home: home)
        for dir in dirs {
            if let hit = list(dir).first(where: { $0.lowercased() == want }) { return .app(path: dir + "/" + hit) }
        }
        // Unique trailing-word match for vendor-prefixed app names (e.g.
        // "Edge" -> "Microsoft Edge.app", "Chrome" -> "Google Chrome.app").
        // Refused when ambiguous (more than one matching .app).
        let queryTokens = words(stem)
        guard !queryTokens.isEmpty, stem.count >= 2 else { return nil }
        var matches: [String] = []
        for dir in dirs {
            for entry in list(dir) {
                let entryLow = entry.lowercased()
                guard entryLow.hasSuffix(".app") else { continue }
                let entryTokens = words(String(entryLow.dropLast(4)))
                guard entryTokens.count > queryTokens.count,
                      Array(entryTokens.suffix(queryTokens.count)) == queryTokens
                else { continue }
                matches.append(dir + "/" + entry)
                if matches.count > 1 { return nil }
            }
        }
        return matches.count == 1 ? .app(path: matches[0]) : nil
    }

    private static func words(_ text: String) -> [String] {
        text.split { $0 == " " || $0 == "-" || $0 == "_" }.map(String.init)
    }
}
