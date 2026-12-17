import Foundation

/// A launch with setup not marked done, but with everything setup would set
/// already in place (settings, Keychain and permissions kept from an earlier
/// install): no setup, only a short note that says how to talk. Setup shows
/// as before when any one piece is missing. Pure, so every gate is tested.
public enum SetupReadiness {
    /// A piece setup still has to set up.
    public enum Missing: String, CaseIterable, Sendable {
        /// Microphone, Screen Recording or Accessibility is not allowed.
        case permissions
        /// The Demo model, or a provider whose key is not saved.
        case planner
        /// The disclosure consent does not cover everyone who would receive data.
        case consent
        /// Speech to text has nowhere to go.
        case voice
    }

    /// What the app knows at launch.
    public struct Facts: Equatable, Sendable {
        /// Microphone, Screen Recording and Accessibility are all allowed (`PermissionsModel.allGranted`).
        public var permissionsGranted: Bool
        /// The chosen provider's name (`AppState.provider`).
        public var provider: String
        /// The Keychain accounts with a key saved (existence only).
        public var savedKeys: Set<String>
        /// The consent covers the current recipients (`AppState.disclosureAccepted`).
        public var consentCovered: Bool
        /// The on-device speech model chosen in the Voice step (`LocalSpeechModel` id), "" = the cloud.
        public var speechModel: String
        /// Settings > Voice "Voice stays on this Mac": a Whisper server on this Mac, no key.
        public var whisperServer: Bool
        /// The brain's `speech-model status` said the chosen model is ready
        /// on this Mac; nil when not asked yet.
        public var speechModelOnMac: Bool?
        /// The setup window is already on screen (reopened midway): it is
        /// brought forward and finished by hand, never skipped under the user.
        public var setupOnScreen: Bool

        public init(permissionsGranted: Bool, provider: String, savedKeys: Set<String>, consentCovered: Bool,
                    speechModel: String = "", whisperServer: Bool = false, speechModelOnMac: Bool? = nil,
                    setupOnScreen: Bool = false) {
            self.permissionsGranted = permissionsGranted
            self.provider = provider
            self.savedKeys = savedKeys
            self.consentCovered = consentCovered
            self.speechModel = speechModel
            self.whisperServer = whisperServer
            self.speechModelOnMac = speechModelOnMac
            self.setupOnScreen = setupOnScreen
        }
    }

    /// The key cloud speech to text needs: the brain's default STT is OpenAI's
    /// (`BrainLaunch.brainKeyAccounts` hands it over for that).
    public static let cloudSpeechKey = "OPENAI_API_KEY"

    /// Everything setup would still do, in setup's order. Empty: skip setup.
    public static func missing(_ f: Facts) -> [Missing] {
        var out: [Missing] = []
        if !plannerSet(f) { out.append(.planner) }
        if !f.consentCovered { out.append(.consent) }
        if !f.permissionsGranted { out.append(.permissions) }
        if !voiceSet(f) { out.append(.voice) }
        return out
    }

    /// Skip setup: nothing missing, and setup is not already on screen.
    public static func ready(_ f: Facts) -> Bool { !f.setupOnScreen && missing(f).isEmpty }

    /// A real model: not Demo, and its key saved or none needed (Local, or a
    /// signed-in account such as the ChatGPT plan), the agent step's `hasKey`.
    public static func plannerSet(_ f: Facts) -> Bool {
        let p = BrainLaunch.provider(named: f.provider)
        guard !p.scripted else { return false }
        return p.keyAccount.map { f.savedKeys.contains($0) } ?? true
    }

    /// The speech route the Voice step set up works: the chosen on-device
    /// model is on this Mac, or the Whisper server is set, or, for the
    /// cloud, its key is saved.
    public static func voiceSet(_ f: Facts) -> Bool {
        if LocalSpeechModel.named(f.speechModel) != nil { return f.speechModelOnMac == true }
        if f.whisperServer { return true }
        return f.savedKeys.contains(cloudSpeechKey)
    }

    /// The on-device model to ask the brain about, when it is the only thing
    /// left to know; nil when the answer would not change the outcome.
    public static func speechModelToCheck(_ f: Facts) -> String? {
        guard let m = LocalSpeechModel.named(f.speechModel), f.speechModelOnMac == nil else { return nil }
        var asked = f
        asked.speechModelOnMac = true
        return ready(asked) ? m.id : nil
    }

    /// The talk shortcut as the note shows it: "⌃ ⌥ space".
    public static func keys(_ s: Shortcut) -> String {
        let key = Shortcut.keyName(s.keyCode)
        return (s.modifiers.sorted().map(\.symbol) + [key == "Space" ? "space" : key]).joined(separator: " ")
    }

    /// The note's second line, from the talk shortcut in Settings.
    public static func talkLine(_ s: Shortcut) -> String { "Hold \(keys(s)) and say what to do." }

    /// The whole note for VoiceOver.
    public static func spoken(_ s: Shortcut) -> String { "Freefall is ready. Hold \(s.words) and say what to do." }
}
