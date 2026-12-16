import Foundation
import Testing
@testable import FreefallCore

@Suite struct NeverTouchTests {
    @Test func suggestsSensitiveAppsAndNormalizesBundleIDs() {
        let names = Set(NeverTouchApps.suggestions.map(\.name))
        #expect(names.contains("1Password"))
        #expect(names.contains("1Password 7"))
        #expect(names.contains("Bitwarden"))
        #expect(names.contains("KeePassXC"))
        #expect(names.contains("Passwords"))
        #expect(names.contains("Keychain Access"))
        #expect(NeverTouchApps.suggestions.contains { $0.bundleID == "com.apple.Passwords" })

        #expect(NeverTouchApps.normalize("  COM.Apple.Passwords \n") == "com.apple.passwords")
        let ids: Set<String> = [" Com.Apple.Passwords "]
        #expect(NeverTouchApps.matches(bundleID: "com.apple.passwords", ids: ids))
        #expect(NeverTouchApps.matches(bundleID: "COM.APPLE.PASSWORDS", ids: ["com.apple.passwords"]))
        #expect(!NeverTouchApps.matches(bundleID: "com.apple.Safari", ids: ids))
        #expect(!NeverTouchApps.matches(bundleID: nil, ids: ids))
        // Unknown ownership fails closed while the list is active.
        #expect(NeverTouchApps.blocksApp(bundleID: nil, ids: ids))
        #expect(!NeverTouchApps.blocksApp(bundleID: nil, ids: []))
        #expect(NeverTouchApps.blocksApp(bundleID: "COM.APPLE.PASSWORDS", ids: ids))
        #expect(!NeverTouchApps.blocksApp(bundleID: "com.example.normal", ids: ids))
    }

    @Test func wholeScreenBlacksOutNeverTouchAndUnknownOwnerWindows() {
        // 1000x500 pt display at 1x: 1000x500 px frame.
        let d = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1000, heightPt: 500, scale: 1)
        let m = Mapping(shotW: 1000, shotH: 500, display: d)
        let windows: [CaptureSource.Window] = [
            .init(pid: 1, onScreen: true, layer: 0, x: 20, y: 20, w: 160, h: 100, bundleID: "com.example.normal"),
            .init(pid: 2, onScreen: true, layer: 0, x: 100, y: 100, w: 200, h: 100, bundleID: "COM.APPLE.PASSWORDS"),
            .init(pid: 3, onScreen: true, layer: 0, x: 400, y: 100, w: 100, h: 100, bundleID: nil),
            .init(pid: 4, onScreen: false, layer: 0, x: 0, y: 0, w: 500, h: 500, bundleID: "com.apple.Passwords"),
            .init(pid: 5, onScreen: true, layer: 0, x: 900, y: 450, w: 200, h: 200, bundleID: "com.apple.keychainaccess"),
        ]
        let rects = CaptureSource.blackoutRects(windows: windows, mapping: m,
                                                neverTouch: [" com.apple.passwords ", "COM.APPLE.KEYCHAINACCESS"],
                                                mode: .screen)
        // Never-touch and unknown-owner windows are included, clipped to the
        // frame; the normal app and off-screen window are not.
        #expect(rects == [[100, 100, 200, 100], [400, 100, 100, 100], [900, 450, 100, 50]])
        // While the list is empty nothing is blacked out, even unknown windows.
        #expect(CaptureSource.blackoutRects(windows: windows, mapping: m, neverTouch: [], mode: .screen).isEmpty)
        // Private mode for another target is a no-op: the target mask already
        // hides everything else.
        #expect(CaptureSource.blackoutRects(windows: windows, mapping: m,
                                            neverTouch: ["com.apple.passwords"], mode: .app).isEmpty)
        // Tuple overload matches the Window form.
        let tupleRects = CaptureSource.blackoutRects(
            windows: [(x: 100, y: 100, w: 200, h: 100, bundleID: "com.apple.Passwords"),
                      (x: 400, y: 100, w: 100, h: 100, bundleID: nil)],
            mapping: m, neverTouch: ["com.apple.passwords"])
        #expect(tupleRects == [[100, 100, 200, 100], [400, 100, 100, 100]])
    }

    @Test func privateModeRefusesANeverTouchTargetButCapturesAnotherApp() {
        #expect(CaptureSource.choose(mode: .app, targetApp: "com.apple.Passwords", appCapturable: true,
                                     neverTouch: [" COM.APPLE.PASSWORDS "]) == .refuse)
        #expect(CaptureSource.choose(mode: .app, targetApp: "Passwords", appCapturable: true,
                                     targetBundleID: "com.apple.Passwords",
                                     neverTouch: ["com.apple.passwords"]) == .refuse)
        #expect(CaptureSource.choose(mode: .app, targetApp: "Passwords", appCapturable: true,
                                     targetBundleID: "com.apple.Passwords",
                                     neverTouch: ["com.apple.Safari"]) == .targetApp)
        #expect(CaptureSource.choose(mode: .app, targetApp: "Safari", appCapturable: true,
                                     targetBundleID: "com.apple.Safari",
                                     neverTouch: ["com.apple.Passwords"]) == .targetApp)
        // Whole-screen mode stays .display; its frames are blacked out by blackoutRects.
        #expect(CaptureSource.choose(mode: .screen, targetApp: "Safari", appCapturable: true,
                                     neverTouch: ["com.apple.Passwords"]) == .display)
    }

    @Test func openTargetRefusesNeverTouchAppsByBundleIDOrResolvedBundleID() {
        let app = OpenTarget.app(path: "/Applications/Passwords.app")
        #expect(OpenTarget.neverTouchRefusal(app, requested: "Passwords", neverTouch: ["com.apple.passwords"],
                                             bundleID: { _ in "com.apple.Passwords" }) == "never_touch_app")
        #expect(OpenTarget.neverTouchRefusal(app, requested: "com.apple.Passwords",
                                             neverTouch: [" COM.APPLE.PASSWORDS "],
                                             bundleID: { _ in nil }) == "never_touch_app")
        #expect(OpenTarget.neverTouchRefusal(app, requested: "Passwords", neverTouch: ["com.apple.keychainaccess"],
                                             bundleID: { _ in "com.apple.Passwords" }) == nil)
        #expect(OpenTarget.neverTouchRefusal(.folder(path: "/tmp/Downloads"), requested: "Downloads",
                                             neverTouch: ["com.apple.Passwords"],
                                             bundleID: { _ in "com.apple.Passwords" }) == nil)
        #expect(OpenTarget.isNeverTouch(app, requested: "Passwords", neverTouch: ["com.apple.passwords"],
                                        bundleID: { _ in "com.apple.Passwords" }))
    }

    @Test func openTargetRefusesNeverTouchLinkHandlersAndFinder() throws {
        let https = try #require(URL(string: "https://example.com"))
        let mailto = try #require(URL(string: "mailto:a@example.com"))
        let mailApp = URL(fileURLWithPath: "/System/Applications/Mail.app")
        let browserApp = URL(fileURLWithPath: "/Applications/Browser.app")
        // mailto opens in the default handler (Mail): refused when Mail is listed.
        #expect(OpenTarget.neverTouchRefusal(.link(url: mailto, browser: nil), requested: mailto.absoluteString,
                                             neverTouch: ["com.apple.mail"],
                                             bundleID: { $0.contains("Mail.app") ? "com.apple.mail" : nil },
                                             handler: { _ in mailApp }) == "never_touch_app")
        // https with a bound browser that is listed: refused.
        #expect(OpenTarget.neverTouchRefusal(.link(url: https, browser: browserApp), requested: https.absoluteString,
                                             neverTouch: ["com.google.Chrome"],
                                             bundleID: { _ in "com.google.Chrome" },
                                             handler: { _ in nil }) == "never_touch_app")
        // A handler that cannot be resolved while the list is active fails closed.
        #expect(OpenTarget.neverTouchRefusal(.link(url: https, browser: nil), requested: https.absoluteString,
                                             neverTouch: ["com.google.Chrome"],
                                             bundleID: { _ in nil }, handler: { _ in nil }) == "never_touch_app")
        // A non-listed default handler is allowed.
        #expect(OpenTarget.neverTouchRefusal(.link(url: https, browser: nil), requested: https.absoluteString,
                                             neverTouch: ["com.google.Chrome"],
                                             bundleID: { _ in "com.apple.Safari" },
                                             handler: { _ in browserApp }) == nil)
        // Folders always open in Finder: refused only when Finder is listed.
        #expect(OpenTarget.neverTouchRefusal(.folder(path: "/tmp/Downloads"), requested: "Downloads",
                                             neverTouch: ["com.apple.finder"],
                                             bundleID: { _ in "com.apple.finder" }) == "never_touch_app")
        #expect(OpenTarget.neverTouchRefusal(.folder(path: "/tmp/Downloads"), requested: "Downloads",
                                             neverTouch: ["com.apple.Passwords"],
                                             bundleID: { _ in "com.apple.finder" }) == nil)
    }

    @Test func disclosureNamesNeverTouchAppsWhenConfigured() {
        // Empty list keeps the exact existing wording.
        #expect(Disclosure.firstRun(recipients: ["OpenAI"])
            == "Freefall sends your screen, your voice and the text of the app you are using to OpenAI, while it is running.")
        let text = Disclosure.firstRun(recipients: ["OpenAI"], neverTouch: ["Passwords", "1Password"])
        #expect(text.contains("to OpenAI,"))
        #expect(text.contains("Never touch"))
        #expect(text.contains("Passwords") && text.contains("1Password"))
        #expect(Disclosure.firstRun(recipients: [], neverTouch: ["Keychain Access"]).contains("Keychain Access"))
        #expect(Disclosure.firstRun(recipients: ["OpenAI"], neverTouch: ["Bitwarden"]).contains("Bitwarden"))
        let provider = Disclosure.firstRun(provider: "OpenAI", model: "gpt-6-luna",
                                           liveProvider: "gemini-live:gemini-4-live", liveOn: false,
                                           openAIKey: false, neverTouch: ["Passwords"])
        #expect(provider.contains("Passwords"))
        #expect(Disclosure.neverTouchLine([]) == nil)
        #expect(Disclosure.neverTouchLine(["  ", ""]) == nil)
    }

    @Test func matchesOnePassword7AndHelperBundlesByDelimitedPrefix() {
        #expect(NeverTouchApps.suggestions.contains { $0.bundleID == "com.agilebits.onepassword7" })
        #expect(NeverTouchApps.suggestions.contains { $0.name == "1Password 7" })
        let ids: Set<String> = ["com.agilebits.onepassword7", "com.1password.1password"]
        // Exact and helper/launcher/extension bundles match case-insensitively.
        #expect(NeverTouchApps.matches(bundleID: "com.agilebits.onepassword7", ids: ids))
        #expect(NeverTouchApps.matches(bundleID: "COM.AGILEBITS.ONEPASSWORD7", ids: ids))
        #expect(NeverTouchApps.matches(bundleID: "com.agilebits.onepassword7.launcher", ids: ids))
        #expect(NeverTouchApps.matches(bundleID: "com.agilebits.onepassword7-helper", ids: ids))
        #expect(NeverTouchApps.matches(bundleID: "com.1password.1password.browser-helper", ids: ids))
        // Only a `.` or `-` boundary counts: look-alike ids never match.
        #expect(!NeverTouchApps.matches(bundleID: "com.agilebits.onepassword70", ids: ids))
        #expect(!NeverTouchApps.matches(bundleID: "com.agilebits.onepassword7x", ids: ids))
        #expect(!NeverTouchApps.matches(bundleID: "com.agilebits.onepassword", ids: ids))
        #expect(!NeverTouchApps.matches(bundleID: "com.other.app", ids: ids))
        // Name, target and open matching use the same helper rule.
        #expect(NeverTouchApps.matchesAppName("1Password 7", ids: ["com.agilebits.onepassword7"]))
        #expect(NeverTouchApps.blocksTarget(targetApp: nil, bundleID: "com.agilebits.onepassword7-helper",
                                            ids: ["com.agilebits.onepassword7"]))
        #expect(OpenTarget.neverTouchRefusal(.app(path: "/Applications/1Password 7.app"), requested: "1Password 7",
                                             neverTouch: ["com.agilebits.onepassword7"],
                                             bundleID: { _ in "com.agilebits.onepassword7-helper" }) == "never_touch_app")
        let windows: [CaptureSource.Window] = [
            .init(pid: 1, onScreen: true, layer: 0, x: 20, y: 20, w: 100, h: 100,
                  bundleID: "com.agilebits.onepassword7-helper"),
        ]
        let m = Mapping(shotW: 400, shotH: 300, display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 400, heightPt: 300, scale: 1))
        #expect(CaptureSource.blackoutRects(windows: windows, mapping: m,
                                            neverTouch: ["com.agilebits.onepassword7"]) == [[20, 20, 100, 100]])
    }

    @Test func systemMenuBarChromeIsNotTreatedAsAnUnknownAppWindow() {
        let d = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 400, heightPt: 300, scale: 1)
        let m = Mapping(shotW: 400, shotH: 300, display: d)
        let menuBar = CaptureSource.Window(pid: 1, onScreen: true, layer: 24, x: 0, y: 0, w: 400, h: 24,
                                           bundleID: nil, owner: "Window Server")
        let statusBar = CaptureSource.Window(pid: 2, onScreen: true, layer: 25, x: 300, y: 0, w: 100, h: 24,
                                             bundleID: nil, owner: "Control Center")
        let listed = CaptureSource.Window(pid: 3, onScreen: true, layer: 0, x: 40, y: 60, w: 150, h: 100,
                                          bundleID: "com.agilebits.onepassword7")
        // A normal app window with no identifiable bundle id still fails closed.
        let unknownNormal = CaptureSource.Window(pid: 4, onScreen: true, layer: 0, x: 220, y: 60, w: 100, h: 100,
                                                 bundleID: nil)
        let rects = CaptureSource.blackoutRects(windows: [menuBar, statusBar, listed, unknownNormal], mapping: m,
                                                neverTouch: ["com.agilebits.onepassword7"])
        #expect(rects == [[40, 60, 150, 100], [220, 60, 100, 100]])
        // No listed apps: nothing is blacked out, menu bar included.
        #expect(CaptureSource.blackoutRects(windows: [menuBar, statusBar], mapping: m, neverTouch: []).isEmpty)
    }
}
