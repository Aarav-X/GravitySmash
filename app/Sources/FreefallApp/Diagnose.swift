import AppKit
import AVFoundation
import ApplicationServices
import CoreGraphics
import FreefallClient
import FreefallCore

/// `--diagnose <file> [--set-talk combo]`: a headless check of everything the
/// push-to-talk path needs (permissions, the listen-only event tap, which
/// global shortcuts are really free, the stored settings, the brain port and
/// the microphone signal). It asks for the permissions the way the app does,
/// writes a plain report to `<file>` and exits. Launch it with
/// `open -a Freefall.app --args --diagnose /tmp/report.txt` so the system
/// attributes the permission prompts to Freefall itself.
enum Diagnose {
    static func run(outFile: String, argv: [String]) {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        var lines: [String] = []
        func p(_ s: String) { lines.append(s) }
        p("== Freefall diagnose \(ISO8601DateFormatter().string(from: Date())) ==")
        p("bundle: \(Bundle.main.bundlePath)")
        p("version: \(Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "?")")
        p("localization: \(Bundle.main.preferredLocalizations.joined(separator: ","))")

        // 1. Permissions, one at a time: ask the way the app does, then wait
        //    for the answer so the report shows the final state.
        func wait(_ ok: () -> Bool, _ seconds: Double) -> Bool {
            let end = Date().addingTimeInterval(seconds)
            while Date() < end {
                if ok() { return true }
                RunLoop.current.run(until: Date().addingTimeInterval(0.25))
            }
            return ok()
        }
        let screenBefore = CGPreflightScreenCaptureAccess()
        if !screenBefore {
            _ = CGRequestScreenCaptureAccess()
            _ = wait({ CGPreflightScreenCaptureAccess() }, 30)
        }
        p("screen recording: \(CGPreflightScreenCaptureAccess() ? "granted" : "NOT granted (after granting, quit and reopen the app)") (before: \(screenBefore))")
        let axBefore = AXIsProcessTrusted()
        if !axBefore {
            _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary)
            _ = wait({ AXIsProcessTrusted() }, 30)
        }
        p("accessibility: \(AXIsProcessTrusted() ? "granted" : "NOT granted") (before: \(axBefore))")
        var mic = AVCaptureDevice.authorizationStatus(for: .audio)
        let micBefore = mic
        if mic == .notDetermined {
            AVCaptureDevice.requestAccess(for: .audio) { _ in }
            _ = wait({ AVCaptureDevice.authorizationStatus(for: .audio) != .notDetermined }, 30)
            mic = AVCaptureDevice.authorizationStatus(for: .audio)
        }
        p("microphone: \(["not determined", "restricted", "denied", "granted"][min(Int(mic.rawValue), 3)]) (before: \(["not determined", "restricted", "denied", "granted"][min(Int(micBefore.rawValue), 3)]))")

        // 2. The listen-only event tap (Input Monitoring or Accessibility).
        let tap = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .listenOnly,
                                    eventsOfInterest: UserInputTap.mask,
                                    callback: { _, _, e, _ in Unmanaged.passUnretained(e) }, userInfo: nil)
        p("listen-only event tap: \(tap != nil ? "installed" : "REFUSED (Input Monitoring or Accessibility missing)")")
        if let tap { CFMachPortInvalidate(tap) }

        // 3. Which global shortcuts are really free.
        let d = UserDefaults.standard
        let symbolic = AppState.symbolicHotKeys
        let sources = AppState.keyboardSources
        let combos = ["control+space", "control+shift+space", "control+s", "option+space", "control+option+space",
                      "control+cmd+space", "cmd+shift+space", "control+option+s", "control+k", "option+s",
                      "control+shift+s", "control+option+k"]
        var usable: [String] = []
        for c in combos {
            guard let sc = Shortcut(c) else { p("hotkey \(c): unparsable"); continue }
            let hk = Hotkey(id: 77, keyCode: UInt32(sc.keyCode), modifiers: sc.carbonModifiers, down: {}, up: {})
            let held = SystemShortcuts.holds(sc, symbolicHotKeys: symbolic, keyboardSources: sources)
            let ok = hk.registered && !held
            p("hotkey \(sc.display) [\(c)]: carbon=\(hk.registered ? "free" : "TAKEN by another app") systemHolds=\(held) -> \(ok ? "USABLE" : "unusable")")
            if ok { usable.append(c) }
        }
        p("usable talk shortcuts: \(usable.joined(separator: ", "))")

        // 4. Stored settings.
        if let data = d.data(forKey: CompanionSettings.defaultsKey),
           let s = try? JSONDecoder().decode(CompanionSettings.self, from: data) {
            p("stored shortcuts: talk=\(s.talk.display) stop=\(s.stop?.display ?? "none") open=\(s.open?.display ?? "none")")
        } else {
            p("stored shortcuts: none (defaults: talk \(Shortcut.defaultTalk.display))")
        }
        p("talkMovedOffControlSpace: \(d.bool(forKey: CompanionSettings.talkMovedKey))")
        p("speechModel=\(d.string(forKey: "speechModel") ?? "") voiceLanguage=\(d.string(forKey: "voiceLanguage") ?? "") voiceLocal=\(d.bool(forKey: "voiceLocal"))")
        p("provider=\(d.string(forKey: "provider") ?? "") model=\(d.string(forKey: "model") ?? "")")
        let url = d.string(forKey: "brainURL") ?? ""
        p("brainURL: \(url)")
        if let u = URL(string: url), let h = u.host, let port = u.port {
            p("brain listening on \(h):\(port): \(BrainProcess.listening(host: h, port: port))")
        }

        // 5. Microphone signal (1.5 s).
        let engine = AVAudioEngine()
        let input = engine.inputNode
        var peak: Float = 0
        input.installTap(onBus: 0, bufferSize: 2048, format: input.outputFormat(forBus: 0)) { buf, _ in
            if let ch = buf.floatChannelData?[0] {
                for i in 0..<Int(buf.frameLength) { let v = abs(ch[i]); if v > peak { peak = v } }
            }
        }
        do {
            try engine.start()
            Thread.sleep(forTimeInterval: 1.5)
            engine.stop()
        } catch {
            p("microphone engine failed to start: \(error.localizedDescription)")
        }
        input.removeTap(onBus: 0)
        p(String(format: "microphone peak over 1.5 s: %.4f (%@)", peak, peak > 0.01 ? "signal" : "SILENCE"))

        // 6. Optional: store a new talk shortcut.
        if let i = argv.firstIndex(of: "--set-talk"), i + 1 < argv.count, let sc = Shortcut(argv[i + 1]) {
            var s = CompanionSettings.load(from: d)
            s.talk = sc
            if s.stop == sc { s.stop = nil }
            if s.open == sc { s.open = nil }
            if let data = try? JSONEncoder().encode(s) {
                d.set(data, forKey: CompanionSettings.defaultsKey)
                p("talk shortcut set to \(sc.display) [\(argv[i + 1])]")
            }
        }

        try? lines.joined(separator: "\n").appending("\n").write(toFile: outFile, atomically: true, encoding: .utf8)
        exit(0)
    }
}
