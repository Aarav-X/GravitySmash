import AudioToolbox
import AVFoundation
import Combine
import Foundation

/// Converts any PCM buffer to 24 kHz mono 16-bit little-endian samples.
public final class PCMConverter {
    public static let outputFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 24_000, channels: 1, interleaved: true)!
    let converter: AVAudioConverter

    public init?(from input: AVAudioFormat) {
        guard let c = AVAudioConverter(from: input, to: Self.outputFormat) else { return nil }
        // A discrete microphone layout has no speaker positions for a mono
        // downmix. Core Audio may return full buffers of zeros in that case.
        // Take the first input channel, leaving standard layouts unchanged.
        if input.channelCount > 1,
           input.channelLayout?.layoutTag == (kAudioChannelLayoutTag_DiscreteInOrder | input.channelCount) {
            c.channelMap = [0]
        }
        converter = c
    }

    public func convert(_ buffer: AVAudioPCMBuffer) -> [Int16] {
        let ratio = Self.outputFormat.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio + 32)
        guard let out = AVAudioPCMBuffer(pcmFormat: Self.outputFormat, frameCapacity: capacity) else { return [] }
        var fed = false
        var err: NSError?
        converter.convert(to: out, error: &err) { _, status in
            if fed {
                status.pointee = .noDataNow
                return nil
            }
            fed = true
            status.pointee = .haveData
            return buffer
        }
        guard err == nil, let p = out.int16ChannelData else { return [] }
        return Array(UnsafeBufferPointer(start: p[0], count: Int(out.frameLength)))
    }
}

/// Collects samples and emits fixed-size chunks (default 40 ms at 24 kHz).
public struct PCMChunker {
    public let samplesPerChunk: Int
    var pending: [Int16] = []

    public init(chunkMs: Int = 40, sampleRate: Int = 24_000) {
        precondition((20...40).contains(chunkMs), "chunks are 20-40 ms")
        samplesPerChunk = sampleRate * chunkMs / 1000
    }

    /// Little-endian PCM16 chunks ready to send.
    public mutating func push(_ samples: [Int16]) -> [Data] {
        pending += samples
        var out: [Data] = []
        while pending.count >= samplesPerChunk {
            let chunk = pending.prefix(samplesPerChunk)
            pending.removeFirst(samplesPerChunk)
            out.append(Self.littleEndian(Array(chunk)))
        }
        return out
    }

    public mutating func flush() -> Data? {
        guard !pending.isEmpty else { return nil }
        defer { pending.removeAll() }
        return Self.littleEndian(pending)
    }

    public static func littleEndian(_ s: [Int16]) -> Data {
        var d = Data(capacity: s.count * 2)
        for v in s {
            let u = UInt16(bitPattern: v)
            d.append(UInt8(u & 0xFF))
            d.append(UInt8(u >> 8))
        }
        return d
    }
}

/// RMS level in 0...1 (dBFS -50...0 mapped linearly), drives the listening rings.
public enum AudioLevel {
    public static func rms(_ s: [Int16]) -> Double {
        guard !s.isEmpty else { return 0 }
        var sum = 0.0
        for v in s { let f = Double(v) / 32768; sum += f * f }
        return (sum / Double(s.count)).squareRoot()
    }

    /// RMS of little-endian PCM16 bytes (mic chunks / TTS chunks).
    public static func rms(pcm16 data: Data) -> Double {
        let n = data.count / 2
        guard n > 0 else { return 0 }
        return data.withUnsafeBytes { raw in
            let bytes = raw.bindMemory(to: UInt8.self)
            var sum = 0.0
            for i in 0..<n {
                let bits = UInt16(bytes[2 * i]) | (UInt16(bytes[2 * i + 1]) << 8)
                let f = Double(Int16(bitPattern: bits)) / 32768
                sum += f * f
            }
            return (sum / Double(n)).squareRoot()
        }
    }

    public static func level(_ s: [Int16]) -> Double {
        let r = rms(s)
        guard r > 0 else { return 0 }
        let db = 20 * log10(r)
        return min(1, max(0, (db + 50) / 50))
    }
}

/// Voice barge-in with an echo guard. It only consumes mic PCM the rest of the
/// app already opened (push-to-talk held or hands-free); it never opens the
/// microphone itself.
public final class BargeInDetector {
    /// Fired once sustained user speech clears the echo-guarded threshold.
    public var onBargeIn: (() -> Void)?
    /// True while push-to-talk (or live) has the microphone open.
    public var micAllowed: Bool = false
    /// Explicit hands-free listening permission.
    public var handsFree: Bool = false
    public var clock: () -> Double

    public let requiredFrames: Int
    public let minSpeechRms: Double
    public let echoMargin: Double
    public let playbackFloor: Double
    public let playbackHold: Double
    public let decayTau: Double

    private let lock = NSLock()
    private var envelope = 0.0
    private var envelopeAt: Double?
    private var _lastPlaybackActiveAt: Double?
    private var playbackActive = false
    private var consecutive = 0
    private var latched = false

    public var isListeningAllowed: Bool { micAllowed || handsFree }

    public var lastPlaybackActiveAt: Double? {
        lock.lock(); defer { lock.unlock() }
        return _lastPlaybackActiveAt
    }

    public var isPlaybackActive: Bool {
        lock.lock(); defer { lock.unlock() }
        return playbackActive
    }

    /// Current decayed playback echo envelope (RMS).
    public var echoEnvelope: Double {
        let now = clock()
        lock.lock(); defer { lock.unlock() }
        return currentEnvelope(at: now)
    }

    public init(clock: @escaping () -> Double = SpeechClock.now, requiredFrames: Int = 2,
                minSpeechRms: Double = 0.06, echoMargin: Double = 1.15, playbackFloor: Double = 0.25,
                playbackHold: Double = 0.25, decayTau: Double = 0.5,
                micAllowed: Bool = false, handsFree: Bool = false) {
        self.clock = clock
        self.requiredFrames = max(1, requiredFrames)
        self.minSpeechRms = minSpeechRms
        self.echoMargin = echoMargin
        self.playbackFloor = playbackFloor
        self.playbackHold = playbackHold
        self.decayTau = decayTau
        self.micAllowed = micAllowed
        self.handsFree = handsFree
    }

    /// Feed playback energy (RMS 0...1) as the speaker emits it.
    public func recordPlayback(level: Double, at time: Double? = nil) {
        let now = time ?? clock()
        let l = min(1, max(0, level))
        if l == 0 {
            setPlaybackActive(false, at: now)
            return
        }
        lock.lock()
        let current = currentEnvelope(at: now)
        envelope = max(current, l)
        envelopeAt = now
        _lastPlaybackActiveAt = now
        playbackActive = true
        lock.unlock()
    }

    /// Mark playback active or inactive (e.g. system voice without per-chunk RMS).
    public func setPlaybackActive(_ active: Bool, level: Double? = nil, at time: Double? = nil) {
        let now = time ?? clock()
        lock.lock()
        if active {
            let current = currentEnvelope(at: now)
            envelope = max(current, level ?? playbackFloor)
            envelopeAt = now
            playbackActive = true
        } else {
            envelope = currentEnvelope(at: now)
            envelopeAt = now
            playbackActive = false
            consecutive = 0
            latched = false
        }
        _lastPlaybackActiveAt = now
        lock.unlock()
    }

    @discardableResult
    public func processMic(samples: [Int16], at time: Double? = nil) -> Bool {
        guard isListeningAllowed else { return false }
        return processLevel(AudioLevel.rms(samples), at: time)
    }

    @discardableResult
    public func processMic(pcm: Data, at time: Double? = nil) -> Bool {
        guard isListeningAllowed else { return false }
        return processLevel(AudioLevel.rms(pcm16: pcm), at: time)
    }

    @discardableResult
    public func processMicLevel(_ level: Double, at time: Double? = nil) -> Bool {
        guard isListeningAllowed else { return false }
        return processLevel(level, at: time)
    }

    public func reset() {
        lock.lock()
        envelope = 0
        envelopeAt = nil
        _lastPlaybackActiveAt = nil
        playbackActive = false
        consecutive = 0
        latched = false
        lock.unlock()
    }

    private func processLevel(_ level: Double, at time: Double?) -> Bool {
        let now = time ?? clock()
        let l = min(1, max(0, level))
        var fire = false
        lock.lock()
        let env = currentEnvelope(at: now)
        let threshold = max(minSpeechRms, env * echoMargin)
        if l > threshold {
            if !latched {
                consecutive += 1
                if consecutive >= requiredFrames {
                    latched = true
                    consecutive = 0
                    fire = true
                }
            }
        } else {
            consecutive = 0
            if l < minSpeechRms || l < env * echoMargin * 0.75 { latched = false }
        }
        lock.unlock()
        if fire { onBargeIn?() }
        return fire
    }

    private func currentEnvelope(at now: Double) -> Double {
        guard let t = envelopeAt else { return 0 }
        let dt = max(0, now - t)
        let decayFrom = max(0, dt - playbackHold)
        var v = envelope * exp(-decayFrom / max(0.0001, decayTau))
        if playbackActive {
            // While speech is actively playing (including SystemSpeech without
            // per-chunk levels), keep at least `playbackFloor` so long
            // utterances do not decay into self-barge-in.
            v = max(v, playbackFloor)
        }
        return v
    }
}

/// Request access without opening an audio stream.
@MainActor
public final class MicrophonePermission: ObservableObject {
    @Published public private(set) var status: AVAuthorizationStatus
    @Published public private(set) var requesting = false
    private let readStatus: () -> AVAuthorizationStatus
    private let request: () async -> Bool

    public convenience init() {
        self.init(readStatus: { MicStreamer.permission },
                  request: { await AVCaptureDevice.requestAccess(for: .audio) })
    }

    init(readStatus: @escaping () -> AVAuthorizationStatus, request: @escaping () async -> Bool) {
        self.readStatus = readStatus
        self.request = request
        status = readStatus()
    }

    public func refresh() {
        let current = readStatus()
        if current != status { status = current }
    }

    public func resolve(openSettings: () -> Void) async {
        guard !requesting else { return }
        refresh()
        guard status == .notDetermined else {
            openSettings()
            return
        }
        requesting = true
        defer { requesting = false }
        _ = await request()
        refresh()
    }
}

/// Microphone -> 24 kHz mono PCM16 chunks. Starting it opens the mic (and may
/// prompt for permission); nothing starts it until the user holds the talk key.
public final class MicStreamer {
    let engine = AVAudioEngine()
    var converter: PCMConverter?
    var chunker = PCMChunker()
    public var onChunk: ((Data) -> Void)?
    public var onLevel: ((Double) -> Void)?
    public private(set) var running = false
    /// Core Audio device to open; nil = the system default input.
    public var deviceID: UInt32?

    public init() {}

    public static var permission: AVAuthorizationStatus { AVCaptureDevice.authorizationStatus(for: .audio) }

    public func start() throws {
        guard !running else { return }
        let input = engine.inputNode
        if var id = deviceID, let unit = input.audioUnit {
            // A device that vanished since Settings listed it: keep the default.
            _ = AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0,
                                     &id, UInt32(MemoryLayout<UInt32>.size))
        }
        let fmt = input.outputFormat(forBus: 0)
        converter = PCMConverter(from: fmt)
        input.installTap(onBus: 0, bufferSize: 1024, format: fmt) { [weak self] buf, _ in self?.handle(buf) }
        do {
            try engine.start()
        } catch {
            // Left in place, this tap makes the next start install a second
            // one on bus 0, and AVAudioEngine raises an uncaught exception.
            input.removeTap(onBus: 0)
            throw error
        }
        running = true
    }

    public func stop() {
        guard running else { return }
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        running = false
        if let tail = chunker.flush() { onChunk?(tail) }
    }

    /// Public so tests can feed generated buffers without a microphone.
    public func handle(_ buf: AVAudioPCMBuffer) {
        if converter == nil { converter = PCMConverter(from: buf.format) }
        guard let samples = converter?.convert(buf), !samples.isEmpty else { return }
        onLevel?(AudioLevel.level(samples))
        for c in chunker.push(samples) { onChunk?(c) }
    }
}
