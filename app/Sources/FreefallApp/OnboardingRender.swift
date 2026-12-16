import AppKit
import FreefallClient
import FreefallCore
import SwiftUI

/// `FreefallApp --render-onboarding DIR`: every onboarding screen to PNG with
/// SwiftUI's ImageRenderer, light and dark, at 2x. Needs no visible screen,
/// no window server capture, no brain, no microphone. A throwaway Keychain
/// service is used so no real key is read, and settings live in a throwaway suite.
@MainActor
enum OnboardingRender {
    struct Shot {
        let name: String
        let step: OnboardingStep
        var guide: GuidePhase = .idle
        /// Accessibility, Screen Recording, Microphone; nil = this Mac's real state.
        var grants: [Bool]? = [true, false, false]
        /// The speech installer as shown (no brain is asked).
        var speech: SpeechInstall = OnboardingRender.speech()
        var keyCheck: KeyCheckPhase = .idle
        var manualOpen: Bool?
        /// What Ollama reports for Local; nil = no answer (the default alone).
        var local: [ModelCatalog.Entry]?
        var setup: (AppState) -> Void = { _ in }
    }

    /// `--shot onboarding-<name>`; the old seven-page names still work.
    nonisolated static func step(named n: String) -> OnboardingStep {
        switch n {
        case "share": return .share
        case "permissions": return .permissions
        case "voice": return .voice
        case "modes", "try", "practice": return .practice
        default: return .agent  // "", "agent", "model"
        }
    }

    /// Fake accounts for the agent page: no CLI runs while rendering.
    static func accounts(_ signedIn: [AgentCLI]) -> [AgentCLI: AgentAccount] {
        Dictionary(uniqueKeysWithValues: AgentCLI.allCases.map { ($0, signedIn.contains($0) ? .signedIn : .missing) })
    }

    /// A fake installer state: `ready` installed, `downloading` at `progress`.
    nonisolated static func speech(ready: [String] = [], downloading: String? = nil, progress: Double = 0) -> SpeechInstall {
        var s = SpeechInstall()
        for m in LocalSpeechModel.all { s.status(line: "\(m.id) \(ready.contains(m.id) ? "ready" : "missing")") }
        if let downloading, s.begin(downloading) { s.install(line: "progress \(progress)") }
        return s
    }

    static let shots: [Shot] = [
        Shot(name: "1-agent", step: .agent) { s in
            s.agentAccounts = accounts([.codex, .claude, .antigravity])
            s.chatgptSignIn = .chatgpt
        },
        Shot(name: "1-agent-chatgpt", step: .agent) { s in
            s.agentAccounts = accounts([.codex, .claude])
            s.chatgptSignIn = .chatgpt
            s.provider = ChatGPTPlan.providerName
            s.model = "default"
        },
        Shot(name: "1-agent-manual", step: .agent, keyCheck: .done(.refused)) { s in
            s.agentAccounts = accounts([])
            s.provider = "Anthropic"
            s.model = BrainLaunch.provider(named: "Anthropic").defaultModel
        },
        Shot(name: "1-agent-openrouter", step: .agent) { s in
            s.agentAccounts = accounts([])
            s.provider = "OpenRouter"
            s.model = BrainLaunch.provider(named: "OpenRouter").defaultModel
        },
        Shot(name: "1-agent-openrouter-saved-id", step: .agent) { s in  // a saved id not in the menu
            s.agentAccounts = accounts([])
            s.provider = "OpenRouter"
            s.model = "x-ai/grok-5"
        },
        // Every provider's priced menu, closed; Local with what Ollama reports, and with no answer.
        provider("OpenAI"), provider("Anthropic"), provider("Gemini"), provider("DeepSeek"),
        provider("Local", local: localFound), provider("Local", suffix: "-no-answer"),
        Shot(name: "1-agent-checking", step: .agent) { s in
            s.agentAccounts = Dictionary(uniqueKeysWithValues: AgentCLI.allCases.map { ($0, AgentAccount.checking) })
        },
        Shot(name: "1-share", step: .share),
        Shot(name: "1-share-private", step: .share) { s in s.captureMode = .app; s.privateApp = "Safari" },
        Shot(name: "2-permissions", step: .permissions),
        Shot(name: "2-permissions-none", step: .permissions, grants: [false, false, false]),
        Shot(name: "2-permissions-all", step: .permissions, grants: [true, true, true]),
        Shot(name: "3-voice", step: .voice),
        Shot(name: "3-voice-downloading", step: .voice,
             speech: speech(ready: ["whisper:small"], downloading: LocalSpeechModel.defaultID, progress: 0.68)),
        Shot(name: "3-voice-ready", step: .voice, speech: speech(ready: [LocalSpeechModel.defaultID])) { s in
            s.speechModel = LocalSpeechModel.defaultID
            s.voiceOn = true
        },
        Shot(name: "4-practice", step: .practice),
        Shot(name: "4-practice-typing", step: .practice, guide: .typing),
        Shot(name: "4-practice-done", step: .practice, guide: .done),
    ]

    /// Vision models a Mac might have pulled, as Ollama would report them.
    static let localFound = OllamaModels.entries(vision: ["gemma4:26b", "qwen2.5vl:7b", "gemma3:4b"])

    /// The agent page with a manual provider picked on its default model, no key saved.
    static func provider(_ name: String, suffix: String = "", local: [ModelCatalog.Entry]? = nil) -> Shot {
        Shot(name: "1-agent-\(name.lowercased())\(suffix)", step: .agent, local: local) { s in
            s.agentAccounts = accounts([])
            s.provider = name
            s.model = BrainLaunch.provider(named: name).defaultModel
        }
    }

    /// A fresh state shaped like a first launch: OpenAI picked, no key, Live
    /// off, consent given (so the later steps show their normal state).
    static func reset(_ s: AppState) {
        s.keyIsSaved = { _ in false }  // a first launch: no key saved, no Keychain read
        s.provider = "OpenAI"
        s.model = "gpt-6-luna"
        s.chatgptSignIn = .missing
        s.agentAccounts = accounts([])
        s.speechModel = ""
        s.captureMode = .screen
        s.privateApp = ""
        s.mode = .background
        s.voiceOn = false
        s.voiceEngine = .system
        s.voiceLocal = false
        s.confirmRisky = true
        s.demo = .idle
        s.consent = Disclosure.Consent(accepted: Set(s.recipients(includeLive: false)))
    }

    static func run(to dir: String) -> Bool {
        KeychainStore.service = "ai.freefall.onboarding-render"
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        let out = URL(fileURLWithPath: dir)
        try? FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
        // Settings in a throwaway suite, removed afterwards: the user's own are never read or written.
        guard let store = UserDefaults(suiteName: suite) else { return false }
        store.removePersistentDomain(forName: suite)
        AppState.store = store
        HistoryStore.enabled = false
        defer { store.removePersistentDomain(forName: suite) }
        let state = AppState.shared
        var ok = true
        for shot in shots {
            for scheme in [ColorScheme.light, .dark] {
                reset(state)
                shot.setup(state)
                let appearance = NSAppearance(named: scheme == .dark ? .darkAqua : .aqua)
                app.appearance = appearance
                let view = OnboardingView(state: state, flow: .walked(to: shot.step), guide: shot.guide,
                                          previewGrants: shot.grants, speechPreview: shot.speech,
                                          keyCheck: shot.keyCheck, manualOpen: shot.manualOpen)
                    .environment(\.onboardingStatic, true)
                    .environment(\.localModelsPreview, shot.local)
                    .environment(\.colorScheme, scheme)
                let r = ImageRenderer(content: view)
                r.scale = 2
                var image: CGImage?
                (appearance ?? NSAppearance.currentDrawing()).performAsCurrentDrawingAppearance { image = r.cgImage }
                ok = write(image, to: out.appendingPathComponent("\(shot.name)-\(scheme == .dark ? "dark" : "light").png")) && ok
            }
        }
        // The model menu's rows, open, as a static list (a pop-up cannot be captured while open).
        func first(_ p: String) -> String { BrainLaunch.provider(named: p).defaultModel }
        let menus: [(name: String, provider: String, model: String, local: [ModelCatalog.Entry]?)] = [
            ("1-agent-model-menu", "OpenRouter", first("OpenRouter"), nil),
            ("1-agent-model-menu-saved-id", "OpenRouter", "x-ai/grok-5", nil),
            ("1-agent-model-menu-openai", "OpenAI", first("OpenAI"), nil),
            ("1-agent-model-menu-anthropic", "Anthropic", first("Anthropic"), nil),
            ("1-agent-model-menu-gemini", "Gemini", first("Gemini"), nil),
            ("1-agent-model-menu-deepseek", "DeepSeek", first("DeepSeek"), nil),
            ("1-agent-model-menu-local", "Local", first("Local"), localFound),
            ("1-agent-model-menu-local-no-answer", "Local", first("Local"), nil),
            ("1-agent-model-menu-local-saved-id", "Local", "llava:13b", localFound),
        ]
        for (name, provider, model, local) in menus {
            for scheme in [ColorScheme.light, .dark] {
                let appearance = NSAppearance(named: scheme == .dark ? .darkAqua : .aqua)
                app.appearance = appearance
                let r = ImageRenderer(content: ModelMenuPreview(provider: provider, model: model, local: local)
                    .environment(\.colorScheme, scheme))
                r.scale = 2
                var image: CGImage?
                (appearance ?? NSAppearance.currentDrawing()).performAsCurrentDrawingAppearance { image = r.cgImage }
                ok = write(image, to: out.appendingPathComponent("\(name)-\(scheme == .dark ? "dark" : "light").png")) && ok
            }
        }
        return ok
    }

    static func write(_ image: CGImage?, to file: URL) -> Bool {
        guard let image, let png = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]),
              (try? png.write(to: file)) != nil else {
            print("failed \(file.path)")
            return false
        }
        print(file.path)
        return true
    }

    static let suite = "ai.freefall.app.onboarding-render"
}
