import Foundation
import Testing
@testable import FreefallCore

/// `open "name"`: the line instant commands send for "open Safari" and
/// "open the Downloads folder" (src/freefall/instant.py).
@Suite struct OpenCommandTests {
    @Test func parses() throws {
        #expect(CommandParser.parse("open \"Safari\"")?.command == .open(target: "Safari"))
        #expect(CommandParser.parse("open \"~/Projects\"")?.command == .open(target: "~/Projects"))
        #expect(CommandParser.parse("open \"\"")?.command == nil)
        #expect(CommandParser.parse("Open the app and click Send") == nil)  // prose
        let c = Command.open(target: "Safari")
        #expect(c.verb == "open" && c.isMutating && c.point == nil)
        var held = HeldState()
        #expect(try EventPlanner.plan(c, mapping: nil, held: &held).isEmpty)  // no input events
    }

    let home = "/Homes/me"
    let folders: Set<String> = ["/Homes/me", "/Homes/me/Downloads", "/Homes/me/Desktop", "/Homes/me/Projects", "/Applications"]
    let apps: [String: [String]] = [
        "/Applications": ["Safari.app", "Visual Studio Code.app", "Notes.txt"],
        "/System/Applications": ["System Settings.app", "Notes.app"],
        "/System/Applications/Utilities": ["Terminal.app"],
    ]

    func resolve(_ name: String) -> OpenTarget? {
        OpenTarget.resolve(name, home: home, isFolder: { folders.contains($0) }, list: { apps[$0] ?? [] })
    }

    @Test func resolvesFoldersAndApps() {
        #expect(resolve("downloads") == .folder(path: "/Homes/me/Downloads"))
        #expect(resolve("Desktop") == .folder(path: "/Homes/me/Desktop"))
        #expect(resolve("home") == .folder(path: "/Homes/me"))
        #expect(resolve("applications") == .folder(path: "/Applications"))
        #expect(resolve("~/Projects") == .folder(path: "/Homes/me/Projects"))
        #expect(resolve("~") == .folder(path: "/Homes/me"))
        #expect(resolve("safari") == .app(path: "/Applications/Safari.app"))
        #expect(resolve("visual studio code") == .app(path: "/Applications/Visual Studio Code.app"))
        #expect(resolve("System Settings") == .app(path: "/System/Applications/System Settings.app"))
        #expect(resolve("terminal.app") == .app(path: "/System/Applications/Utilities/Terminal.app"))
        #expect(resolve("Notes") == .app(path: "/System/Applications/Notes.app"))  // never Notes.txt
    }

    @Test func refusesFilesMissingThingsAndTraversal() {
        #expect(resolve("Nonexistent") == nil)
        #expect(resolve("") == nil)
        #expect(resolve("~/Projects/../../../etc") == nil)  // standardized, not a known folder
        #expect(resolve("/etc/passwd") == nil)  // only plain folders, never files
        #expect(resolve("~/Downloads/../Desktop") == .folder(path: "/Homes/me/Desktop"))
        #expect(resolve("Utilities/Terminal") == nil)  // app names have no slash
        #expect(resolve("~someone") == nil)
    }

    /// Names from a real Mac (review of this change): only the last words of
    /// one app's name, never a short, numeric or generic first word.
    let installed: [String: [String]] = [
        "/Applications": ["Google Chrome.app", "Visual Studio Code.app", "Microsoft Word.app", "Microsoft Excel.app",
                          "Code URL Handler.app", "pgAdmin 4.app", "CyberGhost VPN.app", "PDF Expert.app",
                          "zoom.us.app", "Adobe Reader.app", "Foxit Reader.app"],
        "/System/Applications": ["VoiceMemos.app", "FindMy.app", "Mission Control.app", "QuickTime Player.app",
                                 "App Store.app"],
        "/System/Applications/Utilities": ["Script Editor.app", "Print Center.app"],
        "/Homes/me/Applications": ["Chrome Remote Desktop.app"],
    ]

    func exact(_ name: String) -> OpenTarget? {
        OpenTarget.resolve(name, home: home, isFolder: { _ in false }, list: { installed[$0] ?? [] })
    }

    func guess(_ name: String) -> OpenTarget? {
        OpenTarget.resolveByLastWords(name, home: home, list: { installed[$0] ?? [] })
    }

    @Test func namesWithoutSpacesOrWithPunctuationAreExact() {
        #expect(exact("voice memos") == .app(path: "/System/Applications/VoiceMemos.app"))
        #expect(exact("Find My") == .app(path: "/System/Applications/FindMy.app"))
        #expect(exact("google chrome.") == .app(path: "/Applications/Google Chrome.app"))
        #expect(exact("chrome") == nil)  // not exact: only resolveByLastWords may guess
    }

    @Test func resolvesTheLastWordsOfOneAppName() {
        #expect(guess("chrome") == .app(path: "/Applications/Google Chrome.app"))  // Chrome Remote Desktop starts with it
        #expect(guess("chrome.") == .app(path: "/Applications/Google Chrome.app"))
        #expect(guess("word") == .app(path: "/Applications/Microsoft Word.app"))
        #expect(guess("Excel") == .app(path: "/Applications/Microsoft Excel.app"))
        #expect(guess("studio code") == .app(path: "/Applications/Visual Studio Code.app"))
        #expect(guess("code") == .app(path: "/Applications/Visual Studio Code.app"))  // never Code URL Handler: "code" is not its end
        #expect(guess("zoom") == .app(path: "/Applications/zoom.us.app"))
    }

    @Test func shortNumericFirstAndAmbiguousWordsOpenNothing() {
        #expect(guess("code url") == nil)  // first words, not the end
        #expect(guess("url") == nil)
        for word in ["control", "center", "player", "editor", "store", "vpn"] {
            #expect(guess(word) == nil, "\(word)")  // generic: the end of an app's name, but no name
        }
        #expect(guess("4") == nil)
        #expect(guess("pdf") == nil)
        #expect(guess("microsoft") == nil)
        #expect(guess("reader") == nil)  // Adobe Reader and Foxit Reader: no guess between two
        #expect(guess("wor") == nil)  // whole words only
        #expect(guess("vs") == nil)  // fewer than 3 letters
        #expect(guess("Visual Studio Code") == nil)  // the whole name is resolve's job
    }

    @Test func resolvesWebPagesAndOnlyWebPages() {
        #expect(resolve("gmail.com") == .url("https://gmail.com"))
        #expect(resolve("mail.google.com/mail/u/0") == .url("https://mail.google.com/mail/u/0"))
        #expect(resolve("https://example.org/x?y=1") == .url("https://example.org/x?y=1"))
        #expect(resolve("http://localhost:3000") == .url("http://localhost:3000"))
        #expect(resolve("localhost:3000/app") == .url("http://localhost:3000/app"))  // dev servers: http
        #expect(resolve("https://localhost:8443") == .url("https://localhost:8443"))
        #expect(resolve("file:///etc/passwd") == nil)
        #expect(resolve("javascript:alert(1)") == nil)
        #expect(resolve("slack://open") == nil)
        #expect(resolve("https://user:pw@example.org") == nil)
        #expect(resolve("Notes.app") == .app(path: "/System/Applications/Notes.app"))  // an app, not a site
        #expect(resolve("readme.txt") == nil)  // a file name, not a site
        #expect(resolve("report.pdf") == nil)
        #expect(resolve("example.io") == .url("https://example.io"))
        #expect(exact("zoom.us") == .app(path: "/Applications/zoom.us.app"))  // an installed app, not the site
    }
}
