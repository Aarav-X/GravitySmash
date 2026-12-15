import Foundation
import FreefallCore

/// Hands-free listening on this Mac: the mic stays open, speech becomes text
/// on-device (LocalTranscriber), and only a sentence that starts with
/// "Freefall" becomes a request (WakeWord). About a second of silence ends a
/// sentence. Nothing leaves the Mac until a request is made.
///
/// The owner runs the microphone and feeds `append`; everything here runs on
/// the main queue.
public final class HandsFreeListener {
    /// A request, without the wake word.
    public var onRequest: ((String) -> Void)?
    /// The current sentence is (true) or is no longer (false) addressed to
    /// Freefall: for the overlay.
    public var onAddressed: ((Bool) -> Void)?
    /// Listening cannot go on (Dictation off, permission, language); it stopped.
    public var onFailure: ((LocalTranscriber.Problem) -> Void)?

    public private(set) var running = false

    let silence: TimeInterval
    let followUp: TimeInterval
    let rotateAfter: TimeInterval
    private var current: LocalTranscriber?
    private var words = ""
    private var lastChange = Date()
    private var sessionStart = Date()
    private var awaitingUntil: Date?
    private var addressed = false
    private var timer: Timer?

    /// - Parameters:
    ///   - silence: a pause this long ends a sentence.
    ///   - followUp: after a bare "Freefall", how long the next sentence counts.
    ///   - rotateAfter: restart a quiet recognition session this often
    ///     (recognition sessions are not meant to run for minutes).
    public init(silence: TimeInterval = 1.0, followUp: TimeInterval = 6, rotateAfter: TimeInterval = 50) {
        self.silence = silence
        self.followUp = followUp
        self.rotateAfter = rotateAfter
    }

    public func start() throws {
        guard !running else { return }
        try begin()
        running = true
        let t = Timer(timeInterval: 0.2, repeats: true) { [weak self] _ in self?.tick() }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    public func stop() {
        guard running else { return }
        running = false
        timer?.invalidate()
        timer = nil
        current?.cancel()
        current = nil
        awaitingUntil = nil
        setAddressed(false)
    }

    /// One 24 kHz mono PCM16 chunk from the microphone.
    public func append(_ chunk: Data) { current?.append(chunk) }

    // MARK: -

    /// A fresh recognition session; the previous one, if any, is the caller's.
    private func begin() throws {
        let t = LocalTranscriber()
        t.onPartial = { [weak self, weak t] text in
            guard let self, let t, t === self.current else { return }
            self.words = text
            self.lastChange = Date()
            self.setAddressed(self.awaiting || WakeWord.addressed(text))
        }
        t.onEnded = { [weak self, weak t] heard in
            guard let self, let t, t === self.current, self.running else { return }
            self.endedEarly(heard)
        }
        try t.start()
        current = t
        words = ""
        lastChange = Date()
        sessionStart = Date()
    }

    private var awaiting: Bool { awaitingUntil.map { $0 > Date() } ?? false }

    private func tick() {
        guard running else { return }
        let now = Date()
        if let until = awaitingUntil, until <= now {
            awaitingUntil = nil
            if words.isEmpty { setAddressed(false) }
        }
        if !words.isEmpty, now.timeIntervalSince(lastChange) >= silence {
            endSentence()
        } else if words.isEmpty, now.timeIntervalSince(sessionStart) >= rotateAfter {
            restart()
        }
    }

    /// A pause after some words: the words heard so far are the sentence.
    /// The session is closed before the next one starts, so only one
    /// recognition task ever runs.
    private func endSentence() {
        let text = words
        let follow = awaiting
        current?.cancel()
        current = nil
        do { try begin() } catch { fail(error); return }
        handle(.words(text), follow: follow)
    }

    private func restart() {
        current?.cancel()
        current = nil
        do { try begin() } catch { fail(error) }
    }

    private func endedEarly(_ heard: LocalTranscriber.Heard) {
        let follow = awaiting
        current?.cancel()
        current = nil
        do { try begin() } catch { fail(error); return }
        handle(heard, follow: follow)
    }

    func handle(_ heard: LocalTranscriber.Heard, follow: Bool) {
        switch heard {
        case .words(let text):
            switch WakeWord.parse(text) {
            case .command(let request):
                awaitingUntil = nil
                setAddressed(false)
                onRequest?(request)
            case .wakeOnly:
                awaitingUntil = Date().addingTimeInterval(followUp)
                setAddressed(true)
            case .notForUs:
                if follow {
                    awaitingUntil = nil
                    setAddressed(false)
                    onRequest?(text)
                } else if !awaiting {
                    setAddressed(false)
                }
            }
        case .nothing(let problem):
            switch problem {
            case .dictationOff, .noOnDeviceModel, .notAllowed, .restricted, .unavailable:
                stop()
                onFailure?(problem)
            case .noSpeech, .failed:
                if !awaiting { setAddressed(false) }
            }
        }
    }

    private func fail(_ error: Error) {
        stop()
        onFailure?(error as? LocalTranscriber.Problem ?? .unavailable)
    }

    private func setAddressed(_ on: Bool) {
        guard on != addressed else { return }
        addressed = on
        onAddressed?(on)
    }
}
