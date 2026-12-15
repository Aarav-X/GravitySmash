import Foundation
import Testing
@testable import FreefallCore

/// `menu "File > Export as PDF…"` (issue #130): the parser and the matcher
/// that finds the item in a menu bar. Offline: plain values, no app.
@Suite struct MenuCommandTests {
    struct Item: MenuNode {
        var menuTitle: String
        var menuEnabled = true
        var menuChildren: [Item] = []
    }

    /// File (Send…, Export > As Text / As PDF…, Print… disabled, a separator),
    /// Edit (Clear Results), View disabled.
    let bar: [Item] = [
        Item(menuTitle: "Apple", menuChildren: [Item(menuTitle: "About This Mac")]),
        Item(menuTitle: "File", menuChildren: [
            Item(menuTitle: "Send…"),
            Item(menuTitle: "Export", menuChildren: [Item(menuTitle: "As Text"), Item(menuTitle: "As PDF...")]),
            Item(menuTitle: ""),
            Item(menuTitle: "Print…", menuEnabled: false),
        ]),
        Item(menuTitle: "Edit", menuChildren: [Item(menuTitle: "Clear Results"), Item(menuTitle: "Copy")]),
        Item(menuTitle: "View", menuEnabled: false, menuChildren: [Item(menuTitle: "Zoom In")]),
    ]

    @Test func parses() throws {
        #expect(CommandParser.parse(#"menu "File > Export as PDF…""#)?.command == .menu(path: ["File", "Export as PDF…"]))
        #expect(CommandParser.parse(#"menu "Edit>Clear Results""#)?.command == .menu(path: ["Edit", "Clear Results"]))
        #expect(CommandParser.parse(#"- menu: "View > Zoom In""#)?.command == .menu(path: ["View", "Zoom In"]))
        for bad in [#"menu "File""#, #"menu "File >  > X""#, #"menu """#, #"menu "A>B>C>D>E>F>G""#] {
            let r = CommandParser.parse(bad)
            #expect(r != nil && r?.command == nil, "\(bad) is rejected, not prose")
        }
        #expect(CommandParser.parse("Menu bar is at the top") == nil)  // prose
        let c = Command.menu(path: ["Edit", "Clear Results"])
        #expect(c.verb == "menu" && c.isMutating && !c.isGuideSafe && c.point == nil)
        var held = HeldState()
        #expect(try EventPlanner.plan(c, mapping: nil, held: &held).isEmpty)  // no input events
    }

    @Test func pathRuleMatchesThePythonParser() {
        // Same limits as menu_path in src/freefall/commands.py.
        #expect(CommandParser.menuPath("A > B") == ["A", "B"])
        #expect(CommandParser.menuPath(Array(repeating: "x", count: 6).joined(separator: ">"))?.count == 6)
        #expect(CommandParser.menuPath(Array(repeating: "x", count: 7).joined(separator: ">")) == nil)
        #expect(CommandParser.menuPath("A > " + String(repeating: "b", count: 200)) == nil)
        #expect(CommandParser.menuPath("A >\tB") == nil)  // control character
    }

    @Test func findsItemsCaseInsensitivelyIgnoringTheEllipsis() {
        guard case .found(let i, let path) = MenuBar.resolve(["file", "send"], in: bar) else { Issue.record("no hit"); return }
        #expect(i.menuTitle == "Send…" && path == ["File", "Send…"])
        guard case .found(_, let p2) = MenuBar.resolve(["File", "Export", "as pdf…"], in: bar) else { Issue.record("no hit"); return }
        #expect(p2 == ["File", "Export", "As PDF..."])
        guard case .found(_, let p3) = MenuBar.resolve(["Edit", "  Clear   Results "], in: bar) else { Issue.record("no hit"); return }
        #expect(p3 == ["Edit", "Clear Results"])
    }

    @Test func aWrongNameReturnsTheClosestNamesAndPressesNothing() {
        let r = MenuBar.resolve(["File", "Exprot", "As Text"], in: bar)
        guard case .notFound(let at, let missing, let closest) = r else { Issue.record("expected notFound"); return }
        #expect(at == ["File"] && missing == "Exprot" && closest.first == "Export")
        #expect(MenuBar.error(r)?.hasPrefix("menu_not_found: File > Exprot; closest: Export") == true)
        // A near name is never pressed: only exact (normalized) matches count.
        guard case .notFound = MenuBar.resolve(["Edit", "Clear"], in: bar) else { Issue.record("prefix pressed"); return }
        guard case .notFound(_, _, let none) = MenuBar.resolve(["Window", "Zoom"], in: bar) else { Issue.record("expected notFound"); return }
        #expect(none.isEmpty)  // nothing close at the top level
    }

    @Test func aSubmenuIsNotPressedAndListsItsItems() {
        // Found live: the model wrote `menu "File > Export"`, which only opens
        // the submenu, and it came back ok. Now it names the items instead.
        let r = MenuBar.resolve(["File", "Export"], in: bar)
        guard case .submenu(let path, let items) = r else { Issue.record("expected submenu"); return }
        #expect(path == ["File", "Export"] && items == ["As Text", "As PDF..."])
        #expect(MenuBar.error(r) == "menu_submenu: File > Export; items: As Text, As PDF...")
    }

    @Test func disabledItemsAndMenusAreRefused() {
        let r = MenuBar.resolve(["File", "Print"], in: bar)
        guard case .disabled(let path) = r else { Issue.record("expected disabled"); return }
        #expect(path == ["File", "Print…"])
        #expect(MenuBar.error(r) == "menu_disabled: File > Print…")
        guard case .disabled(let p2) = MenuBar.resolve(["View", "Zoom In"], in: bar) else { Issue.record("expected disabled"); return }
        #expect(p2 == ["View"])  // a disabled menu on the way stops it
    }

    @Test func inspectMenuParsesAndNeverActs() throws {
        #expect(CommandParser.parse("inspect menu")?.command == .inspectMenu)
        #expect(CommandParser.parse("inspect 1 2 3 4")?.command == .inspect(x: 1, y: 2, w: 3, h: 4))
        let c = Command.inspectMenu
        #expect(!c.isMutating && !c.isGuideSafe)
        var held = HeldState()
        #expect(try EventPlanner.plan(c, mapping: nil, held: &held).isEmpty)
    }

    @Test func listingNamesEveryMenuAndSubmenuWithoutTheAppleMenu() {
        let text = MenuBar.listing(bar)
        #expect(text == "File: Send…; Export > [As Text, As PDF...]; Print… (disabled) | Edit: Clear Results; Copy | View (disabled): Zoom In")
        #expect(MenuBar.listing(bar, maxChars: 20).count == 20)  // capped
    }

    /// TextEdit's app menu (Services) and File > Open Recent are long: every menu still makes the list,
    /// and recent file names never do.
    @Test func longMenusDoNotPushLaterMenusOutOfTheListing() {
        let services = (1...80).map { Item(menuTitle: "Service number \($0)") }
        let real: [Item] = [
            Item(menuTitle: "TextEdit", menuChildren: [Item(menuTitle: "Services", menuChildren: services)]),
            Item(menuTitle: "File", menuChildren: [
                Item(menuTitle: "Open Recent", menuChildren: [Item(menuTitle: "secret-plan.txt")]),
                Item(menuTitle: "Edit", menuChildren: (1...60).map { Item(menuTitle: "Long item \($0)") }),
            ]),
            Item(menuTitle: "Format", menuChildren: [
                Item(menuTitle: "Font", menuChildren: (1...40).map { Item(menuTitle: "Font option \($0)") }),
                Item(menuTitle: "Make Plain Text"),
            ]),
            Item(menuTitle: "Help", menuChildren: [Item(menuTitle: "TextEdit Help")]),
        ]
        let text = MenuBar.listing(real)
        #expect(text.count <= 2_000)
        #expect(text.contains("Font option 6, …]; Make Plain Text") && !text.contains("Font option 7"))
        #expect(text.contains("Help: TextEdit Help"))
        #expect(text.contains("Services > […]") && !text.contains("Service number"))
        #expect(text.contains("Open Recent > […]") && !text.contains("secret-plan"))
    }

    @Test func separatorsAndLongNamesStayOutOfErrors() {
        // The separator (no title) is never matched or suggested.
        guard case .notFound(_, _, let closest) = MenuBar.resolve(["File", ""], in: bar) else { Issue.record("expected notFound"); return }
        #expect(!closest.contains(""))
        let long = String(repeating: "x", count: 100)
        let r = MenuBar.resolve(["File", long], in: bar)
        #expect((MenuBar.error(r)?.count ?? 0) < 120)  // app text is kept short
    }
}
