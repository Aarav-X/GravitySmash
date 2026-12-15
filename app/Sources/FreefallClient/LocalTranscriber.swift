import AVFoundation
import Foundation
import Speech

/// Push-to-talk speech to text on this Mac, with Apple's Speech framework
/// (on-device whenever the Mac supports it). With it, voice works with any
/// planner model and needs no transcription key: the recording stays on the
/// Mac and the brain receives the words as a typed request.
public final class LocalTranscriber: @unchecked Sendable {
    public enum Failure: Error { case notAllowed, unavailable }

    private let queue = DispatchQueue(label: "ai.freefall.local-speech")
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var latest = ""
    private var ended = false  // the recognizer gave its final result or an error
    private var onDone: ((String) -> Void)?

    public init() {}

    public static var allowed: Bool { SFSpeechRecognizer.authorizationStatus() == .authorized }
    public static var undecided: Bool { SFSpeechRecognizer.authorizationStatus() == .notDetermined }

    /// Shows the macOS prompt once; `then` runs on the main queue.
    public static func requestPermission(_ then: @escaping (Bool) -> Void) {
        SFSpeechRecognizer.requestAuthorization { s in DispatchQueue.main.async { then(s == .authorized) } }
    }

    public func start() throws {
        guard Self.allowed else { throw Failure.notAllowed }
        let recognizer = SFSpeechRecognizer(locale: Locale.current) ?? SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
        guard let recognizer, recognizer.isAvailable else { throw Failure.unavailable }
        let req = SFSpeechAudioBufferRecognitionRequest()
        req.shouldReportPartialResults = true
        if recognizer.supportsOnDeviceRecognition { req.requiresOnDeviceRecognition = true }
        queue.sync {
            task?.cancel()
            request = req
            latest = ""
            ended = false
            onDone = nil
        }
        let t = recognizer.recognitionTask(with: req) { [weak self] result, error in
            guard let self else { return }
            self.queue.async {
                guard self.request === req else { return }  // a newer recording took over
                // The final result can come back empty after good partials
                // (on-device recognition does this): keep the last words heard.
                if let words = result?.bestTranscription.formattedString, !words.isEmpty { self.latest = words }
                if error != nil || result?.isFinal == true {
                    self.ended = true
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

    /// Ends the recording. `then` gets the words, possibly empty, on the main queue.
    public func finish(_ then: @escaping (String) -> Void) {
        queue.async {
            guard let req = self.request else { DispatchQueue.main.async { then("") }; return }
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

    public func cancel() {
        queue.async {
            self.task?.cancel()
            self.reset()
        }
    }

    private func deliver() {  // on queue
        guard let then = onDone else { return }
        let text = latest.trimmingCharacters(in: .whitespacesAndNewlines)
        task?.finish()
        reset()
        DispatchQueue.main.async { then(text) }
    }

    private func reset() {  // on queue
        request = nil
        task = nil
        onDone = nil
        latest = ""
        ended = false
    }
}
