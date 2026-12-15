import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Frame sequence numbers must stay strictly increasing across capture restarts
/// within a session (for example when Private mode restarts ScreenCapturer
/// after the target app relaunches or switches Spaces). Otherwise the brain
/// rejects frames <= its last seq with `bad_event`, `ClientSession.frames`
/// evicts the brand-new low-seq mapping, and `FrameHistory.isStale` compares
/// against pre-restart frames.
@Suite struct CaptureSeqTests {
    private func openOfflineSession() -> ClientSession {
        var cfg = SessionConfig()
        cfg.captureEnabled = false
        cfg.captureMode = .app
        cfg.targetApp = "FixtureApp"
        let s = ClientSession(config: cfg)
        let dummy = URLSession(configuration: .ephemeral)
            .webSocketTask(with: URL(string: "ws://127.0.0.1:1/v1/session")!)
        s.connection.urlSession(URLSession.shared, webSocketTask: dummy, didOpenWithProtocol: nil)
        return s
    }

    private func makeFrame(seq: UInt32, ts: Double, originX: Double = 0, originY: Double = 0) -> CapturedFrame {
        let display = DisplayGeometry(id: 1, x: originX, y: originY, widthPt: 640, heightPt: 400, scale: 2)
        return CapturedFrame(
            jpeg: Data([0xFF, 0xD8, 0xFF, 0xD9]),
            seq: seq,
            ts: ts,
            width: 1280,
            height: 800,
            display: display,
            changedRect: [0, 0, 1280, 800],
            cropped: true,
            windows: 1
        )
    }

    @MainActor @Test func restartedCaptureKeepsFrameSeqIncreasingAndPreservesMapping() {
        let s = openOfflineSession()
        var emittedSeqs: [UInt32] = []
        var emittedMetaSeqs: [UInt32] = []
        s.events.frame = { f in
            emittedSeqs.append(f.seq)
            emittedMetaSeqs.append(f.meta.seq)
        }

        // First capturer sends 65 frames (fills the 64-entry mapping cache: 2...65).
        for i: UInt32 in 1...65 {
            s.sendFrame(makeFrame(seq: i, ts: Double(i), originX: 0, originY: 0))
        }
        #expect(s.frames.count == 64)
        #expect(s.frames[1] == nil && s.frames[2] != nil && s.frames[65] != nil)

        // Target app relaunches at a new window position; new capturer restarts at seq 1.
        let relaunched = makeFrame(seq: 1, ts: 70, originX: 300, originY: 200)
        s.sendFrame(relaunched)

        #expect(emittedSeqs.last == 66)
        #expect(emittedMetaSeqs.last == 66)
        #expect(s.frames.count == 64)
        #expect(s.frames[66] == relaunched.mapping)
        #expect(s.frames[2] == nil)  // oldest frame evicted, not the new one
        #expect(s.history.latest?.seq == 66)
        #expect(!s.history.isStale(seq: emittedSeqs.last, now: 75, point: (100, 100)))
    }

    @MainActor @Test func twoCapturersDeliverStrictlyIncreasingSequenceNumbers() {
        let s = openOfflineSession()
        var emitted: [UInt32] = []
        s.events.frame = { emitted.append($0.seq) }
        let area = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 640, heightPt: 400, scale: 2)
        let jpeg = Data([0xFF, 0xD8, 0xFF, 0xD9])

        let c1 = ScreenCapturer(options: CaptureOptions(), clock: s.clock) { f in s.sendFrame(f) }
        for _ in 0..<3 {
            c1.send(jpeg, width: 1280, height: 800, changed: [0, 0, 1280, 800], area: area, windows: 1)
        }
        c1.stop()

        let c2 = ScreenCapturer(options: CaptureOptions(), clock: s.clock) { f in s.sendFrame(f) }
        for _ in 0..<2 {
            c2.send(jpeg, width: 1280, height: 800, changed: [0, 0, 1280, 800], area: area, windows: 1)
        }
        c2.stop()

        #expect(emitted == [1, 2, 3, 4, 5])
    }
}
