import Foundation

/// One item of a menu bar, a menu or a submenu, as the matcher sees it.
/// The client adapts the target app's AXMenuBar to this; tests use plain
/// values, so the matching rules run without any app.
public protocol MenuNode {
    var menuTitle: String { get }
    var menuEnabled: Bool { get }
    /// The items one level down (a menu bar title's menu, a submenu's items).
    var menuChildren: [Self] { get }
}

/// `menu "File > Export as PDF…"`: find the item by its path.
///
/// Each item is matched case-insensitively, with whitespace collapsed and a
/// trailing ellipsis (`…` or `...`) ignored, so `Export as PDF` matches
/// `Export as PDF…`. Only exact matches count: a near name is offered back
/// to the model as one of the closest names, never pressed.
public enum MenuBar {
    public enum Resolution<Node: MenuNode> {
        /// The item to press and the path as the app names it.
        case found(Node, path: [String])
        /// Nothing at `depth` has that name. `closest`: up to three names at
        /// that level, best first; `at` the path that did match before it.
        case notFound(at: [String], missing: String, closest: [String])
        /// The item (or a menu on the way to it) is greyed out.
        case disabled(path: [String])
        /// The path ends at a submenu, not an item that does something:
        /// pressing it would only open the submenu. `items` are its names.
        case submenu(path: [String], items: [String])
    }

    public static func normalize(_ s: String) -> String {
        var t = s.lowercased().split(whereSeparator: \.isWhitespace).joined(separator: " ")
        for suffix in ["…", "..."] where t.hasSuffix(suffix) {
            t = String(t.dropLast(suffix.count)).trimmingCharacters(in: .whitespaces)
        }
        return t
    }

    public static func resolve<Node: MenuNode>(_ path: [String], in bar: [Node]) -> Resolution<Node> {
        var level = bar
        var matched: [String] = []
        for (i, want) in path.enumerated() {
            let key = normalize(want)
            let named = level.filter { !$0.menuTitle.isEmpty }
            guard let hit = named.first(where: { normalize($0.menuTitle) == key }) else {
                return .notFound(at: matched, missing: want, closest: closest(want, in: named.map(\.menuTitle)))
            }
            matched.append(hit.menuTitle)
            if !hit.menuEnabled { return .disabled(path: matched) }
            if i == path.count - 1 {
                let items = hit.menuChildren.map(\.menuTitle).filter { !$0.isEmpty }
                return items.isEmpty ? .found(hit, path: matched) : .submenu(path: matched, items: Array(items.prefix(8)))
            }
            level = hit.menuChildren
        }
        return .notFound(at: matched, missing: path.last ?? "", closest: [])  // empty path: the parser never sends one
    }

    /// Up to `limit` names, best first: names that contain the wanted words
    /// (or are contained in them), then by edit distance. Names further than
    /// half their length away are left out.
    public static func closest(_ want: String, in names: [String], limit: Int = 3) -> [String] {
        let w = normalize(want)
        var seen = Set<String>()
        let scored: [(String, Int)] = names.compactMap { name in
            let n = normalize(name)
            guard !n.isEmpty, seen.insert(n).inserted else { return nil }
            if !w.isEmpty && (n.contains(w) || w.contains(n)) { return (name, 0) }
            let d = distance(w, n)
            return d <= max(2, max(w.count, n.count) / 2) ? (name, d) : nil
        }
        return scored.sorted { $0.1 < $1.1 }.prefix(limit).map(\.0)
    }

    /// Levenshtein distance on characters.
    static func distance(_ a: String, _ b: String) -> Int {
        let a = Array(a), b = Array(b)
        if a.isEmpty { return b.count }
        if b.isEmpty { return a.count }
        var prev = Array(0...b.count)
        var cur = [Int](repeating: 0, count: b.count + 1)
        for i in 1...a.count {
            cur[0] = i
            for j in 1...b.count {
                cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] == b[j - 1] ? 0 : 1))
            }
            swap(&prev, &cur)
        }
        return prev[b.count]
    }

    /// The error a client sends back for a path that did not resolve:
    /// `menu_not_found: File > Exprot; closest: Export…, Export as PDF…`.
    public static func error<Node: MenuNode>(_ r: Resolution<Node>) -> String? {
        switch r {
        case .found:
            return nil
        case .notFound(let at, let missing, let closest):
            let where_ = (at + [missing]).map(short).joined(separator: " > ")
            let hint = closest.isEmpty ? "" : "; closest: " + closest.map(short).joined(separator: ", ")
            return "menu_not_found: \(where_)\(hint)"
        case .disabled(let path):
            return "menu_disabled: \(path.map(short).joined(separator: " > "))"
        case .submenu(let path, let items):
            return "menu_submenu: \(path.map(short).joined(separator: " > ")); items: \(items.map(short).joined(separator: ", "))"
        }
    }

    /// `inspect menu`: the menu bar as one text for the brain, three levels
    /// deep (title, items, submenu items), at most `maxChars`.
    /// `File: Send…; Export > [As Text, As PDF…]; Print… (disabled) | Edit: …`
    /// The Apple menu is left out: it is the same in every app.
    /// Submenus listed by name only: system-wide services, and recent file names the user did not ask to share.
    static let unlisted: Set<String> = ["services", "open recent"]
    /// A submenu shows its first few items; `menu_submenu` lists more when the model picks it.
    static let maxSubmenuItems = 6

    public static func listing<Node: MenuNode>(_ bar: [Node], maxChars: Int = 2_000) -> String {
        func name(_ n: Node) -> String { short(n.menuTitle) + (n.menuEnabled ? "" : " (disabled)") }
        let menus = bar.filter { !$0.menuTitle.isEmpty && $0.menuTitle != "Apple" }.map { menu -> String in
            let items = menu.menuChildren.filter { !$0.menuTitle.isEmpty }.map { item -> String in
                let sub = item.menuChildren.filter { !$0.menuTitle.isEmpty }
                if sub.isEmpty { return name(item) }
                if unlisted.contains(normalize(item.menuTitle)) { return "\(name(item)) > […]" }
                let shown = sub.prefix(maxSubmenuItems).map(name) + (sub.count > maxSubmenuItems ? ["…"] : [])
                return "\(name(item)) > [\(shown.joined(separator: ", "))]"
            }
            return "\(name(menu)): \(items.joined(separator: "; "))"
        }
        // Every menu gets a fair share, so a long first menu cannot push the others out of the list.
        // Room a short menu leaves goes to the longer ones (shortest first).
        var room = maxChars - 3 * max(0, menus.count - 1), left = menus.count
        var cap = [Int](repeating: 0, count: menus.count)
        for i in menus.indices.sorted(by: { menus[$0].count < menus[$1].count }) {
            cap[i] = max(40, min(menus[i].count, room / max(1, left)))
            room -= cap[i]; left -= 1
        }
        let all = menus.indices.map { i in
            menus[i].count > cap[i] ? String(menus[i].prefix(cap[i] - 1)) + "…" : menus[i]
        }.joined(separator: " | ")
        return all.count > maxChars ? String(all.prefix(maxChars - 1)) + "…" : all
    }

    /// Menu names are the app's text: kept short in what goes to the brain.
    public static func short(_ s: String) -> String { s.count > 60 ? String(s.prefix(59)) + "…" : s }
}
