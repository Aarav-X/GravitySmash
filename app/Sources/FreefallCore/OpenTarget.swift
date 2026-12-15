import Foundation

/// What `open "name"` means on this Mac: a plain folder, an app or a web page.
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
    /// An http(s) page; `browser` is the app to show it in (nil = default browser).
    case url(String, browser: String? = nil)

    /// "gmail.com", "mail.google.com/mail" or "https://example.org/x" as an
    /// https or http URL; nil for anything else. Other schemes (file:,
    /// javascript:, custom app links) are never opened this way.
    static let fileExtensions: Set<String> = [
        "txt", "md", "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "key", "pages", "numbers", "rtf", "csv",
        "json", "xml", "png", "jpg", "jpeg", "gif", "heic", "svg", "mp3", "mp4", "mov", "wav", "zip", "gz", "tar",
        "dmg", "pkg", "log", "py", "js", "ts", "swift", "rs", "go", "sh", "html", "htm",
    ]

    public static func webURL(_ text: String) -> String? {
        let n = text.trimmingCharacters(in: .whitespaces)
        guard !n.isEmpty, !n.contains(where: { $0.isWhitespace }) else { return nil }
        let low = n.lowercased()
        let full: String
        if low.hasPrefix("https://") || low.hasPrefix("http://") {
            full = n
        } else if low.contains("://") || low.hasPrefix("/") || low.hasPrefix("~") || low.hasSuffix(".app") {
            return nil
        } else {
            // "readme.txt" or "report.pdf" is a file someone named, not a site.
            if !n.contains("/"), let ext = low.split(separator: ".").last, fileExtensions.contains(String(ext)) { return nil }
            // A local dev server rarely speaks https.
            let local = low == "localhost" || low.hasPrefix("localhost:") || low.hasPrefix("localhost/")
            full = (local ? "http://" : "https://") + n
        }
        guard let c = URLComponents(string: full), let scheme = c.scheme?.lowercased(),
              scheme == "https" || scheme == "http", c.user == nil, c.password == nil,
              let host = c.host?.lowercased(), !host.isEmpty else { return nil }
        // A host name with a real-looking top-level domain, or localhost.
        let labels = host.split(separator: ".", omittingEmptySubsequences: false)
        if host != "localhost" {
            guard labels.count >= 2, labels.allSatisfy({ !$0.isEmpty }),
                  let tld = labels.last, (2...24).contains(tld.count), tld.allSatisfy({ $0.isLetter }),
                  host.allSatisfy({ $0.isLetter || $0.isNumber || $0 == "-" || $0 == "." }) else { return nil }
        }
        return c.string
    }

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
        // A slash or a scheme is never part of an app name: a web page or nothing.
        if n.contains("/") || n.contains(":") { return webURL(n).map { .url($0) } }
        let want = low.hasSuffix(".app") ? low : low + ".app"
        for dir in appDirectories(home: home) {
            if let hit = list(dir).first(where: { $0.lowercased() == want }) { return .app(path: dir + "/" + hit) }
        }
        // The same name without its spaces or punctuation: "voice memos" is
        // VoiceMemos.app, "find my" is FindMy.app, "chrome." is "chrome".
        let compact = squeeze(stem(n))
        guard !compact.isEmpty else { return nil }
        for dir in appDirectories(home: home) {
            if let hit = list(dir).first(where: { $0.lowercased().hasSuffix(".app") && squeeze(stem($0)) == compact }) {
                return .app(path: dir + "/" + hit)
            }
        }
        // "gmail.com": an app name ("draw.io", "zoom.us") wins above, then the web.
        return webURL(n).map { .url($0) }
    }

    /// A best guess for a name no app has exactly, so callers try it last
    /// (after exact names and running apps): the spoken words are the last
    /// words of exactly one app's name ("chrome" is Google Chrome, "word" is
    /// Microsoft Word, "studio code" is Visual Studio Code), or the part
    /// before the dot of a dotted name ("zoom" is zoom.us). Short, numeric or
    /// generic words never match alone ("4", "vs", "player" for QuickTime
    /// Player), and when two apps fit it opens nothing.
    public static func resolveByLastWords(_ name: String, home: String, list: (String) -> [String]) -> OpenTarget? {
        let query = words(stem(name))
        guard !query.isEmpty, !query.contains(where: { $0.contains("/") }),
              query.joined().filter({ $0.isLetter }).count >= 3,
              !query.allSatisfy({ $0.allSatisfy(\.isNumber) }),
              !(query.count == 1 && generic.contains(query[0])) else { return nil }
        var found: [String] = []
        for dir in appDirectories(home: home) {
            for entry in list(dir) where entry.lowercased().hasSuffix(".app") {
                let base = stem(entry)
                let all = words(base)
                let beforeDot = base.contains(".") ? words(String(base.split(separator: ".")[0])) : []
                guard all.count > query.count, all.suffix(query.count).elementsEqual(query) || beforeDot == query else { continue }
                if !found.contains(where: { $0.hasSuffix("/" + entry) }) { found.append(dir + "/" + entry) }
            }
        }
        return found.count == 1 ? .app(path: found[0]) : nil
    }

    /// Words that end many app names but say nothing about which app.
    static let generic: Set<String> = [
        "app", "apps", "assistant", "browser", "center", "centre", "client", "control", "editor", "expert",
        "handler", "helper", "launcher", "manager", "player", "pro", "reader", "settings", "store", "studio",
        "tool", "tools", "uninstaller", "updater", "utility", "viewer", "vpn",
    ]

    /// Lowercased, without ".app" and surrounding punctuation.
    static func stem(_ s: String) -> String {
        var t = s.lowercased().trimmingCharacters(in: .whitespaces)
        if t.hasSuffix(".app") { t.removeLast(4) }
        return t.trimmingCharacters(in: CharacterSet(charactersIn: ".,!?;:'\"").union(.whitespaces))
    }

    /// Words split on spaces, dots, dashes and underscores.
    static func words(_ s: String) -> [String] {
        s.split(whereSeparator: { $0.isWhitespace || $0 == "." || $0 == "-" || $0 == "_" }).map(String.init)
    }

    static func squeeze(_ s: String) -> String { s.filter { $0.isLetter || $0.isNumber } }
}
