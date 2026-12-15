import AVFoundation
import Combine
import Foundation

/// Converts any PCM buffer to 24 kHz mono 16-bit little-endian samples.
public final class PCMConverter {
    public static let outputFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 24_000, channels: 1, interleaved: true)!
    let converter: AVAudioConverter

    public init?(from input: AVAudioFormat) {
        guard let c = AVAudioConverter(from: input, to: Self.outputFormat) else { return nil }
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

    public static func level(_ s: [Int16]) -> Double {
        let r = rms(s)
        guard r > 0 else { return 0 }
        let db = 20 * log10(r)
        return min(1, max(0, (db + 50) / 50))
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
/// prompt for permission); nothing starts it until the user holds the talk key
/// or turns Live on.
///
/// Live keeps the mic open while the agent speaks. `start(echoCancelling: true)`
/// uses Apple's voice processing, which removes the Mac's own output from the
/// mic signal, so the agent does not hear itself and stop mid-sentence. It can
/// only remove what the same engine plays, so the agent's voice goes to
/// `speaker` then (see `VoicePlayer.echoCancelled`).
public final class MicStreamer {
    /// Replaced on every start: voice processing must be chosen on a fresh engine.
    var engine = AVAudioEngine()
    /// Where the agent's voice must play while echo cancellation is on.
    public private(set) var speaker: AVAudioPlayerNode?
    var configObserver: NSObjectProtocol?
    var converter: PCMConverter?
    var chunker = PCMChunker()
    public var onChunk: ((Data) -> Void)?
    public var onLevel: ((Double) -> Void)?
    public private(set) var running = false

    public init() {}

    public static var permission: AVAuthorizationStatus { AVCaptureDevice.authorizationStatus(for: .audio) }

    /// Use one kind for the whole life of the app: after voice processing has
    /// run (or failed to start), a plain mic opened in the same process can
    /// deliver no audio at all. For the same reason a failure is an error here,
    /// not a silent switch to the plain mic.
    public func start(echoCancelling: Bool = false) throws {
        guard !running else { return }
        do { try open(voiceProcessing: echoCancelling) } catch {
            NSLog("Freefall: microphone did not start (%@)", error.localizedDescription)
            close()
            throw error
        }
        running = true
    }

    private func open(voiceProcessing: Bool) throws {
        engine = AVAudioEngine()
        let input = engine.inputNode
        if voiceProcessing {
            try input.setVoiceProcessingEnabled(true)
            // Keep other audio on the Mac as loud as macOS allows.
            input.voiceProcessingOtherAudioDuckingConfiguration = .init(enableAdvancedDucking: false, duckingLevel: .min)
            let node = AVAudioPlayerNode()
            engine.attach(node)
            // Input and output share one voice processing unit, so both sides
            // must run at the mic's rate. With the default connection the
            // engine fails to start (-10875).
            let rate = input.outputFormat(forBus: 0).sampleRate
            guard rate > 0, let out = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1) else { throw MicError.noInput }
            engine.connect(node, to: engine.mainMixerNode, format: VoicePlayer.format)
            engine.connect(engine.mainMixerNode, to: engine.outputNode, format: out)
            speaker = node
        }
        let fmt = input.outputFormat(forBus: 0)
        guard fmt.sampleRate > 0, fmt.channelCount > 0 else { throw MicError.noInput }
        converter = nil  // made from the first buffer's format
        input.installTap(onBus: 0, bufferSize: 1024, format: fmt) { [weak self] buf, _ in
            self?.handle(voiceProcessing ? MicStreamer.firstChannel(buf) : buf)
        }
        engine.prepare()
        try engine.start()
        speaker?.play()
        guard voiceProcessing else { return }
        // Plugging in headphones stops the engine: open it again on the new device.
        configObserver = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main) { [weak self] _ in
            self?.restartAfterDeviceChange()
        }
    }

    private func restartAfterDeviceChange() {
        guard running, !engine.isRunning else { return }
        close()
        running = false
        do { try start(echoCancelling: true) } catch {
            NSLog("Freefall: microphone lost after an audio device change (%@)", error.localizedDescription)
        }
    }

    private func close() {
        if let o = configObserver { NotificationCenter.default.removeObserver(o) }
        configObserver = nil
        speaker?.stop()
        speaker = nil
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        // Hand the devices back, or the next engine gets a dead input.
        if engine.inputNode.isVoiceProcessingEnabled { try? engine.inputNode.setVoiceProcessingEnabled(false) }
    }

    public func stop() {
        guard running else { return }
        close()
        running = false
        if let tail = chunker.flush() { onChunk?(tail) }
    }

    /// Voice processing delivers several channels on a Mac; the first one is
    /// the processed voice. Mixing them down would bring the echo back.
    static func firstChannel(_ buf: AVAudioPCMBuffer) -> AVAudioPCMBuffer {
        guard buf.format.channelCount > 1, !buf.format.isInterleaved, let src = buf.floatChannelData,
              let mono = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: buf.format.sampleRate, channels: 1, interleaved: false),
              let out = AVAudioPCMBuffer(pcmFormat: mono, frameCapacity: max(1, buf.frameLength)), let dst = out.floatChannelData
        else { return buf }
        out.frameLength = buf.frameLength
        dst[0].update(from: src[0], count: Int(buf.frameLength))
        return out
    }

    /// Public so tests can feed generated buffers without a microphone.
    public func handle(_ buf: AVAudioPCMBuffer) {
        if converter == nil { converter = PCMConverter(from: buf.format) }
        guard let samples = converter?.convert(buf), !samples.isEmpty else { return }
        onLevel?(AudioLevel.level(samples))
        for c in chunker.push(samples) { onChunk?(c) }
    }
}

enum MicError: LocalizedError {
    case noInput
    var errorDescription: String? { "no audio input device" }
}
