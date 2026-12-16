import AVFoundation
import Foundation

/// Spoken replies: every `say` line is spoken as it arrives.
///
/// The default engine is the on-device voice (AVSpeechSynthesizer): no key,
/// no network. The optional cloud voices use a key the app already keeps for
/// the brain: OpenAI streams PCM and starts playing on the first chunk; Groq
/// (Orpheus) answers each sentence with a short WAV. They are off by default
/// and fall back to the on-device voice without a key.
/// `stop()` silences either engine at once (talk shortcut, Esc).
public protocol SpeechEngine: AnyObject {
    var name: String { get }
    /// Queue one line; lines play in order.
    func speak(_ text: String)
    /// Stop now and drop everything queued.
    func stop()
}

/// What the user picked in Settings > Voice.
public struct SpeechSettings: Equatable, Sendable {
    public enum Engine: String, CaseIterable, Sendable {
        case system  // on-device, default
        case openai  // cloud, optional
        case groq    // cloud, optional

        /// The cloud service behind this engine; nil for the on-device voice.
        public var cloud: CloudVoice? {
            switch self {
            case .system: return nil
            case .openai: return .openai
            case .groq: return .groq
            }
        }
    }

    /// Spoken replies are opt-in: off unless the user turned them on.
    public var enabled = false
    public var engine: Engine = .system
    /// On-device: an AVSpeechSynthesisVoice identifier (nil = the system
    /// voice for the user's language). Cloud: one of that service's voices.
    public var voice: String?
    /// 0...1, 0.5 is normal speed.
    public var rate: Double = 0.5

    public init(enabled: Bool = false, engine: Engine = .system, voice: String? = nil, rate: Double = 0.5) {
        self.enabled = enabled
        self.engine = engine
        self.voice = voice
        self.rate = rate
    }

}

/// A text-to-speech service the cloud voice can use.
public struct CloudVoice: Equatable, Sendable {
    public enum Audio: Sendable { case pcm, wav }

    public let name: String
    /// The Keychain account (and env var) holding its key.
    public let keyAccount: String
    public let endpoint: URL
    public let model: String
    public let voices: [String]
    public let defaultVoice: String
    /// `pcm`: raw PCM16 24 kHz mono, streamed. `wav`: one WAV file per request.
    public let audio: Audio
    /// The longest `input` one request takes; longer lines are split.
    public let maxInput: Int
    /// Whether the API takes a `speed` field (the rate slider).
    public let takesSpeed: Bool

    public static let openai = CloudVoice(
        name: "openai", keyAccount: "OPENAI_API_KEY", endpoint: URL(string: "https://api.openai.com/v1/audio/speech")!,
        model: "gpt-4o-mini-tts", voices: ["alloy", "ash", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer"],
        defaultVoice: "alloy", audio: .pcm, maxInput: 4_000, takesSpeed: true)

    /// Groq's Orpheus voices: WAV only, at most 200 characters per request.
    public static let groq = CloudVoice(
        name: "groq", keyAccount: "GROQ_API_KEY", endpoint: URL(string: "https://api.groq.com/openai/v1/audio/speech")!,
        model: "canopylabs/orpheus-v1-english", voices: ["autumn", "diana", "hannah", "austin", "daniel", "troy"],
        defaultVoice: "hannah", audio: .wav, maxInput: 200, takesSpeed: false)
}

public enum Speech {
    /// The engine for these settings, or nil when voice is off. A cloud voice
    /// needs its service's key (`key` returns it for `s.engine`); without
    /// one the on-device voice speaks.
    public static func make(_ s: SpeechSettings, key: () -> String?) -> SpeechEngine? {
        guard s.enabled else { return nil }
        let local = SystemSpeech(voice: s.engine == .system ? s.voice : nil, rate: s.rate)
        if let cloud = s.engine.cloud, let k = key()?.trimmingCharacters(in: .whitespacesAndNewlines), !k.isEmpty {
            let voice = s.voice.flatMap { cloud.voices.contains($0) ? $0 : nil } ?? cloud.defaultVoice
            return CloudSpeech(service: cloud, key: k, voice: voice, rate: s.rate, fallback: local)
        }
        return local
    }
}

// MARK: - On-device

public final class SystemSpeech: SpeechEngine {
    public let name = "system"
    let synth = AVSpeechSynthesizer()
    let voice: AVSpeechSynthesisVoice?
    let rate: Float

    public init(voice: String? = nil, rate: Double = 0.5) {
        self.voice = voice.flatMap { AVSpeechSynthesisVoice(identifier: $0) }
        // AVSpeechUtterance's own scale: 0...1, default 0.5.
        let lo = Double(AVSpeechUtteranceMinimumSpeechRate), hi = Double(AVSpeechUtteranceMaximumSpeechRate)
        self.rate = Float(lo + (hi - lo) * min(1, max(0, rate)))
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

    public func stop() { synth.stopSpeaking(at: .immediate) }

    /// Installed voices for the Settings picker: (identifier, "Name (language)").
    public static var voices: [(id: String, name: String)] {
        AVSpeechSynthesisVoice.speechVoices()
            .sorted { ($0.language, $0.name) < ($1.language, $1.name) }
            .map { ($0.identifier, "\($0.name) (\($0.language))") }
    }
}

// MARK: - Cloud (OpenAI, Groq)

/// Where streamed PCM16 24 kHz mono audio goes. `VoicePlayer` plays it.
public protocol PCMSink: AnyObject {
    func play(_ pcm: Data)
    func flush()
}

extension VoicePlayer: PCMSink {}

public final class CloudSpeech: SpeechEngine {
    public var name: String { service.name }
    public let service: CloudVoice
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

    private let lock = NSLock()
    private var queue: [String] = []
    private var worker: Task<Void, Never>?
    private var generation = 0

    public init(service: CloudVoice = .openai, key: String, voice: String? = nil, rate: Double = 0.5,
                sink: PCMSink = VoicePlayer(), fallback: SpeechEngine? = nil,
                fetch: @escaping Fetch = CloudSpeech.urlSessionFetch) {
        self.service = service
        self.key = key
        self.voice = voice ?? service.defaultVoice
        // 0.5 -> 1x; 0 -> 0.5x; 1 -> 2x (the API takes 0.25...4).
        self.speed = pow(2, (min(1, max(0, rate)) - 0.5) * 2)
        self.sink = sink
        self.fallback = fallback
        self.fetch = fetch
    }

    public func request(for text: String) -> URLRequest {
        var r = URLRequest(url: service.endpoint)
        r.httpMethod = "POST"
        r.timeoutInterval = 20
        r.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var body: [String: Any] = ["model": service.model, "input": text, "voice": voice,
                                   "response_format": service.audio == .pcm ? "pcm" : "wav"]
        if service.takesSpeed { body["speed"] = (speed * 100).rounded() / 100 }
        r.httpBody = try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])
        return r
    }

    public func speak(_ text: String) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        lock.lock()
        queue.append(contentsOf: Self.pieces(t, max: service.maxInput))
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

    /// Split a line into requests of at most `max` characters: at sentence
    /// ends, else at commas, else at spaces, else hard. Short lines stay whole.
    static func pieces(_ text: String, max: Int) -> [String] {
        var out: [String] = []
        var rest = Substring(text)
        while rest.count > max {
            let head = rest.prefix(max)
            let cut = [".", "!", "?", ";", ":", ",", " "].lazy
                .compactMap { mark in head.lastIndex(where: { String($0) == mark }) }
                .first { head.distance(from: head.startIndex, to: $0) >= max / 3 }
            let end = cut.map { head.index(after: $0) } ?? head.endIndex
            let piece = rest[..<end].trimmingCharacters(in: .whitespaces)
            if !piece.isEmpty { out.append(piece) }
            rest = rest[end...].drop { $0 == " " }
        }
        let last = rest.trimmingCharacters(in: .whitespaces)
        if !last.isEmpty { out.append(last) }
        return out
    }

    /// One request at a time, in order. PCM is scheduled while it streams,
    /// so the player starts on the first chunk; a WAV plays once it is in
    /// (one sentence), while the next one is fetched.
    func drain(_ gen: Int) async {
        while let text = next(gen) {
            if service.audio == .wav {
                await playWAV(text, gen)
                continue
            }
            var pending = Data()
            var played = false
            do {
                for try await bytes in fetch(request(for: text)) {
                    guard current(gen) else { return }
                    pending.append(bytes)
                    while pending.count >= Self.chunkBytes {
                        sink.play(pending.prefix(Self.chunkBytes))
                        pending.removeFirst(Self.chunkBytes)
                        played = true
                    }
                }
                guard current(gen) else { return }
                let even = pending.count - pending.count % 2
                if even > 0 { sink.play(pending.prefix(even)); played = true }
            } catch {
                guard current(gen) else { return }
                onError?("cloud voice failed: \(Self.describe(error)); using the on-device voice")
                if !played { fallback?.speak(text) }
            }
        }
    }

    func playWAV(_ text: String, _ gen: Int) async {
        var body = Data()
        do {
            for try await bytes in fetch(request(for: text)) {
                guard current(gen) else { return }
                body.append(bytes)
            }
            guard current(gen) else { return }
            guard let pcm = WAV.pcm24kMono(body) else { throw FetchError.badAudio }
            var at = 0
            while at < pcm.count {
                let end = min(at + Self.chunkBytes, pcm.count)
                sink.play(pcm.subdata(in: at..<end))
                at = end
            }
        } catch {
            guard current(gen) else { return }
            onError?("cloud voice failed: \(Self.describe(error)); using the on-device voice")
            fallback?.speak(text)
        }
    }

    public enum FetchError: Error, Equatable { case status(Int), badAudio }

    static func describe(_ error: Error) -> String {
        if case FetchError.status(let code) = error { return "HTTP \(code)" }
        if case FetchError.badAudio = error { return "unreadable audio" }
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

/// Reads the WAV files a cloud voice returns into the player's format.
public enum WAV {
    /// PCM16 24 kHz mono from a 16-bit PCM WAV of any rate and channel
    /// count, or nil when it is not one. A data size of 0 or past the end
    /// (streamed WAVs) means "to the end of the file".
    public static func pcm24kMono(_ d: Data) -> Data? {
        let b = [UInt8](d)
        func u16(_ i: Int) -> Int { Int(b[i]) | Int(b[i + 1]) << 8 }
        func u32(_ i: Int) -> Int { u16(i) | u16(i + 2) << 16 }
        func tag(_ i: Int) -> String { String(decoding: b[i..<i + 4], as: UTF8.self) }
        guard b.count >= 12, tag(0) == "RIFF", tag(8) == "WAVE" else { return nil }
        var i = 12
        var channels = 0, rate = 0, bits = 0, format = 0
        while i + 8 <= b.count {
            let id = tag(i), size = u32(i + 4), start = i + 8
            if id == "fmt ", start + 16 <= b.count {
                format = u16(start); channels = u16(start + 2); rate = u32(start + 4); bits = u16(start + 14)
                if format == 0xFFFE, start + 26 <= b.count { format = u16(start + 24) }  // WAVE_FORMAT_EXTENSIBLE
            } else if id == "data" {
                guard format == 1, bits == 16, channels > 0, rate > 0 else { return nil }
                let end = (size == 0 || start + size > b.count) ? b.count : start + size
                return convert(Array(b[start..<end]), channels: channels, rate: rate)
            }
            i = start + size + (size & 1)
        }
        return nil
    }

    static func convert(_ raw: [UInt8], channels: Int, rate: Int) -> Data {
        let frames = raw.count / (2 * channels)
        if channels == 1 && rate == 24_000 { return Data(raw[0..<frames * 2]) }
        var mono = [Double](repeating: 0, count: frames)
        for f in 0..<frames {
            var sum = 0
            for c in 0..<channels {
                let i = (f * channels + c) * 2
                sum += Int(Int16(bitPattern: UInt16(raw[i]) | UInt16(raw[i + 1]) << 8))
            }
            mono[f] = Double(sum) / Double(channels)
        }
        // Linear resampling: fine for speech.
        let outCount = rate == 24_000 ? frames : Int((Double(frames) * 24_000 / Double(rate)).rounded(.down))
        var out = Data(capacity: outCount * 2)
        for n in 0..<outCount {
            let pos = Double(n) * Double(rate) / 24_000
            let j = Int(pos), t = pos - Double(j)
            let a = mono[min(j, frames - 1)], c = mono[min(j + 1, frames - 1)]
            let v = Int16(clamping: Int((a + (c - a) * t).rounded()))
            out.append(UInt8(truncatingIfNeeded: v)); out.append(UInt8(truncatingIfNeeded: v >> 8))
        }
        return out
    }
}
