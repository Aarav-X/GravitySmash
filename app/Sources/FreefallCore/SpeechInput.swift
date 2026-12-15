import Foundation

/// Where push-to-talk audio is turned into text.
public enum SpeechInput: String, CaseIterable, Sendable {
    /// This Mac, unless an OpenAI key is saved: people who already use OpenAI keep cloud transcription.
    case auto
    /// Apple's on-device recognizer. No key, and the audio never leaves the computer.
    case apple
    /// The brain's speech-to-text provider (OpenAI by default).
    case cloud

    public func usesAppleSpeech(hasOpenAIKey: Bool) -> Bool {
        switch self {
        case .apple: return true
        case .cloud: return false
        case .auto: return !hasOpenAIKey
        }
    }
}
