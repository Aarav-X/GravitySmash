import AudioToolbox
import AVFoundation
import Combine
import Foundation
import FreefallObjC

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
/// prompt for permission); nothing starts it until the user holds the talk key.
public final class MicStreamer {
    var engine = AVAudioEngine()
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
        var last: Error?
        for attempt in 0..<3 {
            let input = engine.inputNode
            if var id = deviceID, let unit = input.audioUnit {
                // A device that vanished since Settings listed it: keep the default.
                let status = AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0,
                                                  &id, UInt32(MemoryLayout<UInt32>.size))
                if status != noErr { deviceID = nil }
            }
            // The tap must use the input node's hardware format: its output
            // format can differ (another sample rate), and AVAudioEngine then
            // refuses the tap ("format.sampleRate == inputHWFormat.sampleRate").
            engine.prepare()
            let fmt = input.inputFormat(forBus: 0)
            guard fmt.channelCount > 0, fmt.sampleRate > 0 else {
                last = NSError(domain: "ai.freefall.mic", code: 1,
                               userInfo: [NSLocalizedDescriptionKey: "No microphone is available."])
                if attempt < 2 { Thread.sleep(forTimeInterval: 0.5) }
                continue
            }
            converter = PCMConverter(from: fmt)
            // A busy or half-connected device raises an Objective-C exception
            // here, which Swift cannot catch: guard it, and say so instead of
            // letting the app die. A Bluetooth device that is still waking up
            // often works on the next try.
            let failure = FreefallTryCatch {
                input.installTap(onBus: 0, bufferSize: 1024, format: fmt) { [weak self] buf, _ in self?.handle(buf) }
            }
            if let failure {
                last = NSError(domain: "ai.freefall.mic", code: 3,
                               userInfo: [NSLocalizedDescriptionKey: failure.reason ?? "The microphone could not be opened."])
                engine.stop()
                // A graph left half-configured keeps failing: start over.
                engine = AVAudioEngine()
                if attempt < 2 { Thread.sleep(forTimeInterval: 0.5) }
                continue
            }
            do {
                try engine.start()
                running = true
                return
            } catch {
                // Left in place, this tap makes the next start install a second
                // one on bus 0, and AVAudioEngine raises an uncaught exception.
                input.removeTap(onBus: 0)
                last = error
                engine.stop()
            }
            if attempt < 2 { Thread.sleep(forTimeInterval: 0.5) }
        }
        throw last ?? NSError(domain: "ai.freefall.mic", code: 2,
                             userInfo: [NSLocalizedDescriptionKey: "The microphone could not be started."])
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
        bufferCount += 1
        if converter == nil { converter = PCMConverter(from: buf.format) }
        guard let converted = converter?.convert(buf), !converted.isEmpty else { return }
        let samples = Self.boost(highPass.run(converted), gain: &gain)
        onLevel?(AudioLevel.level(samples))
        for c in chunker.push(samples) { onChunk?(c) }
    }

    /// Buffers the tap delivered (0 means the microphone delivered nothing).
    public private(set) var bufferCount = 0
    /// Running gain applied to the microphone signal.
    var gain: Float = 1
    /// Takes the hum and handling rumble out before the level is measured.
    var highPass = HighPass()

    /// Speech far from the microphone, or a quiet input device, arrives so low
    /// that the speech model reads noise instead of words. Bring it up towards
    /// `targetPeak` (never by more than `maxGain`), and leave silence alone so
    /// the noise floor is not amplified into words.
    public static let targetPeak: Float = 9_000
    public static let maxGain: Float = 10
    public static let noiseFloor: Int16 = 200

    public static func boost(_ samples: [Int16], gain: inout Float) -> [Int16] {
        var peak: Int16 = 0
        for s in samples where abs(s) > peak { peak = abs(s) }
        if peak > noiseFloor {
            let want = min(maxGain, targetPeak / Float(peak))
            gain = gain * 0.8 + want * 0.2
        } else {
            gain = max(1, gain * 0.9)
        }
        guard gain > 1.01 else { return samples }
        // A sudden loud buffer must not clip: drop the gain for it at once.
        if Float(peak) * gain > 24_000 { gain = max(1, 24_000 / Float(peak)) }
        return samples.map { s in
            let v = Float(s) * gain
            return Int16(max(-32767, min(32767, v)))
        }
    }
}

/// A 2nd-order high-pass (about 180 Hz at 24 kHz). A microphone hum or a desk
/// bump otherwise dominates the level, and the speech model reads that noise
/// as words.
public struct HighPass {
    var b0 = 1.0, b1 = 0.0, b2 = 0.0, a1 = 0.0, a2 = 0.0
    var x1 = 0.0, x2 = 0.0, y1 = 0.0, y2 = 0.0

    public init(cutoff: Double = 180, rate: Double = 24_000, q: Double = 0.707) {
        let w0 = 2 * Double.pi * cutoff / rate
        let c = cos(w0), s = sin(w0)
        let alpha = s / (2 * q)
        let a0 = 1 + alpha
        b0 = ((1 + c) / 2) / a0
        b1 = (-(1 + c)) / a0
        b2 = ((1 + c) / 2) / a0
        a1 = (-2 * c) / a0
        a2 = (1 - alpha) / a0
    }

    public mutating func run(_ samples: [Int16]) -> [Int16] {
        var out = [Int16](repeating: 0, count: samples.count)
        for i in 0..<samples.count {
            let x = Double(samples[i])
            let y = b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
            x2 = x1; x1 = x; y2 = y1; y1 = y
            out[i] = Int16(max(-32768, min(32767, y)))
        }
        return out
    }
}
