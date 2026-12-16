import AVFoundation
import Foundation

/// Spoken replies: every `say` line is spoken as it arrives.
///
/// The default engine is the on-device voice (AVSpeechSynthesizer): no key,
/// no network. The optional cloud voice uses the OpenAI key the app already
/// keeps for the brain, streams PCM and starts playing on the first chunk.
/// It is off by default and falls back to the on-device voice without a key.
/// `stop()` silences either engine at once (talk shortcut, Esc).
public protocol SpeechEngine: AnyObject {
    var name: String { get }
    /// Queue one line; lines play in order.
    func speak(_ text: String)
    /// Stop now and drop everything queued.
    func stop()
    /// Playback activity, used for first-audio timing and the echo guard.
    var onPlaybackStart: (() -> Void)? { get set }
    var onPlaybackFinish: (() -> Void)? { get set }
    var onPlaybackLevel: ((Double) -> Void)? { get set }
    /// True for engines that deliver the callbacks above themselves.
    var reportsPlayback: Bool { get }
    var isSpeaking: Bool { get }
    var lastPlaybackActiveAt: Double? { get }
}

public extension SpeechEngine {
    var onPlaybackStart: (() -> Void)? { get { nil } set {} }
    var onPlaybackFinish: (() -> Void)? { get { nil } set {} }
    var onPlaybackLevel: ((Double) -> Void)? { get { nil } set {} }
    var reportsPlayback: Bool { false }
    var isSpeaking: Bool { false }
    var lastPlaybackActiveAt: Double? { nil }
}

public enum SpeechClock {
    public static func now() -> Double { Double(DispatchTime.now().uptimeNanoseconds) / 1e9 }
}

// MARK: - Sentence streaming

/// Incremental sentence splitter matching the brain's rules: `.`, `!`, `?`
/// end a sentence only before whitespace/end, never abbreviations (`Dr.`,
/// `Mr.`, `e.g.`), decimals (`3.5`) or URLs (`example.com`).
public struct SentenceSplitter {
    private var buffer: [Character] = []
    private var pending = false
    private static let terminators: Set<Character> = [".", "!", "?"]
    private static let closers: Set<Character> = ["\"", "'", "”", "’", ")", "]", "}"]
    private static let abbreviations: Set<String> = [
        "approx", "corp", "co", "dept", "dr", "e.g", "est", "etc", "fig", "i.e", "inc", "jr",
        "ltd", "max", "min", "mr", "mrs", "ms", "no", "p", "pp", "prof", "sr", "st", "vs", "vol",
    ]

    public init() {}

    public mutating func feed(_ chunk: String) -> [String] {
        var out: [String] = []
        for ch in chunk {
            if pending {
                if ch.isWhitespace {
                    if Self.isBoundary(buffer) {
                        let text = String(buffer).trimmingCharacters(in: .whitespacesAndNewlines)
                        if !text.isEmpty { out.append(text) }
                        buffer.removeAll(keepingCapacity: true)
                    } else {
                        buffer.append(ch)
                    }
                    pending = false
                } else if Self.terminators.contains(ch) || Self.closers.contains(ch) {
                    buffer.append(ch)
                } else {
                    buffer.append(ch)
                    pending = false
                }
            } else {
                buffer.append(ch)
                if Self.terminators.contains(ch) { pending = true }
            }
        }
        return out
    }

    public mutating func flush() -> [String] {
        let text = String(buffer).trimmingCharacters(in: .whitespacesAndNewlines)
        buffer.removeAll(keepingCapacity: true)
        pending = false
        return text.isEmpty ? [] : [text]
    }

    private static func isBoundary(_ chars: [Character]) -> Bool {
        var chars = chars
        while let last = chars.last, last.isWhitespace { chars.removeLast() }
        while let last = chars.last, closers.contains(last) {
            chars.removeLast()
            while let w = chars.last, w.isWhitespace { chars.removeLast() }
        }
        guard let last = chars.last else { return false }
        if last != "." { return true }
        let body = chars.dropLast()
        if let b = body.last, b == "." { return true }
        var i = body.endIndex
        while i > body.startIndex {
            let prev = body.index(before: i)
            let c = body[prev]
            if c.isLetter || c.isNumber || c == "." { i = prev } else { break }
        }
        let token = String(body[i...])
        if token.isEmpty { return true }
        let low = token.lowercased()
        if Self.abbreviations.contains(low) { return false }
        let parts = token.split(separator: ".", omittingEmptySubsequences: false)
        if parts.count >= 2, parts.allSatisfy({ $0.count == 1 && ($0.first?.isLetter ?? false) }) { return false }
        if token.count == 1, let c = token.first, c.isUppercase, token != "I", token != "A" { return false }
        return true
    }
}

/// Splits incoming `say` text and queues each sentence immediately, tracking
/// first-audio latency and playback activity for the echo guard.
public final class StreamingSpeaker: SpeechEngine {
    public let engine: SpeechEngine
    private let clock: () -> Double
    private let nominalPlaybackLevel: Double
    private let lock = NSLock()
    private var splitter = SentenceSplitter()
    private var waitingForFirstAudio = true
    private var firstQueuedAt: Double?
    private var active = false
    private var outstanding = 0
    private var _isSpeaking = false
    private var _lastPlaybackActiveAt: Double?
    private var _firstAudioLatency: Double?

    public var name: String { engine.name }
    public var reportsPlayback: Bool { true }
    /// Called when the first sentence of a reply starts playing.
    public var onFirstAudioStart: (() -> Void)?
    public var onFirstAudioLatency: ((Double) -> Void)?
    public var onLog: ((String) -> Void)?
    /// (playback level, time) updates while audio is scheduled/playing; level 0 marks playback idle.
    public var onPlaybackActivity: ((Double, Double) -> Void)?
    public var onPlaybackStart: (() -> Void)?
    public var onPlaybackFinish: (() -> Void)?
    public var onPlaybackLevel: ((Double) -> Void)?

    public var firstAudioLatency: Double? {
        lock.lock(); defer { lock.unlock() }
        return _firstAudioLatency
    }

    public var firstAudioLatencyMs: Double? { firstAudioLatency.map { $0 * 1000 } }

    public var isSpeaking: Bool {
        lock.lock()
        let own = active || _isSpeaking
        lock.unlock()
        return own || engine.isSpeaking
    }

    public var lastPlaybackActiveAt: Double? {
        lock.lock(); defer { lock.unlock() }
        return _lastPlaybackActiveAt
    }

    public init(engine: SpeechEngine, clock: @escaping () -> Double = SpeechClock.now, nominalPlaybackLevel: Double = 0.25) {
        self.engine = engine
        self.clock = clock
        self.nominalPlaybackLevel = nominalPlaybackLevel
        engine.onPlaybackStart = { [weak self] in self?.enginePlaybackStarted() }
        engine.onPlaybackFinish = { [weak self] in self?.enginePlaybackFinished() }
        engine.onPlaybackLevel = { [weak self] level in self?.enginePlaybackLevel(level) }
    }

    /// Feed streamed text; complete sentences are queued immediately.
    @discardableResult
    public func feed(_ text: String) -> [String] {
        lock.lock()
        let sentences = splitter.feed(text)
        lock.unlock()
        for sentence in sentences { enqueue(sentence) }
        return sentences
    }

    /// Flush any trailing fragment at the end of a line/event.
    @discardableResult
    public func flush() -> [String] {
        lock.lock()
        let sentences = splitter.flush()
        lock.unlock()
        for sentence in sentences { enqueue(sentence) }
        return sentences
    }

    /// One complete `say` event: split and queue its sentences.
    public func speak(_ text: String) {
        _ = feed(text)
        _ = flush()
    }

    /// Stop now and drop every queued sentence.
    public func stop() {
        lock.lock()
        splitter = SentenceSplitter()
        waitingForFirstAudio = true
        firstQueuedAt = nil
        outstanding = 0
        active = false
        _isSpeaking = false
        let now = clock()
        _lastPlaybackActiveAt = now
        lock.unlock()
        engine.stop()
        onPlaybackActivity?(0, now)
        onPlaybackFinish?()
    }

    private func enqueue(_ raw: String) {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        let now = clock()
        lock.lock()
        active = true
        _isSpeaking = true
        outstanding += 1
        if waitingForFirstAudio && firstQueuedAt == nil { firstQueuedAt = now }
        _lastPlaybackActiveAt = now
        lock.unlock()
        onPlaybackActivity?(nominalPlaybackLevel, now)
        engine.speak(text)
        if !engine.reportsPlayback {
            lock.lock()
            let waiting = waitingForFirstAudio
            lock.unlock()
            if waiting { enginePlaybackStarted() }
        }
    }

    private func enginePlaybackStarted() {
        let now = clock()
        lock.lock()
        active = true
        _isSpeaking = true
        _lastPlaybackActiveAt = now
        var latency: Double?
        if waitingForFirstAudio, let queued = firstQueuedAt {
            latency = max(0, now - queued)
            _firstAudioLatency = latency
            waitingForFirstAudio = false
            firstQueuedAt = nil
        }
        let firstCallback = onFirstAudioStart
        let latencyCallback = onFirstAudioLatency
        let logger = onLog
        let startCallback = onPlaybackStart
        lock.unlock()
        onPlaybackActivity?(nominalPlaybackLevel, now)
        startCallback?()
        if let latency {
            let message = "speech: first audio after \(Int((latency * 1000).rounded())) ms (\(engine.name))"
            if let logger { logger(message) } else { NSLog("Freefall: %@", message) }
            firstCallback?()
            latencyCallback?(latency)
        }
    }

    private func enginePlaybackLevel(_ level: Double) {
        let now = clock()
        lock.lock()
        active = true
        _isSpeaking = true
        _lastPlaybackActiveAt = now
        lock.unlock()
        onPlaybackLevel?(level)
        onPlaybackActivity?(level, now)
    }

    private func enginePlaybackFinished() {
        let now = clock()
        var done = false
        lock.lock()
        outstanding = max(0, outstanding - 1)
        _lastPlaybackActiveAt = now
        if outstanding == 0 && !engine.isSpeaking {
            active = false
            _isSpeaking = false
            waitingForFirstAudio = true
            firstQueuedAt = nil
            done = true
        }
        lock.unlock()
        if done {
            onPlaybackActivity?(0, now)
            onPlaybackFinish?()
        }
    }
}

/// What the user picked in Settings > Voice.
public struct SpeechSettings: Equatable, Sendable {
    public enum Engine: String, CaseIterable, Sendable {
        case system  // on-device, default
        case openai  // cloud, optional
    }

    /// Spoken replies are opt-in: off unless the user turned them on.
    public var enabled = false
    public var engine: Engine = .system
    /// On-device: an AVSpeechSynthesisVoice identifier (nil = the system
    /// voice for the user's language). Cloud: an OpenAI voice name.
    public var voice: String?
    /// 0...1, 0.5 is normal speed.
    public var rate: Double = 0.5

    public init(enabled: Bool = false, engine: Engine = .system, voice: String? = nil, rate: Double = 0.5) {
        self.enabled = enabled
        self.engine = engine
        self.voice = voice
        self.rate = rate
    }

    public static let cloudVoices = ["alloy", "ash", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer"]
}

public enum Speech {
    /// The engine for these settings, or nil when voice is off. The cloud
    /// voice needs an OpenAI key; without one the on-device voice speaks.
    public static func make(_ s: SpeechSettings, openAIKey: () -> String?) -> SpeechEngine? {
        guard s.enabled else { return nil }
        let local = SystemSpeech(voice: s.engine == .system ? s.voice : nil, rate: s.rate)
        if s.engine == .openai, let key = openAIKey()?.trimmingCharacters(in: .whitespacesAndNewlines), !key.isEmpty {
            let voice = s.voice.flatMap { SpeechSettings.cloudVoices.contains($0) ? $0 : nil } ?? "alloy"
            return OpenAISpeech(key: key, voice: voice, rate: s.rate, fallback: local)
        }
        return local
    }
}

// MARK: - On-device

public final class SystemSpeech: NSObject, SpeechEngine, AVSpeechSynthesizerDelegate, @unchecked Sendable {
    public let name = "system"
    let synth = AVSpeechSynthesizer()
    let voice: AVSpeechSynthesisVoice?
    let rate: Float
    public var onPlaybackStart: (() -> Void)?
    public var onPlaybackFinish: (() -> Void)?
    public var onPlaybackLevel: ((Double) -> Void)?
    private var _lastPlaybackActiveAt: Double?
    public var lastPlaybackActiveAt: Double? { _lastPlaybackActiveAt }
    public var reportsPlayback: Bool { true }
    public var isSpeaking: Bool { synth.isSpeaking }

    public init(voice: String? = nil, rate: Double = 0.5) {
        self.voice = voice.flatMap { AVSpeechSynthesisVoice(identifier: $0) }
        // AVSpeechUtterance's own scale: 0...1, default 0.5.
        let lo = Double(AVSpeechUtteranceMinimumSpeechRate), hi = Double(AVSpeechUtteranceMaximumSpeechRate)
        self.rate = Float(lo + (hi - lo) * min(1, max(0, rate)))
        super.init()
        synth.delegate = self
    }

    /// The utterance `speak` plays for a line; nil for a blank one.
    public func utterance(_ text: String) -> AVSpeechUtterance? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return nil }
        let u = AVSpeechUtterance(string: t)
        u.voice = voice
        u.rate = rate
        return u
    }

    public func speak(_ text: String) {
        guard let u = utterance(text) else { return }
        synth.speak(u)  // queued after anything still speaking
    }

    public func stop() {
        synth.stopSpeaking(at: .immediate)
        _lastPlaybackActiveAt = SpeechClock.now()
    }

    public func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didStart utterance: AVSpeechUtterance) {
        _lastPlaybackActiveAt = SpeechClock.now()
        onPlaybackStart?()
    }

    public func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        _lastPlaybackActiveAt = SpeechClock.now()
        onPlaybackFinish?()
    }

    public func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        _lastPlaybackActiveAt = SpeechClock.now()
        onPlaybackFinish?()
    }

    /// Installed voices for the Settings picker: (identifier, "Name (language)").
    public static var voices: [(id: String, name: String)] {
        AVSpeechSynthesisVoice.speechVoices()
            .sorted { ($0.language, $0.name) < ($1.language, $1.name) }
            .map { ($0.identifier, "\($0.name) (\($0.language))") }
    }
}

// MARK: - Cloud (OpenAI), streamed

/// Where streamed PCM16 24 kHz mono audio goes. `VoicePlayer` plays it.
public protocol PCMSink: AnyObject {
    func play(_ pcm: Data)
    func flush()
}

extension VoicePlayer: PCMSink {}

public final class OpenAISpeech: SpeechEngine {
    public let name = "openai"
    public static let endpoint = URL(string: "https://api.openai.com/v1/audio/speech")!
    public static let model = "gpt-4o-mini-tts"
    /// 100 ms of PCM16 at 24 kHz: the first chunk played, and each after it.
    static let chunkBytes = 4_800

    /// Bytes of the response body as they arrive; throws on a non-2xx status.
    public typealias Fetch = (URLRequest) -> AsyncThrowingStream<Data, Error>

    let key: String
    let voice: String
    let speed: Double
    let sink: PCMSink
    let fetch: Fetch
    let fallback: SpeechEngine?
    /// Plain-words errors (never the key), for the client log.
    public var onError: ((String) -> Void)?
    public var onPlaybackStart: (() -> Void)?
    public var onPlaybackFinish: (() -> Void)?
    public var onPlaybackLevel: ((Double) -> Void)?
    public private(set) var lastPlaybackActiveAt: Double?
    public var reportsPlayback: Bool { true }

    private let lock = NSLock()
    private var queue: [String] = []
    private var worker: Task<Void, Never>?
    private var generation = 0
    private var playing = false

    public var isSpeaking: Bool {
        lock.lock()
        let own = playing || worker != nil || !queue.isEmpty
        lock.unlock()
        return own || (fallback?.isSpeaking ?? false)
    }

    public init(key: String, voice: String = "alloy", rate: Double = 0.5, sink: PCMSink = VoicePlayer(),
                fallback: SpeechEngine? = nil, fetch: @escaping Fetch = OpenAISpeech.urlSessionFetch) {
        self.key = key
        self.voice = voice
        // 0.5 -> 1x; 0 -> 0.5x; 1 -> 2x (the API takes 0.25...4).
        self.speed = pow(2, (min(1, max(0, rate)) - 0.5) * 2)
        self.sink = sink
        self.fallback = fallback
        self.fetch = fetch
        if let fallback {
            fallback.onPlaybackStart = { [weak self] in self?.onPlaybackStart?() }
            fallback.onPlaybackFinish = { [weak self] in self?.onPlaybackFinish?() }
            fallback.onPlaybackLevel = { [weak self] level in self?.onPlaybackLevel?(level) }
        }
    }

    public func request(for text: String) -> URLRequest {
        var r = URLRequest(url: Self.endpoint)
        r.httpMethod = "POST"
        r.timeoutInterval = 20
        r.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let body: [String: Any] = ["model": Self.model, "input": text, "voice": voice, "response_format": "pcm",
                                   "speed": (speed * 100).rounded() / 100]
        r.httpBody = try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])
        return r
    }

    public func speak(_ text: String) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        lock.lock()
        queue.append(String(t.prefix(4_000)))
        let start = worker == nil
        let gen = generation
        if start { worker = Task { [weak self] in await self?.drain(gen) } }
        lock.unlock()
    }

    public func stop() {
        lock.lock()
        generation += 1
        queue.removeAll()
        worker?.cancel()
        worker = nil
        playing = false
        lastPlaybackActiveAt = SpeechClock.now()
        lock.unlock()
        sink.flush()
        fallback?.stop()
    }

    func next(_ gen: Int) -> String? {
        lock.lock()
        defer { lock.unlock() }
        guard gen == generation, !queue.isEmpty else {
            if gen == generation { worker = nil }
            return nil
        }
        return queue.removeFirst()
    }

    func current(_ gen: Int) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return gen == generation && !Task.isCancelled
    }

    /// One line at a time; each line's audio is scheduled while it streams,
    /// so the player starts on the first chunk and lines stay in order.
    func drain(_ gen: Int) async {
        while let text = next(gen) {
            var pending = Data()
            var played = false
            var started = false
            do {
                for try await bytes in fetch(request(for: text)) {
                    guard current(gen) else { return }
                    pending.append(bytes)
                    while pending.count >= Self.chunkBytes {
                        playChunk(Data(pending.prefix(Self.chunkBytes)), started: &started)
                        pending.removeFirst(Self.chunkBytes)
                        played = true
                    }
                }
                guard current(gen) else { return }
                let even = pending.count - pending.count % 2
                if even > 0 {
                    playChunk(Data(pending.prefix(even)), started: &started)
                    played = true
                }
            } catch {
                guard current(gen) else { return }
                onError?("cloud voice failed: \(Self.describe(error)); using the on-device voice")
                if !played { fallback?.speak(text) }
            }
            if played {
                finishPlayedLine()
                onPlaybackFinish?()
            }
        }
        finishDrain(gen)
    }

    private func finishPlayedLine() {
        lock.lock()
        lastPlaybackActiveAt = SpeechClock.now()
        if queue.isEmpty { playing = false }
        lock.unlock()
    }

    private func finishDrain(_ gen: Int) {
        lock.lock()
        if gen == generation { playing = false }
        lock.unlock()
    }

    private func playChunk(_ data: Data, started: inout Bool) {
        sink.play(data)
        let now = SpeechClock.now()
        lock.lock()
        playing = true
        lastPlaybackActiveAt = now
        lock.unlock()
        if !started {
            started = true
            onPlaybackStart?()
        }
        onPlaybackLevel?(AudioLevel.rms(pcm16: data))
    }

    public enum FetchError: Error, Equatable { case status(Int) }

    static func describe(_ error: Error) -> String {
        if case FetchError.status(let code) = error { return "HTTP \(code)" }
        return (error as? URLError).map { "network error \($0.code.rawValue)" } ?? "error"
    }

    /// URLSession streaming: yields the body in pieces as they arrive.
    public static func urlSessionFetch(_ request: URLRequest) -> AsyncThrowingStream<Data, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let (bytes, response) = try await URLSession.shared.bytes(for: request)
                    if let http = response as? HTTPURLResponse, !(200..<300).contains(http.statusCode) {
                        throw FetchError.status(http.statusCode)
                    }
                    var buf = Data()
                    buf.reserveCapacity(chunkBytes)
                    for try await b in bytes {
                        buf.append(b)
                        if buf.count >= chunkBytes {
                            continuation.yield(buf)
                            buf = Data()
                            buf.reserveCapacity(chunkBytes)
                        }
                    }
                    if !buf.isEmpty { continuation.yield(buf) }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}
