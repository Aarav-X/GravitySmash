import AppKit
import FreefallClient
import FreefallCore
import ScreenCaptureKit
import SwiftUI

/// `FreefallApp --shot NAME`: render one window with sample data so the
/// design can be checked against the mock. No brain, no microphone, no prompts.
enum Shots {
    static var keep: [AnyObject] = []
    static let suite = "ai.freefall.app.shots"

    /// Sample settings go to a throwaway suite. They used to go to the user's
    /// own settings: a shot of the dry-run page left the real install on the
    /// Demo model, which plans and never acts.
    static func isolateSettings(store given: UserDefaults? = nil) {
        guard let store = given ?? UserDefaults(suiteName: suite) else { exit(2) }
        if given == nil { store.removePersistentDomain(forName: suite) }
        AppState.store = store
        HistoryStore.enabled = false
    }

    static func run(name: String, argv: [String]) {
        isolateSettings()
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        if let i = argv.firstIndex(of: "--theme"), i + 1 < argv.count {
            app.appearance = NSAppearance(named: argv[i + 1] == "dark" ? .darkAqua : .aqua)
        }
        let state = sample()
        let w: NSWindow
        switch name {
        case "popover", "popover-demo":
            if name == "popover-demo" {  // the Demo model with a Codex CLI signed in
                state.provider = "Demo"
                state.model = "demo"
                state.status = .off
                state.tasks = []
                state.chatgptSignIn = .chatgpt
                state.keyIsSaved = { _ in false }
            }
            let host = NSHostingView(rootView: PopoverView(state: state)
                .background(P.surface)
                .clipShape(RoundedRectangle(cornerRadius: Theme.Radius.popover))
                .overlay(RoundedRectangle(cornerRadius: Theme.Radius.popover).stroke(P.hairline, lineWidth: 0.5)))
            let size = host.fittingSize
            w = NSWindow(contentRect: NSRect(origin: .zero, size: size), styleMask: [.borderless], backing: .buffered, defer: false)
            w.isOpaque = false
            w.backgroundColor = .clear
            w.contentView = host
        case _ where name == "onboarding" || name.hasPrefix("onboarding-"):
            // onboarding (agent), onboarding-share, -permissions, -voice, -practice (old names still work)
            let step = OnboardingRender.step(named: String(name.dropFirst("onboarding".count).drop { $0 == "-" }))
            w = AppWindows.make("onboarding", state: state)
            w.contentViewController = NSHostingController(rootView: OnboardingView(state: state, flow: .walked(to: step)))
            w.titlebarAppearsTransparent = true
            w.titleVisibility = .hidden
        case "settings-models":  // the Models page, OpenRouter with its priced model menu
            state.provider = "OpenRouter"
            state.model = BrainLaunch.provider(named: "OpenRouter").defaultModel
            w = AppWindows.make("settings", state: state)
            w.contentViewController = NSHostingController(rootView: SettingsView(state: state, pane: .models))
        default:
            w = AppWindows.make(name, state: state)
        }
        w.level = .floating
        w.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        w.center()
        w.orderFrontRegardless()
        keep.append(w)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
            let mainH = CGDisplayBounds(CGMainDisplayID()).height
            let f = w.frame
            let s = String(format: "%.0f,%.0f,%.0f,%.0f", f.minX, mainH - f.maxY, f.width, f.height)
            // Window id for `screencapture -l` (captures only this window).
            if let i = argv.firstIndex(of: "--frame-file"), i + 1 < argv.count {
                try? String(w.windowNumber).write(toFile: argv[i + 1], atomically: true, encoding: .utf8)
            }
            print("window \(w.windowNumber) \(s)")
            // `--png PATH`: this window only, through ScreenCaptureKit's own-process content
            // (macOS 14.4+), which needs no Screen Recording permission.
            let own = CGWindowID(w.windowNumber), scale = w.backingScaleFactor
            if let i = argv.firstIndex(of: "--png"), i + 1 < argv.count {
                let path = argv[i + 1]
                Task.detached { print(await png(own, scale: scale, menu: false, to: path) ? path : "failed \(path)") }
            }
            // `--menu-png PATH` (settings-models): opens the model menu and saves it, open.
            // The main queue waits while a menu tracks, so the capture runs off it and
            // run-loop timers in the common modes close the menu.
            if let i = argv.firstIndex(of: "--menu-png"), i + 1 < argv.count,
               let button = modelPopUp(in: w.contentView) {
                let path = argv[i + 1]
                func after(_ seconds: Double, _ run: @escaping () -> Void) {
                    RunLoop.main.add(Timer(timeInterval: seconds, repeats: false) { _ in run() }, forMode: .common)
                }
                after(0.6) { Task.detached { print(await png(own, scale: scale, menu: true, to: path) ? path : "failed \(path)") } }
                after(2.5) { button.menu?.cancelTracking() }
                after(3.5) { exit(0) }
                button.performClick(nil)
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 4) { exit(0) }
        app.run()
    }

    /// The model menu's pop-up button in a window, if it has one.
    static func modelPopUp(in view: NSView?) -> NSPopUpButton? {
        guard let view else { return nil }
        if let b = view as? NSPopUpButton, b.itemTitles.contains(ModelCatalog.typeAnother) { return b }
        return view.subviews.lazy.compactMap { modelPopUp(in: $0) }.first
    }

    /// This window as on screen, or with `menu` the open menu above it,
    /// through ScreenCaptureKit's own-process content (macOS 14.4+), which
    /// needs no Screen Recording permission. A Form's rows are layer content,
    /// which `cacheDisplay` and `CALayer.render` leave out.
    static func png(_ own: CGWindowID, scale: CGFloat, menu: Bool, to path: String) async -> Bool {
        guard #available(macOS 14.4, *), let content = try? await SCShareableContent.currentProcess else { return false }
        let pick = menu
            ? content.windows.first { $0.windowID != own && $0.isOnScreen && $0.windowLayer == Int(CGWindowLevelForKey(.popUpMenuWindow)) }
            : content.windows.first { $0.windowID == own }
        guard let window = pick else { return false }
        let config = SCStreamConfiguration()
        // An open menu comes back with the window under it, so it gets more pixels.
        let size = window.frame.size, factor = menu ? scale * 3 : scale
        config.width = Int(size.width * factor)
        config.height = Int(size.height * factor)
        config.showsCursor = false
        config.ignoreShadowsSingleWindow = true
        guard let image = try? await SCScreenshotManager.captureImage(contentFilter: SCContentFilter(desktopIndependentWindow: window),
                                                                     configuration: config),
              let data = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]) else { return false }
        return (try? data.write(to: URL(fileURLWithPath: path))) != nil
    }

    /// Sample tasks shaped like the design mock. Never saved to disk.
    static func sample() -> AppState {
        let s = AppState.shared
        s.keyIsSaved = { _ in true }  // the sample has a working model: no Keychain read, no offer
        s.chatgptSignIn = .missing  // and the Codex CLI is never run for a shot
        s.status = .connected
        s.label = .waiting
        s.mode = .background
        let now = Date()
        func step(_ id: String, _ line: String, _ text: String, _ st: Step.Status, _ c: [Double], waited: Double? = nil) -> Step {
            var x = Step(id: id, line: line, text: text, status: st)
            if c.count == 6 { (x.see, x.send, x.think, x.act, x.app, x.check) = (c[0], c[1], c[2], c[3], c[4], c[5]) }
            x.waitedMs = waited
            return x
        }
        var current = TaskRecord(id: "9", title: "Search for Jev", state: "active", started: now.addingTimeInterval(-6), mode: "background")
        current.steps = [
            step("c1", "say \"search for Jev\"", "Heard \"search for Jev\"", .done, [120, 60, 520, 40, 80, 80]),
            step("c2", "click 712 116", "Clicked the search field", .done, [90, 40, 610, 60, 210, 130]),
            step("c3", "type \"Jev\"", "Typed \"Jev\"", .done, [80, 40, 430, 90, 120, 80]),
            step("c4", "click 852 116", "Press Search", .waiting, []),
            step("c5", "done \"Check the results\"", "Check the results", .todo, []),
        ]
        var t1 = TaskRecord(id: "8", title: "Search for Jev", state: "done", started: now.addingTimeInterval(-600), ended: now.addingTimeInterval(-591.6), mode: "background",
                            notes: ["Typed Jev in Directory and pressed Search after the 3 s confirm. One result, Jev Lindqvist."])
        t1.steps = [
            step("a1", "click 712 116", "Clicked the search field", .done, [90, 40, 610, 120, 180, 100]),
            step("a2", "type \"Jev\"", "Typed into the field", .done, [80, 40, 430, 90, 120, 80]),
            step("a3", "click 852 116", "Pressed Search", .done, [90, 40, 410, 3260, 120, 100], waited: 3000),
            step("a4", "check \"Results for Jev\"", "Confirmed one result", .done, [60, 30, 300, 0, 0, 70]),
        ]
        let t2 = TaskRecord(id: "7", title: "Rename the Q4 deck in Finder", state: "done", started: now.addingTimeInterval(-7200), ended: now.addingTimeInterval(-7186), mode: "background")
        let t3 = TaskRecord(id: "6", title: "Find the Kitehouse invoice in Mail", state: "done", started: now.addingTimeInterval(-14400), ended: now.addingTimeInterval(-14378), mode: "dry-run")
        let t4 = TaskRecord(id: "5", title: "Book Thursday 3 pm with Sam", state: "stopped", started: now.addingTimeInterval(-90000), ended: now.addingTimeInterval(-89991), mode: "background")
        s.tasks = [current, t1, t2, t3, t4]
        return s
    }
}

struct VisualEffect: NSViewRepresentable {
    let material: NSVisualEffectView.Material
    func makeNSView(context: Context) -> NSVisualEffectView {
        let v = NSVisualEffectView()
        v.material = material
        v.blendingMode = .behindWindow
        v.state = .active
        return v
    }
    func updateNSView(_ v: NSVisualEffectView, context: Context) {}
}
