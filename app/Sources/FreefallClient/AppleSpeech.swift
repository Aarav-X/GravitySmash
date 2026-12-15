import AVFoundation
import Foundation
import Speech

/// Speech to text on this Mac with Apple's recognizer. No key, and the audio
/// never leaves the computer: recognition is always on-device. If this Mac
/// cannot do that for the language, it fails instead of falling back to
/// Apple's servers.
public enum AppleSpeech {
    public enum Failure: Error, LocalizedError, Equatable {
        case denied, restricted, unavailable, onDeviceUnavailable, dictationOff, noSpeech, failed(code: Int, why: String)

        public var errorDescription: String? {
            switch self {
            case .denied: return "Speech recognition is off. Turn it on in System Settings > Privacy & Security > Speech Recognition."
            case .restricted: return "Speech recognition is restricted on this Mac."
            case .unavailable: return "Speech recognition is not available right now."
            case .onDeviceUnavailable: return "This language is not set up for on-device speech. Add it in System Settings > Keyboard > Dictation."
            case .dictationOff: return "Dictation is off. Turn it on in System Settings > Keyboard > Dictation."
            case .noSpeech: return "Heard no speech."
            case .failed(let code, let why): return "Could not transcribe (\(code)): \(why)"
            }
        }

        /// Short enough for the overlay.
        public var short: String {
            switch self {
            case .denied: return "Speech access is off"
            case .restricted: return "Speech is restricted"
            case .unavailable: return "Speech unavailable"
            case .onDeviceUnavailable: return "Add dictation language"
            case .dictationOff: return "Turn on Dictation"
            case .noSpeech: return "Heard nothing"
            case .failed(let code, _): return "Speech error \(code)"
            }
        }
    }

    public static var status: SFSpeechRecognizerAuthorizationStatus { SFSpeechRecognizer.authorizationStatus() }

    /// Asks once; the system remembers the answer.
    public static func requestAccess() async -> SFSpeechRecognizerAuthorizationStatus {
        guard status == .notDetermined else { return status }
        return await withCheckedContinuation { c in
            SFSpeechRecognizer.requestAuthorization { c.resume(returning: $0) }
        }
    }

    /// `pcm` is 24 kHz mono 16-bit little-endian, as the mic streamer produces it.
    public static func transcribe(pcm: Data, sampleRate: Double = 24_000,
                                  locales: [Locale] = preferredLocales(),
                                  availability: (Locale) -> Availability = systemAvailability) async throws -> String {
        // A tap on the talk key is not a request: skip the recognizer for under a quarter second.
        guard Double(pcm.count / 2) >= sampleRate * minimumSeconds else { throw Failure.noSpeech }
        switch await requestAccess() {
        case .authorized: break
        case .restricted: throw Failure.restricted
        default: throw Failure.denied
        }
        let recognizer: SFSpeechRecognizer
        switch chooseLocale(preferred: locales, availability: availability) {
        case .success(let r): recognizer = r.recognizer
        case .failure(let failure): throw failure
        }
        guard let buffer = floatBuffer(pcm, sampleRate: sampleRate) else { throw Failure.failed(code: 0, why: "bad audio") }

        let request = SFSpeechAudioBufferRecognitionRequest()
        request.requiresOnDeviceRecognition = true  // never Apple's servers
        request.shouldReportPartialResults = false
        request.addsPunctuation = false  // "scroll down", not "Scroll down."
        request.taskHint = .dictation
        request.append(buffer)
        request.endAudio()

        let once = Once()
        // Apple: keep the recognizer alive until its task has finished.
        defer { withExtendedLifetime(recognizer) {} }  // runs after the await below
        let text: String = try await {
            try await withCheckedThrowingContinuation { cont in
                let task = recognizer.recognitionTask(with: request) { result, error in
                    if let result, result.isFinal {
                        if once.fire() { cont.resume(returning: result.bestTranscription.formattedString) }
                    } else if let error {
                        // "No speech detected" arrives as an error with an empty result.
                        if once.fire() { cont.resume(throwing: Self.map(error)) }
                    }
                }
                // A recognizer that never answers must not hang the overlay on "thinking".
                DispatchQueue.global().asyncAfter(deadline: .now() + 20) {
                    if once.fire() {
                        task.cancel()
                        cont.resume(throwing: Failure.failed(code: 0, why: "timed out"))
                    }
                }
            }
        }()
        let out = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !out.isEmpty else { throw Failure.noSpeech }
        return out
    }

    public static let minimumSeconds = 0.25

    /// What this Mac can do for a language.
    public enum Availability: Equatable { case unsupported, serverOnly, onDevice }

    /// The user's languages in order (System Settings > General > Language & Region).
    public static func preferredLocales() -> [Locale] {
        var list = Locale.preferredLanguages.map { Locale(identifier: $0) }
        if list.isEmpty { list = [Locale.current] }
        return list
    }

    public static func systemAvailability(_ locale: Locale) -> Availability {
        guard let r = SFSpeechRecognizer(locale: locale), r.isAvailable else { return .unsupported }
        return r.supportsOnDeviceRecognition ? .onDevice : .serverOnly
    }

    /// The first language, in the user's order, that this Mac can recognise at all. Languages it cannot
    /// recognise are skipped. If that first language needs a server, this fails with
    /// `onDeviceUnavailable` so the user can add it under Dictation: it never switches to another
    /// language (a Swedish speaker would get English guesses) and never to a server.
    static func chooseLocale(preferred: [Locale], availability: (Locale) -> Availability) -> Result<Chosen, Failure> {
        for locale in preferred {
            switch availability(locale) {
            case .onDevice:
                if let r = SFSpeechRecognizer(locale: locale) { return .success(Chosen(locale: locale, recognizer: r)) }
            case .serverOnly: return .failure(.onDeviceUnavailable)
            case .unsupported: continue
            }
        }
        return .failure(.unavailable)
    }

    struct Chosen { let locale: Locale; let recognizer: SFSpeechRecognizer }

    static func map(_ error: Error) -> Failure {
        let ns = error as NSError
        let msg = ns.localizedDescription
        NSLog("AppleSpeech error: \(ns.domain) \(ns.code): \(msg)")
        if msg.localizedCaseInsensitiveContains("no speech") || ns.code == 1110 { return .noSpeech }
        // 1101 / 1107: the on-device service refuses to run while Siri and Dictation are off.
        if msg.localizedCaseInsensitiveContains("disabled") || [1101, 1107].contains(ns.code) { return .dictationOff }
        return .failed(code: ns.code, why: String(msg.prefix(80)))
    }

    static func floatBuffer(_ pcm: Data, sampleRate: Double) -> AVAudioPCMBuffer? {
        let frames = pcm.count / 2
        guard let format = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: sampleRate, channels: 1, interleaved: false),
              let buf = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(frames)),
              let out = buf.floatChannelData?[0] else { return nil }
        buf.frameLength = AVAudioFrameCount(frames)
        pcm.withUnsafeBytes { raw in
            for i in 0..<frames {
                let lo = UInt16(raw[2 * i]), hi = UInt16(raw[2 * i + 1])
                out[i] = Float(Int16(bitPattern: lo | hi << 8)) / 32768
            }
        }
        return buf
    }

    /// True the first time `fire()` is called, false after. Thread safe.
    final class Once: @unchecked Sendable {
        private let lock = NSLock()
        private var done = false
        func fire() -> Bool {
            lock.lock(); defer { lock.unlock() }
            if done { return false }
            done = true
            return true
        }
    }
}

/// Collects the mic chunks of one push-to-talk press. Chunks arrive on the audio thread.
public final class PCMCollector: @unchecked Sendable {
    private let lock = NSLock()
    private var data = Data()
    public init() {}
    public func append(_ chunk: Data) { lock.lock(); data.append(chunk); lock.unlock() }
    public func take() -> Data { lock.lock(); defer { lock.unlock() }; let d = data; data = Data(); return d }
}
