import CoreGraphics
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Never touch: input execution and `open` refuse never-touch targets in every
/// acting mode, using synthetic window stacks and stubs (no real app needed).
@Suite struct NeverTouchTests {
    let m = Mapping(shotW: 1000, shotH: 1000,
                    display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1000, heightPt: 1000, scale: 1))
    let secret = " COM.APPLE.PASSWORDS "

    @Test func clicksOnNeverTouchWindowsAreRefusedInEveryMode() {
        let stack = [StackedWindow(x: 100, y: 100, w: 200, h: 100, isTarget: false,
                                   owner: "Passwords", bundleID: "com.apple.Passwords")]
        for mode in InputMode.allCases {
            let poster = RecordingPoster()
            let ex = Executor(mode: mode, poster: poster)
            ex.neverTouchBundleIDs = [secret]
            ex.windowStack = { stack }
            let out = ex.execute(.click(x: 150, y: 150, button: .left, count: 1), mapping: m)
            #expect(!out.ok && out.error == "never_touch_app", "mode \(mode)")
            #expect(poster.log.isEmpty && ex.postedCount == 0 && ex.held.isEmpty)
        }
        // FixtureApp listed as never-touch also refuses clicks on its window.
        let fixture = [StackedWindow(x: 100, y: 100, w: 200, h: 100, isTarget: true,
                                     owner: "FixtureApp", bundleID: "ai.freefall.fixture")]
        let fixtureEx = Executor(mode: .dryRun, poster: RecordingPoster())
        fixtureEx.neverTouchBundleIDs = [" AI.FREEFALL.FIXTURE "]
        fixtureEx.windowStack = { fixture }
        let fixtureOut = fixtureEx.execute(.click(x: 150, y: 150, button: .left, count: 1), mapping: m)
        #expect(!fixtureOut.ok && fixtureOut.error == "never_touch_app")

        // A window owned by another app is not refused.
        let normal = [StackedWindow(x: 100, y: 100, w: 200, h: 100, isTarget: false,
                                    owner: "Notes", bundleID: "com.apple.Notes")]
        for mode in InputMode.allCases {
            let ex = Executor(mode: mode, targetApp: mode == .background ? "com.apple.Notes" : nil,
                              poster: RecordingPoster())
            ex.neverTouchBundleIDs = [secret]
            ex.windowStack = { normal }
            let out = ex.execute(.click(x: 150, y: 150, button: .left, count: 1), mapping: m)
            #expect(out.error != "never_touch_app", "mode \(mode)")
        }

        // In Drive mode, clicking another app's window still works even when
        // a never-touch app happens to be frontmost; typing is still refused.
        let driveEx = Executor(mode: .drive, poster: RecordingPoster())
        driveEx.neverTouchBundleIDs = [secret]
        driveEx.windowStack = { normal }
        driveEx.frontmostPID = { 777 }
        driveEx.bundleIDForPID = { $0 == 777 ? "com.apple.Passwords" : "com.apple.Notes" }
        let driveClick = driveEx.execute(.click(x: 150, y: 150, button: .left, count: 1), mapping: m)
        #expect(driveClick.ok && driveClick.error == nil)
        let driveType = driveEx.execute(.type(text: "secret"), mapping: m)
        #expect(!driveType.ok && driveType.error == "never_touch_app")
    }

    @Test func typingAndPressRefuseNeverTouchTargetsInEveryMode() {
        for mode in InputMode.allCases {
            let poster = RecordingPoster()
            let ex = Executor(mode: mode, targetApp: "com.apple.Passwords", poster: poster)
            ex.neverTouchBundleIDs = [secret]
            let typed = ex.execute(.type(text: "secret"), mapping: m)
            #expect(!typed.ok && typed.error == "never_touch_app", "type in \(mode)")
            let pressed = ex.execute(.press(keys: ["a"]), mapping: m)
            #expect(!pressed.ok && pressed.error == "never_touch_app", "press in \(mode)")
            #expect(poster.log.isEmpty && ex.postedCount == 0)
        }
        // Also refused when the target is only known from the frontmost app.
        for mode in InputMode.allCases {
            let poster = RecordingPoster()
            let ex = Executor(mode: mode, poster: poster)
            ex.neverTouchBundleIDs = ["com.apple.Passwords"]
            ex.frontmostPID = { 777 }
            ex.bundleIDForPID = { $0 == 777 ? "com.apple.Passwords" : nil }
            let out = ex.execute(.type(text: "secret"), mapping: nil)
            #expect(!out.ok && out.error == "never_touch_app", "frontmost type in \(mode)")
            #expect(poster.log.isEmpty && ex.postedCount == 0)
        }
        // Display name of a suggested app matches its bundle id.
        let named = Executor(mode: .dryRun, targetApp: "Passwords", poster: RecordingPoster())
        named.neverTouchBundleIDs = ["com.apple.Passwords"]
        #expect(named.execute(.type(text: "x"), mapping: m).error == "never_touch_app")
    }

    @Test func elementLinesRefuseNeverTouchTargetsAndOwners() {
        let node = AXNode.application(pid: 1)
        let snap = ElementSnapshot(role: "AXButton", name: "Send", frame: [0, 0, 10, 10], enabled: true, pid: 1)
        for mode in [InputMode.dryRun, .background, .drive, .guide] {
            let poster = RecordingPoster()
            let ex = Executor(mode: mode, targetApp: "ai.freefall.fixture", poster: poster)
            ex.neverTouchBundleIDs = [" AI.FREEFALL.FIXTURE "]
            let out = ex.executeElement(.pressElement(n: 1), node: node, expected: snap, mapping: m)
            #expect(!out.ok && out.error == "never_touch_app", "element target in \(mode)")
            #expect(poster.log.isEmpty && ex.postedCount == 0)
        }
        // An element owned by a never-touch app is refused even with another target app named.
        let ownerEx = Executor(mode: .background, targetApp: "com.apple.finder", poster: RecordingPoster())
        ownerEx.neverTouchBundleIDs = ["com.apple.Passwords"]
        ownerEx.bundleIDForPID = { _ in "com.apple.Passwords" }
        let ownerOut = ownerEx.executeElement(.typeElement(n: 1, text: "secret"), node: node, expected: snap, mapping: m)
        #expect(!ownerOut.ok && ownerOut.error == "never_touch_app" && ownerEx.postedCount == 0)
        // Direct typeIntoElement seam also refuses a never-touch target.
        let direct = Executor(mode: .background, targetApp: "ai.freefall.fixture", poster: RecordingPoster())
        direct.neverTouchBundleIDs = ["ai.freefall.fixture"]
        let directOut = direct.typeIntoElement("x", pid: 42, mapping: m, focus: { true }, axInsert: { nil },
                                               clickCenter: { ExecOutcome(ok: true, via: "stub") })
        #expect(!directOut.ok && directOut.error == "never_touch_app")
    }

    @Test func openRefusesNeverTouchAppsByBundleIDOrResolvedBundleID() {
        for mode in InputMode.allCases {
            let poster = RecordingPoster()
            let ex = Executor(mode: mode, poster: poster)
            ex.neverTouchBundleIDs = ["COM.APPLE.PASSWORDS"]
            var opened = 0
            ex.resolveOpen = { _ in .app(path: "/Applications/Passwords.app") }
            ex.bundleIDAtPath = { _ in "com.apple.Passwords" }
            ex.performOpen = { _, _ in opened += 1; return nil }
            let out = ex.execute(.open(target: "Passwords"), mapping: m)
            #expect(!out.ok && out.error == "never_touch_app", "resolved open in \(mode)")
            #expect(opened == 0 && poster.log.isEmpty)
        }
        // A requested bundle id is refused even before resolution finds anything.
        let direct = Executor(mode: .dryRun, poster: RecordingPoster())
        direct.neverTouchBundleIDs = ["com.apple.Passwords"]
        var opened = 0
        direct.resolveOpen = { _ in nil }
        direct.performOpen = { _, _ in opened += 1; return nil }
        let directOut = direct.execute(.open(target: "com.apple.Passwords"), mapping: m)
        #expect(!directOut.ok && directOut.error == "never_touch_app" && opened == 0)
        // A different app still opens in Dry-run.
        var safariOpened = 0
        direct.resolveOpen = { _ in .app(path: "/Applications/Safari.app") }
        direct.bundleIDAtPath = { _ in "com.apple.Safari" }
        direct.performOpen = { _, _ in safariOpened += 1; return nil }
        let ok = direct.execute(.open(target: "Safari"), mapping: m)
        #expect(ok.ok && ok.via == "dry-run" && safariOpened == 0)
    }

    @Test func sessionConfigWiresNeverTouchToCaptureAndBothExecutors() {
        var cfg = SessionConfig()
        cfg.targetApp = "com.apple.Passwords"
        cfg.neverTouchBundleIDs = ["com.apple.Passwords"]
        let s = ClientSession(config: cfg)
        #expect(s.executor.neverTouchBundleIDs == ["com.apple.Passwords"])
        #expect(s.configCapture().neverTouchBundleIDs == ["com.apple.Passwords"])
        let dry = s.backend(for: WireCommand(cmdID: "c", line: "type \"x\"", frameSeq: nil, mode: "dry-run"))
        #expect(dry?.neverTouchBundleIDs == ["com.apple.Passwords"])
        let out = dry?.execute(.type(text: "secret"), mapping: nil)
        #expect(out?.ok == false && out?.error == "never_touch_app")
    }

    @Test func overlayAboveListedAppStillRefusesBackgroundAndDriveClicks() {
        let listed = StackedWindow(x: 100, y: 100, w: 200, h: 200, isTarget: false,
                                   owner: "1Password", bundleID: "com.1password.1password")
        let overlays: [(name: String, window: StackedWindow)] = [
            ("Dock", StackedWindow(x: 100, y: 100, w: 200, h: 80, isTarget: false,
                                   owner: "Dock", bundleID: "com.apple.dock")),
            ("Freefall pill", StackedWindow(x: 100, y: 100, w: 120, h: 40, isTarget: false,
                                            owner: "Freefall", bundleID: "ai.freefall.app")),
            ("Freefall popover", StackedWindow(x: 100, y: 100, w: 200, h: 200, isTarget: false,
                                               owner: "Freefall", bundleID: "ai.freefall.app")),
        ]
        for (name, overlay) in overlays {
            let stack = [overlay, listed]
            for mode in [InputMode.background, .drive] {
                let poster = RecordingPoster()
                let ex = Executor(mode: mode, poster: poster)
                ex.neverTouchBundleIDs = ["com.1password.1password"]
                ex.windowStack = { stack }
                ex.pidAtPoint = { _ in 500 }
                ex.bundleIDForPID = { _ in "com.apple.dock" }
                let out = ex.execute(.click(x: 150, y: 150, button: .left, count: 1), mapping: m)
                #expect(!out.ok && out.error == "never_touch_app", "\(name) in \(mode)")
                #expect(poster.log.isEmpty && ex.postedCount == 0 && ex.held.isEmpty)
            }
        }
    }

    @Test func receiverPidIsCheckedEvenWhenTopWindowIsAnotherApp() {
        let overlay = StackedWindow(x: 100, y: 100, w: 200, h: 200, isTarget: false,
                                    owner: "Dock", bundleID: "com.apple.dock")
        for mode in [InputMode.background, .drive] {
            let poster = RecordingPoster()
            let ex = Executor(mode: mode, poster: poster)
            ex.neverTouchBundleIDs = ["com.1password.1password"]
            ex.windowStack = { [overlay] }
            ex.pidAtPoint = { _ in 777 }
            ex.bundleIDForPID = { $0 == 777 ? "com.1password.1password" : "com.apple.dock" }
            let out = ex.execute(.click(x: 150, y: 150, button: .left, count: 1), mapping: m)
            #expect(!out.ok && out.error == "never_touch_app", "mode \(mode)")
            #expect(poster.log.isEmpty && ex.postedCount == 0)
        }
    }

    @Test func unknownOwnersAndUnreadableStacksFailClosedWhileListIsActive() {
        let unknownWindows = [
            StackedWindow(x: 100, y: 100, w: 200, h: 200, isTarget: false, owner: nil, bundleID: nil),
            StackedWindow(x: 100, y: 100, w: 200, h: 200, isTarget: false, owner: "Notes", bundleID: nil),
        ]
        for mode in InputMode.allCases {
            for unknownWindow in unknownWindows {
                let poster = RecordingPoster()
                let ex = Executor(mode: mode, poster: poster)
                ex.neverTouchBundleIDs = ["com.apple.Passwords"]
                ex.windowStack = { [unknownWindow] }
                ex.pidAtPoint = { _ in 500 }
                ex.bundleIDForPID = { _ in "com.apple.Notes" }
                let out = ex.execute(.click(x: 150, y: 150, button: .left, count: 1), mapping: m)
                #expect(!out.ok && out.error == "never_touch_app", "unknown window in \(mode)")
                #expect(poster.log.isEmpty && ex.postedCount == 0)
            }
            // An unreadable window list must not let input through either.
            let unreadable = Executor(mode: mode, poster: RecordingPoster())
            unreadable.neverTouchBundleIDs = ["com.apple.Passwords"]
            unreadable.windowStack = { nil }
            let lost = unreadable.execute(.click(x: 150, y: 150, button: .left, count: 1), mapping: m)
            #expect(!lost.ok && lost.error == "never_touch_app", "nil stack in \(mode)")
            #expect(unreadable.postedCount == 0)
        }
        // With the list empty, the same unknown-owner window is allowed.
        let dry = Executor(mode: .dryRun, poster: RecordingPoster())
        dry.windowStack = { [unknownWindows[0]] }
        let allowed = dry.execute(.click(x: 150, y: 150, button: .left, count: 1), mapping: m)
        #expect(allowed.ok && allowed.error == nil)
        let drive = Executor(mode: .drive, poster: RecordingPoster())
        drive.windowStack = { [unknownWindows[0]] }
        let driveAllowed = drive.execute(.click(x: 150, y: 150, button: .left, count: 1), mapping: m)
        #expect(driveAllowed.ok && driveAllowed.error == nil)
    }

    @Test func unknownTargetPidAndElementOwnerFailClosed() {
        // Unknown target pid: no bundle id for the pid while the list is on.
        let target = Executor(mode: .background, targetApp: "999", poster: RecordingPoster())
        target.neverTouchBundleIDs = ["com.apple.Passwords"]
        target.bundleIDForPID = { _ in nil }
        let keyed = target.execute(.type(text: "secret"), mapping: m)
        #expect(!keyed.ok && keyed.error == "never_touch_app" && target.postedCount == 0)

        // Unknown element owner: refuse rather than act on an unresolved app.
        let node = AXNode.application(pid: 1)
        let snap = ElementSnapshot(role: "AXButton", name: "Send", frame: [0, 0, 10, 10], enabled: true, pid: 1)
        let el = Executor(mode: .background, targetApp: "com.example.normal", poster: RecordingPoster())
        el.neverTouchBundleIDs = ["com.apple.Passwords"]
        el.bundleIDForPID = { _ in nil }
        let out = el.executeElement(.typeElement(n: 1, text: "secret"), node: node, expected: snap, mapping: m)
        #expect(!out.ok && out.error == "never_touch_app" && el.postedCount == 0)
    }

    @Test func captureFilterExcludesFreefallAndNeverTouchAppsByApplication() {
        let me: pid_t = 4242
        let apps: [(pid: pid_t, bundleID: String?)] = [
            (pid: me, bundleID: "ai.freefall.app"),
            (pid: 10, bundleID: "com.apple.Safari"),
            (pid: 20, bundleID: "com.1password.1password"),
            (pid: 21, bundleID: "com.1password.1password.browser-helper"),
            (pid: 22, bundleID: "com.agilebits.onepassword7-helper"),
            (pid: 23, bundleID: "com.agilebits.onepassword70"),
        ]
        let neverTouch: Set<String> = ["com.1password.1password", "com.agilebits.onepassword7"]
        // Freefall's own app is excluded by pid (not by a snapshot of its
        // windows), together with every running never-touch app/helper.
        let hidden = ScreenCapturer.filterComposition(includeOwn: false, drawVisible: false, drawWindows: [77], me: me,
                                                      apps: apps, neverTouch: neverTouch)
        guard case .excludeApplications(let pids, let excepting) = hidden else {
            Issue.record("expected application exclusion")
            return
        }
        #expect(pids == Set([me, 20, 21, 22]))
        #expect(excepting.isEmpty)
        // With drawings visible, the own app is still excluded by application
        // and only the drawing windows are excepted.
        let withDrawings = ScreenCapturer.filterComposition(includeOwn: false, drawVisible: true, drawWindows: [77], me: me,
                                                            apps: apps, neverTouch: neverTouch)
        guard case .excludeApplications(let pids2, let excepting2) = withDrawings else {
            Issue.record("expected application exclusion with drawings")
            return
        }
        #expect(pids2 == Set([me, 20, 21, 22]))
        #expect(excepting2 == [77])
        // When the model may see Freefall, its own app is kept; only
        // never-touch apps are excluded by application.
        let modelSees = ScreenCapturer.filterComposition(includeOwn: true, drawVisible: true, drawWindows: [], me: me,
                                                         apps: apps, neverTouch: neverTouch)
        #expect(modelSees.excludedApplicationPIDs == Set([20, 21, 22]))
    }

    @Test func openingNeverTouchAppTriggersFilterRefresh() {
        var options = CaptureOptions()
        options.neverTouchBundleIDs = ["com.agilebits.onepassword7"]
        let source = ScreenCapturer(options: options, clock: SessionClock()) { _ in }
        source.neverTouchTracker = NeverTouchFilterTracker(neverTouch: options.neverTouchBundleIDs,
                                                           apps: [(pid: 100, bundleID: "com.apple.Safari")])
        #expect(!source.shouldRefreshNeverTouchFilter(apps: [(pid: 100, bundleID: "com.apple.Safari")]))
        // Opening 1Password 7 (or a helper) must trigger a filter refresh.
        let launched: [(pid: pid_t, bundleID: String?)] = [
            (pid: 100, bundleID: "com.apple.Safari"),
            (pid: 200, bundleID: "com.agilebits.onepassword7-helper"),
        ]
        #expect(source.shouldRefreshNeverTouchFilter(apps: launched))
        source.markNeverTouchFilterApplied(apps: launched)
        #expect(!source.shouldRefreshNeverTouchFilter(apps: launched))
        // A second listed app opening triggers another refresh.
        let second = launched + [(pid: 300, bundleID: "com.agilebits.onepassword7")]
        #expect(source.shouldRefreshNeverTouchFilter(apps: second))
    }

    @Test func frontmostAppNameIsHiddenWhenListedIncludingHelpers() {
        let list: Set<String> = ["com.1password.1password", "com.agilebits.onepassword7"]
        #expect(ClientSession.reportedFrontmost(name: "1Password", pid: 10, hasTarget: false, targetPID: nil,
                                                bundleID: "com.1password.1password", neverTouch: list) == nil)
        #expect(ClientSession.reportedFrontmost(name: "1Password", pid: 10, hasTarget: false, targetPID: nil,
                                                bundleID: "COM.1PASSWORD.1PASSWORD", neverTouch: list) == nil)
        #expect(ClientSession.reportedFrontmost(name: "1Password 7", pid: 11, hasTarget: false, targetPID: nil,
                                                bundleID: "com.agilebits.onepassword7-helper", neverTouch: list) == nil)
        // An unidentifiable frontmost app is hidden too (fail closed).
        #expect(ClientSession.reportedFrontmost(name: "Unknown", pid: 12, hasTarget: false, targetPID: nil,
                                                bundleID: nil, neverTouch: list) == nil)
        // Other apps stay visible, and an empty list never hides a name.
        #expect(ClientSession.reportedFrontmost(name: "Safari", pid: 13, hasTarget: false, targetPID: nil,
                                                bundleID: "com.apple.Safari", neverTouch: list) == "Safari")
        #expect(ClientSession.reportedFrontmost(name: "1Password", pid: 10, hasTarget: false, targetPID: nil,
                                                bundleID: "com.1password.1password", neverTouch: []) == "1Password")
        // Private mode behavior is preserved.
        #expect(ClientSession.reportedFrontmost(name: "Safari", pid: 10, hasTarget: true, targetPID: 20,
                                                bundleID: "com.apple.Safari", neverTouch: list) == nil)
        #expect(ClientSession.reportedFrontmost(name: "FixtureApp", pid: 20, hasTarget: true, targetPID: 20,
                                                bundleID: "ai.freefall.fixture", neverTouch: list) == "FixtureApp")
    }

    @Test func openRefusesNeverTouchLinkHandlersAndFinder() {
        // mailto opens in the default handler (Mail): refused when Mail is listed.
        let mail = Executor(mode: .dryRun, poster: RecordingPoster())
        mail.neverTouchBundleIDs = ["com.apple.mail"]
        var mailOpened = 0
        mail.defaultHandler = { url in
            url.scheme == "mailto" ? URL(fileURLWithPath: "/System/Applications/Mail.app") : nil
        }
        mail.bundleIDAtPath = { $0.contains("Mail.app") ? "com.apple.mail" : nil }
        mail.performOpen = { _, _ in mailOpened += 1; return nil }
        let mailOut = mail.execute(.open(target: "mailto:a@example.com"), mapping: m)
        #expect(!mailOut.ok && mailOut.error == "never_touch_app" && mailOpened == 0)

        // https opens in the default browser: refused when that browser is listed.
        let web = Executor(mode: .dryRun, poster: RecordingPoster())
        web.neverTouchBundleIDs = ["com.google.Chrome"]
        var webOpened = 0
        web.defaultHandler = { _ in URL(fileURLWithPath: "/Applications/Google Chrome.app") }
        web.bundleIDAtPath = { $0.contains("Chrome") ? "com.google.Chrome" : "com.apple.Safari" }
        web.performOpen = { _, _ in webOpened += 1; return nil }
        let webOut = web.execute(.open(target: "https://example.com"), mapping: m)
        #expect(!webOut.ok && webOut.error == "never_touch_app" && webOpened == 0)

        // https with a bound browser that is listed: refused in acting modes.
        for mode in [InputMode.dryRun, .background, .drive] {
            let ex = Executor(mode: mode, targetApp: "com.apple.Safari", poster: RecordingPoster())
            ex.neverTouchBundleIDs = ["com.google.Chrome"]
            var opened = 0
            ex.targetBrowser = { URL(fileURLWithPath: "/Applications/Google Chrome.app") }
            ex.bundleIDAtPath = { _ in "com.google.Chrome" }
            ex.performOpen = { _, _ in opened += 1; return nil }
            let out = ex.execute(.open(target: "https://example.com"), mapping: m)
            #expect(!out.ok && out.error == "never_touch_app", "mode \(mode)")
            #expect(opened == 0)
        }

        // An unresolvable handler fails closed while the list is active.
        let unresolved = Executor(mode: .dryRun, poster: RecordingPoster())
        unresolved.neverTouchBundleIDs = ["com.apple.mail"]
        var unresolvedOpened = 0
        unresolved.defaultHandler = { _ in nil }
        unresolved.bundleIDAtPath = { _ in nil }
        unresolved.performOpen = { _, _ in unresolvedOpened += 1; return nil }
        let unresolvedOut = unresolved.execute(.open(target: "mailto:a@example.com"), mapping: m)
        #expect(!unresolvedOut.ok && unresolvedOut.error == "never_touch_app" && unresolvedOpened == 0)

        // Folders open in Finder: refused when com.apple.finder is listed.
        let folder = Executor(mode: .dryRun, poster: RecordingPoster())
        folder.neverTouchBundleIDs = ["com.apple.finder"]
        var folderOpened = 0
        folder.resolveOpen = { _ in .folder(path: "/tmp/Downloads") }
        folder.performOpen = { _, _ in folderOpened += 1; return nil }
        let folderOut = folder.execute(.open(target: "downloads"), mapping: m)
        #expect(!folderOut.ok && folderOut.error == "never_touch_app" && folderOpened == 0)
    }

    @Test func menuBarChromeIsAllowedButUnknownAppWindowsAndListedAppsStillRefuse() {
        let menuBar = StackedWindow(x: 0, y: 0, w: 1000, h: 24, isTarget: false, owner: "Window Server",
                                    bundleID: nil, layer: 24)
        let notes = StackedWindow(x: 100, y: 0, w: 300, h: 300, isTarget: false, owner: "Notes",
                                  bundleID: "com.apple.Notes", layer: 0)
        // (a) Menu bar / Window Server layer over a non-listed app is allowed.
        for mode in [InputMode.dryRun, .drive] {
            let poster = RecordingPoster()
            let ex = Executor(mode: mode, poster: poster)
            ex.neverTouchBundleIDs = ["com.apple.Passwords"]
            ex.windowStack = { [menuBar, notes] }
            ex.pidAtPoint = { _ in 500 }
            ex.bundleIDForPID = { $0 == 500 ? "com.apple.Notes" : nil }
            ex.frontmostPID = { 500 }
            let out = ex.execute(.click(x: 150, y: 10, button: .left, count: 1), mapping: m)
            #expect(out.ok && out.error == nil, "menu bar in \(mode)")
        }

        // (b) An unknown-owner layer 0 window still fails closed.
        let unknown = StackedWindow(x: 100, y: 100, w: 200, h: 200, isTarget: false, owner: "Mystery",
                                    bundleID: nil, layer: 0)
        for mode in [InputMode.dryRun, .background, .drive] {
            let poster = RecordingPoster()
            let ex = Executor(mode: mode, poster: poster)
            ex.neverTouchBundleIDs = ["com.apple.Passwords"]
            ex.windowStack = { [unknown] }
            ex.pidAtPoint = { _ in 500 }
            ex.bundleIDForPID = { _ in "com.apple.Notes" }
            let out = ex.execute(.click(x: 150, y: 150, button: .left, count: 1), mapping: m)
            #expect(!out.ok && out.error == "never_touch_app", "unknown layer 0 in \(mode)")
            #expect(poster.log.isEmpty && ex.postedCount == 0)
        }

        // (c) Window Server / Dock / non-normal overlays above a listed app
        // are still refused because the listed window under the point counts.
        let listed = StackedWindow(x: 100, y: 100, w: 250, h: 250, isTarget: false, owner: "1Password",
                                   bundleID: "com.1password.1password", layer: 0)
        let overlays: [(String, StackedWindow)] = [
            ("Window Server menu bar", StackedWindow(x: 100, y: 100, w: 250, h: 40, isTarget: false,
                                                     owner: "Window Server", bundleID: nil, layer: 24)),
            ("Dock", StackedWindow(x: 100, y: 100, w: 250, h: 80, isTarget: false,
                                   owner: "Dock", bundleID: "com.apple.dock", layer: 20)),
            ("Control Center overlay", StackedWindow(x: 100, y: 100, w: 250, h: 120, isTarget: false,
                                                     owner: "Control Center", bundleID: nil, layer: 25)),
        ]
        for (name, overlay) in overlays {
            for mode in [InputMode.dryRun, .background, .drive] {
                let poster = RecordingPoster()
                let ex = Executor(mode: mode, poster: poster)
                ex.neverTouchBundleIDs = ["com.1password.1password"]
                ex.windowStack = { [overlay, listed] }
                ex.pidAtPoint = { _ in 500 }
                ex.bundleIDForPID = { _ in "com.apple.dock" }
                let out = ex.execute(.click(x: 150, y: 130, button: .left, count: 1), mapping: m)
                #expect(!out.ok && out.error == "never_touch_app", "\(name) in \(mode)")
                #expect(poster.log.isEmpty && ex.postedCount == 0)
            }
        }
    }

    @Test func noTargetAppStillReturnsNoTargetAppWhileUnknownOwnerFailsClosed() {
        // Freefall is frontmost with no target app, lastPID nil: type and
        // press must fall through to the existing no_target_app handling.
        for cmd in [Command.type(text: "x"), Command.press(keys: ["a"])] {
            let ex = Executor(mode: .background, poster: RecordingPoster())
            ex.neverTouchBundleIDs = ["com.apple.Passwords"]
            ex.frontmostPID = { ProcessInfo.processInfo.processIdentifier }
            let out = ex.execute(cmd, mapping: m)
            #expect(!out.ok && out.error == "no_target_app", "\(cmd)")
            #expect(ex.postedCount == 0)
        }
        // A configured target app that is not running is also no_target_app.
        for cmd in [Command.type(text: "x"), Command.press(keys: ["a"])] {
            let ex = Executor(mode: .background, targetApp: "com.example.not.running.anywhere",
                              poster: RecordingPoster())
            ex.neverTouchBundleIDs = ["com.apple.Passwords"]
            let out = ex.execute(cmd, mapping: m)
            #expect(!out.ok && out.error == "no_target_app", "missing target \(cmd)")
            #expect(ex.postedCount == 0)
        }
        // An existing target whose bundle id cannot be resolved still fails
        // closed as never_touch_app.
        let unknown = Executor(mode: .background, targetApp: "999", poster: RecordingPoster())
        unknown.neverTouchBundleIDs = ["com.apple.Passwords"]
        unknown.bundleIDForPID = { _ in nil }
        for cmd in [Command.type(text: "x"), Command.press(keys: ["a"])] {
            let out = unknown.execute(cmd, mapping: m)
            #expect(!out.ok && out.error == "never_touch_app", "unknown owner \(cmd)")
            #expect(unknown.postedCount == 0)
        }
    }

    @Test @MainActor func drawOverNeverTouchAppNeverReadsSecureFieldAX() async {
        final class Counter { var value = 0 }
        var cfg = SessionConfig()
        cfg.mode = .guide
        cfg.inputTap = false
        cfg.neverTouchBundleIDs = ["com.apple.Passwords"]
        let s = ClientSession(config: cfg, overlay: OverlayController())
        s.latest = Mapping(shotW: 1000, shotH: 500,
                           display: DisplayGeometry(id: 1, x: 100, y: 50, widthPt: 500, heightPt: 250, scale: 2))
        let reads = Counter()
        s.secureFieldRects = { _ in
            reads.value += 1
            return [CGRect(x: 240, y: 90, width: 120, height: 24)]
        }
        var done: [(String, ExecOutcome)] = []
        s.events.commandDone = { c, out in done.append((c.line, out)) }
        func draw(_ id: String, pid: pid_t, bundle: String?) async {
            let before = done.count
            s.drawWindowAt = { _ in (id: 9, origin: CGPoint(x: 100, y: 50), pid: pid) }
            s.bundleIDForPID = { $0 == pid ? bundle : nil }
            s.queue = [WireCommand(cmdID: id, line: "box 260 60 200 120", frameSeq: nil, mode: "guide")]
            s.pump()
            let deadline = Date().addingTimeInterval(3)
            while done.count == before && Date() < deadline { try? await Task.sleep(nanoseconds: 10_000_000) }
        }

        // Window under the draw point is owned by a listed app: no AX read.
        await draw("c1", pid: 777, bundle: "com.apple.Passwords")
        #expect(done.count == 1)
        #expect(reads.value == 0, "never read AX password fields of a blacked-out app")
        #expect(done.last?.1.error?.hasPrefix("draw_secure_field") != true)

        // Unknown owner while the list is active also fails closed: no AX read.
        await draw("c2", pid: 888, bundle: nil)
        #expect(done.count == 2)
        #expect(reads.value == 0, "unknown owner fails closed without an AX read")

        // Control: a non-listed app still reads its password fields.
        await draw("c3", pid: 777, bundle: "com.apple.Notes")
        #expect(done.count == 3)
        #expect(reads.value == 1)
        #expect(done.last?.1.error?.hasPrefix("draw_secure_field") == true)
    }

    @Test func filterRefreshDoesNotLoopWhenScreenCaptureKitOmitsAHelper() {
        var options = CaptureOptions()
        options.neverTouchBundleIDs = ["com.agilebits.onepassword7"]
        let source = ScreenCapturer(options: options, clock: SessionClock()) { _ in }
        let running: [(pid: pid_t, bundleID: String?)] = [
            (pid: 100, bundleID: "com.apple.Safari"),
            (pid: 200, bundleID: "com.agilebits.onepassword7-helper"),
            (pid: 201, bundleID: "com.agilebits.onepassword7-helper"),
        ]
        // Tracker initialized from the same NSWorkspace running set does not loop.
        source.neverTouchTracker = NeverTouchFilterTracker(neverTouch: options.neverTouchBundleIDs, apps: running)
        #expect(!source.shouldRefreshNeverTouchFilter(apps: running))
        #expect(!source.shouldRefreshNeverTouchFilter(apps: running))

        // ScreenCaptureKit content omitted the windowless helper (pid 201):
        // after one refresh records the requested NSWorkspace set, it stops.
        let contentApps: [(pid: pid_t, bundleID: String?)] = [(pid: 100, bundleID: "com.apple.Safari")]
        source.neverTouchTracker = NeverTouchFilterTracker(neverTouch: options.neverTouchBundleIDs, apps: contentApps)
        #expect(source.shouldRefreshNeverTouchFilter(apps: running))
        source.markNeverTouchFilterApplied(apps: running)
        #expect(!source.shouldRefreshNeverTouchFilter(apps: running))
        #expect(!source.shouldRefreshNeverTouchFilter(apps: running))

        // A new listed pid triggers one refresh; a listed pid exiting does too.
        let launched = running + [(pid: 300, bundleID: "com.agilebits.onepassword7")]
        #expect(source.shouldRefreshNeverTouchFilter(apps: launched))
        source.markNeverTouchFilterApplied(apps: launched)
        #expect(!source.shouldRefreshNeverTouchFilter(apps: launched))
        let exited: [(pid: pid_t, bundleID: String?)] = [(pid: 100, bundleID: "com.apple.Safari")]
        #expect(source.shouldRefreshNeverTouchFilter(apps: exited))
    }

    @Test func helperBundlesAreRefusedForClicksAndOpen() {
        let helper = [StackedWindow(x: 100, y: 100, w: 200, h: 100, isTarget: false,
                                    owner: "1Password 7 Helper", bundleID: "com.agilebits.onepassword7-helper")]
        for mode in [InputMode.background, .drive, .dryRun] {
            let poster = RecordingPoster()
            let ex = Executor(mode: mode, poster: poster)
            ex.neverTouchBundleIDs = ["com.agilebits.onepassword7"]
            ex.windowStack = { helper }
            ex.pidAtPoint = { _ in 500 }
            ex.bundleIDForPID = { _ in "com.example.normal" }
            let out = ex.execute(.click(x: 150, y: 150, button: .left, count: 1), mapping: m)
            #expect(!out.ok && out.error == "never_touch_app", "helper click in \(mode)")
            #expect(poster.log.isEmpty && ex.postedCount == 0)
        }
        let open = Executor(mode: .dryRun, poster: RecordingPoster())
        open.neverTouchBundleIDs = ["com.agilebits.onepassword7"]
        open.resolveOpen = { _ in .app(path: "/Applications/1Password 7.app") }
        open.bundleIDAtPath = { _ in "com.agilebits.onepassword7-helper" }
        let opened = open.execute(.open(target: "Launcher"), mapping: m)
        #expect(!opened.ok && opened.error == "never_touch_app")
    }
}
