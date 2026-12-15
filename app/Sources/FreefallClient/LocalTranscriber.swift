import AVFoundation
import Foundation
import Speech

/// Push-to-talk speech to text on this Mac, with Apple's Speech framework,
/// on-device only. With it, voice works with any planner model and needs no
/// transcription key: the recording never leaves the Mac and the brain
/// receives the words as a typed request.
public final class LocalTranscriber: @unchecked Sendable {
    /// Why nothing was heard, in words the overlay can show (40 chars max).
    public enum Problem: Error, Equatable {
        case notAllowed  // Speech Recognition denied in System Settings
        case restricted  // a profile or Screen Time blocks it
        case noOnDeviceModel  // the language has no on-device recognizer installed
        case dictationOff  // on-device recognition needs Dictation turned on
        case unavailable
        case noSpeech  // nothing said: back to idle, no message
        case failed

        public var message: String? {
            switch self {
            case .notAllowed: return "Allow Speech Recognition"
            case .restricted: return "Speech recognition is restricted"
            case .noOnDeviceModel: return "Add language: Keyboard › Dictation"
            case .dictationOff: return "Turn on Dictation in System Settings"
            case .unavailable: return "Speech recognition unavailable"
            case .noSpeech: return nil
            case .failed: return "Didn't catch that"
            }
        }
    }

    public enum Heard: Equatable {
        case words(String)
        case nothing(Problem)
    }

    private let queue = DispatchQueue(label: "ai.freefall.local-speech")
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var latest = ""
    private var lastError: Error?
    private var ended = false  // the recognizer gave its final result or an error
    private var onDone: ((Heard) -> Void)?

    /// Main queue: the words so far, each time they change (hands-free uses
    /// this to notice the end of a sentence).
    public var onPartial: ((String) -> Void)?
    /// Main queue: recognition ended on its own (an error or a final result)
    /// before `finish`, with the words so far.
    public var onEnded: ((Heard) -> Void)?

    public init() {}

    public static var undecided: Bool { SFSpeechRecognizer.authorizationStatus() == .notDetermined }

    /// Shows the macOS prompt once; `then` runs on the main queue.
    public static func requestPermission(_ then: @escaping (Bool) -> Void) {
        SFSpeechRecognizer.requestAuthorization { s in DispatchQueue.main.async { then(s == .authorized) } }
    }

    /// The recognizer for the first preferred language that has one. Never
    /// another language: a Mac set to a language without a recognizer gets an
    /// error, not English guesses.
    static func recognizer(preferred: [String] = Locale.preferredLanguages) -> SFSpeechRecognizer? {
        for id in preferred {
            if let r = SFSpeechRecognizer(locale: Locale(identifier: id)) { return r }
        }
        return nil
    }

    public func start() throws {
        switch SFSpeechRecognizer.authorizationStatus() {
        case .authorized: break
        case .restricted: throw Problem.restricted
        default: throw Problem.notAllowed
        }
        guard let recognizer = Self.recognizer() else { throw Problem.noOnDeviceModel }
        // On-device only, so "the recording stays on this Mac" always holds.
        guard recognizer.supportsOnDeviceRecognition else { throw Problem.noOnDeviceModel }
        guard recognizer.isAvailable else { throw Problem.unavailable }
        let req = SFSpeechAudioBufferRecognitionRequest()
        req.shouldReportPartialResults = true
        req.requiresOnDeviceRecognition = true
        queue.sync {
            task?.cancel()
            request = req
            latest = ""
            lastError = nil
            ended = false
            onDone = nil
        }
        let t = recognizer.recognitionTask(with: req) { [weak self] result, error in
            guard let self else { return }
            self.queue.async {
                guard self.request === req else { return }  // a newer recording took over
                // The final result can come back empty after good partials
                // (on-device recognition does this): keep the last words heard.
                if let words = result?.bestTranscription.formattedString, !words.isEmpty, words != self.latest {
                    self.latest = words
                    if let onPartial = self.onPartial { DispatchQueue.main.async { onPartial(words) } }
                }
                if let error { self.lastError = error }
                if error != nil || result?.isFinal == true {
                    self.ended = true
                    if self.onDone == nil, let onEnded = self.onEnded {
                        let heard = Self.outcome(words: self.latest, error: self.lastError)
                        DispatchQueue.main.async { onEnded(heard) }
                    }
                    self.deliver()
                }
            }
        }
        queue.sync { task = t }
    }

    /// One 24 kHz mono PCM16 little-endian chunk from `MicStreamer`.
    public func append(_ chunk: Data) {
        let n = chunk.count / 2
        guard n > 0,
              let buf = AVAudioPCMBuffer(pcmFormat: PCMConverter.outputFormat, frameCapacity: AVAudioFrameCount(n)),
              let dst = buf.int16ChannelData?[0] else { return }
        buf.frameLength = AVAudioFrameCount(n)
        chunk.withUnsafeBytes { raw in
            for i in 0..<n { dst[i] = Int16(littleEndian: raw.loadUnaligned(fromByteOffset: i * 2, as: Int16.self)) }
        }
        queue.sync { request }?.append(buf)
    }

    /// Ends the recording. `then` gets the words or why there are none, on
    /// the main queue.
    public func finish(_ then: @escaping (Heard) -> Void) {
        queue.async {
            guard let req = self.request else { DispatchQueue.main.async { then(.nothing(.noSpeech)) }; return }
            self.onDone = then
            if self.ended { self.deliver(); return }
            req.endAudio()
            // Never leave the overlay waiting if the recognizer goes quiet.
            self.queue.asyncAfter(deadline: .now() + 5) { [weak self, weak req] in
                guard let self, let req, self.request === req else { return }
                self.deliver()
            }
        }
    }

    /// Drops the recording and any result still to come (Esc, Stop).
    public func cancel() {
        queue.async {
            self.task?.cancel()
            self.reset()
        }
    }

    /// Words win over an error that came after them; otherwise the error says
    /// what to fix.
    static func outcome(words: String, error: Error?) -> Heard {
        let text = words.trimmingCharacters(in: .whitespacesAndNewlines)
        if !text.isEmpty { return .words(text) }
        guard let error else { return .nothing(.noSpeech) }
        return .nothing(problem(for: error as NSError))
    }

    /// Recognizer errors (kAFAssistantErrorDomain) people hit first; any
    /// other error shows "Didn't catch that".
    static func problem(for e: NSError) -> Problem {
        switch (e.domain, e.code) {
        case ("kAFAssistantErrorDomain", 1101): return .dictationOff  // Siri and Dictation are disabled
        case ("kAFAssistantErrorDomain", 1110): return .noSpeech  // no speech detected
        case ("kAFAssistantErrorDomain", 203), ("kAFAssistantErrorDomain", 216),
             ("kAFAssistantErrorDomain", 301): return .noSpeech  // retry / cancelled
        default: return .failed
        }
    }

    private func deliver() {  // on queue
        guard let then = onDone else { return }
        let heard = Self.outcome(words: latest, error: lastError)
        task?.finish()
        reset()
        DispatchQueue.main.async { then(heard) }
    }

    private func reset() {  // on queue
        request = nil
        task = nil
        onDone = nil
        latest = ""
        lastError = nil
        ended = false
    }
}
