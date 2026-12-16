import AppKit
import AVFoundation
import FreefallClient
import FreefallCore

/// `--talk-test <file> [--wav <24 kHz mono int16 wav>] [--text <task>] [--seconds N]`:
/// drives the app's real voice path without a key press and without touching
/// the user's setup: it connects to the brain the app would use, then either
/// records from the microphone (`startListening` / `stopListening`, exactly
/// what the talk shortcut calls) or feeds a WAV file into the session, and
/// collects what the brain answers. Always a dry run: nothing is clicked or
/// typed. History and memory go to a throwaway folder.
enum TalkTest {
    static func run(outFile: String, argv: [String]) {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        var lines: [String] = []
        func p(_ s: String) { lines.append(s) }
        func arg(_ name: String) -> String? {
            argv.firstIndex(of: name).flatMap { $0 + 1 < argv.count ? argv[$0 + 1] : nil }
        }
        func pump(_ seconds: Double) {
            let end = Date().addingTimeInterval(seconds)
            while Date() < end { RunLoop.current.run(until: Date().addingTimeInterval(0.05)) }
        }

        p("== Freefall talk test \(ISO8601DateFormatter().string(from: Date())) ==")
        let tmp = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("freefall-talktest-\(ProcessInfo.processInfo.processIdentifier)")
        try? FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        AppState.memoryDirectory = tmp
        HistoryStore.enabled = false
        let state = AppState.shared
        state.forcedMode = .dryRun  // never click or type
        state.consent = Disclosure.Consent(accepted: Set(state.recipients(includeLive: false)))
        state.showDisclosure = { p("disclosure was requested (not accepted in this test)") }
        p("provider=\(state.provider) model=\(state.model) spec=\(state.providerSpec)")
        p("brainURL=\(state.brainURL) speechModel=\(state.speechModel) voiceLanguage=\(state.voiceLanguage) voiceLocal=\(state.voiceLocal)")
        p("mode=\(state.effectiveMode.rawValue) (forced dry run)")

        var errors: [String] = [], says: [String] = [], labels: [String] = [], tasks: [String] = []
        var finished = false
        state.connect()
        var deadline = Date().addingTimeInterval(30)
        while Date() < deadline, state.status != .connected {
            pump(0.2)
            if let s = state.session, s.events.error == nil {}  // session replaced below
        }
        p("status after connect: \(state.status)")
        if let s = state.session {
            s.events.error = { e in errors.append("\(e.code): \(e.message)"); finished = true }
            s.events.say = { says.append($0) }
            s.events.label = { l in labels.append(l.label + (l.detail.map { " (\($0))" } ?? "")) }
            s.events.task = { t in
                tasks.append("\(t.state): \(t.title)")
                if ["done", "failed", "stopped"].contains(t.state) { finished = true }
            }
        } else {
            p("no session: the app could not open one")
        }

        if let wav = arg("--wav") {
            let url = URL(fileURLWithPath: wav)
            guard let (pcm, rate, channels) = pcm16(of: url) else {
                p("cannot read \(wav) as a 16-bit PCM WAV")
                try? lines.joined(separator: "\n").write(toFile: outFile, atomically: true, encoding: .utf8)
                exit(3)
            }
            p("wav: \(rate) Hz, \(channels) ch, \(pcm.count / 2) frames")
            guard rate == 24_000, channels == 1 else {
                p("the session takes 24 kHz mono; convert the file first")
                try? lines.joined(separator: "\n").write(toFile: outFile, atomically: true, encoding: .utf8)
                exit(3)
            }
            state.session?.resumeInput()
            var seq: UInt32 = 0, off = 0
            while off < pcm.count {
                let end = min(off + 1920, pcm.count)  // 40 ms at 24 kHz mono int16
                seq += 1
                state.session?.sendAudio(pcm.subdata(in: off..<end), seq: seq)
                off = end
                pump(0.04)
            }
            state.session?.endAudio()
            p("sent \(seq) chunks, ended the utterance")
        } else if arg("--text") == nil {
            let seconds = Double(arg("--seconds") ?? "2.5") ?? 2.5
            state.startListening()
            p("startListening -> listening=\(state.listening)")
            // Keep a copy of exactly what the app sends to the brain.
            var recorded = Data()
            let original = state.mic.onChunk
            state.mic.onChunk = { c in original?(c); recorded.append(c) }
            pump(seconds)
            state.stopListening()
            p("stopListening -> listening=\(state.listening)")
            let bytes = [UInt8](recorded)
            var peak = 0
            var sum = 0.0
            for i in stride(from: 0, to: max(bytes.count - 1, 0), by: 2) {
                let v = Int(Int16(bitPattern: UInt16(bytes[i]) | (UInt16(bytes[i + 1]) << 8)))
                let a = abs(v)
                if a > peak { peak = a }
                sum += Double(a) * Double(a)
            }
            let frames = bytes.count / 2
            p("tap buffers: \(state.mic.bufferCount)")
            p("recorded \(bytes.count) bytes (\(String(format: "%.2f", Double(frames) / 24_000)) s), peak=\(peak), rms=\(Int(frames > 0 ? (sum / Double(frames)).squareRoot() : 0))")
            if let path = arg("--record") {
                try? wav(recorded).write(to: URL(fileURLWithPath: path))
                p("saved \(path)")
            }
        }

        if let text = arg("--text") {
            finished = false
            p("ask: \(text)")
            state.ask(text)
        }

        deadline = Date().addingTimeInterval(75)
        while Date() < deadline, !finished { pump(0.25) }
        pump(1)
        p("labels: \(labels.joined(separator: " | "))")
        p("tasks: \(tasks.joined(separator: " | "))")
        p("says: \(says.joined(separator: " | "))")
        p("errors: \(errors.joined(separator: " | "))")
        p("finished=\(finished)")
        try? lines.joined(separator: "\n").appending("\n").write(toFile: outFile, atomically: true, encoding: .utf8)
        exit(0)
    }
    /// Raw 16-bit PCM and (sample rate, channels) from a WAV file's data chunk.
    static func pcm16(of url: URL) -> (Data, Int, Int)? {
        guard let d = try? Data(contentsOf: url), d.count > 44 else { return nil }
        var i = 12
        var rate = 0, channels = 0
        func u32(_ at: Int) -> Int { Int(d[at]) | Int(d[at + 1]) << 8 | Int(d[at + 2]) << 16 | Int(d[at + 3]) << 24 }
        func u16(_ at: Int) -> Int { Int(d[at]) | Int(d[at + 1]) << 8 }
        while i + 8 <= d.count {
            let id = String(bytes: d[i..<(i + 4)], encoding: .ascii) ?? ""
            let size = u32(i + 4)
            let start = i + 8
            if id == "fmt " {
                channels = u16(start + 2)
                rate = u32(start + 4)
            } else if id == "data" {
                return (d.subdata(in: start..<min(start + size, d.count)), rate, channels)
            }
            i = start + size + (size % 2)
        }
        return nil
    }
    /// 24 kHz mono 16-bit WAV around raw PCM.
    static func wav(_ pcm: Data, rate: Int = 24_000, channels: Int = 1) -> Data {
        var d = Data()
        func u32(_ v: Int) { var x = UInt32(v).littleEndian; withUnsafeBytes(of: &x) { d.append(contentsOf: $0) } }
        func u16(_ v: Int) { var x = UInt16(v).littleEndian; withUnsafeBytes(of: &x) { d.append(contentsOf: $0) } }
        d.append("RIFF".data(using: .ascii)!); u32(36 + pcm.count); d.append("WAVEfmt ".data(using: .ascii)!)
        u32(16); u16(1); u16(channels); u32(rate); u32(rate * channels * 2); u16(channels * 2); u16(16)
        d.append("data".data(using: .ascii)!); u32(pcm.count); d.append(pcm)
        return d
    }
}
