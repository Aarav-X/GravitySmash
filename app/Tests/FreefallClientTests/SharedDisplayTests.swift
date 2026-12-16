import Foundation
import Testing
@testable import FreefallClient
import FreefallCore

/// Synthetic Quartz bounds. No real display, process, input or permission needed.
@Suite struct SharedDisplayTests {
    let main = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1440, heightPt: 900, scale: 2)
    let left = DisplayGeometry(id: 2, x: -1920, y: -80, widthPt: 1920, heightPt: 1080, scale: 1)
    let right = DisplayGeometry(id: 3, x: 1440, y: 0, widthPt: 1024, heightPt: 768, scale: 1)
    let process = ProcessIdentity(pid: 27, startSec: 100, startUsec: 0)
    typealias Window = (x: Double, y: Double, w: Double, h: Double)

    @Test func onlyMovesWhenTheWholeAppHasOneDestination() {
        let a: Window = (120, 100, 420, 368)
        let b: Window = (-900, 200, 420, 368)
        func moved(_ windows: [Window]) -> UInt32? {
            ScreenCapturer.movedDisplay(from: main.id, displays: [main, left, right], windows: windows)
        }
        #expect(moved([b]) == left.id)
        #expect(moved([b, (-660, 80, 140, 50)]) == left.id)
        #expect(moved([(1440, 0, 420, 368)]) == right.id)
        #expect(moved([a]) == nil)
        #expect(moved([]) == nil)
        #expect(moved([(-500, 0, 1, 1)]) == nil)
        #expect(moved([(-40, 100, 420, 368)]) == nil)
        #expect(moved([a, b]) == nil)
        #expect(moved([b, (1500, 10, 420, 368)]) == nil)
        #expect(moved([(4000, 0, 420, 368)]) == nil)
    }

    @MainActor @Test func ignoresOldCallbacksAndRetiresOnlyTheOriginalView() {
        var config = SessionConfig()
        config.captureMode = .app
        config.targetApp = "SharedFixture"
        let session = ClientSession(config: config)
        let source = ScreenCapturer(options: config.capture, clock: session.clock) { _ in }
        source.bound = process
        let map = Mapping(shotW: 872, shotH: 768, display: main)
        session.capturer = source
        session.history.record(seq: 17, ts: 1, changedRect: nil)
        session.latest = map
        session.frames[17] = map
        session.pendingElements = (17, map)
        let table = session.tables.add([])
        var stops: [Int] = []
        session.events.willMoveCapture = { [weak session] in
            stops.append(Int(session?.connection.sentEvents ?? -1))
        }
        let reused = ProcessIdentity(pid: process.pid, startSec: 101, startUsec: 0)
        #expect(!session.retireDisplay(source, target: process, seq: 17, current: reused))
        #expect(!session.retireDisplay(source, target: process, seq: 17, current: nil))
        #expect(!session.retireDisplay(source, target: process, seq: 16, current: process))
        #expect(!session.stopped && !source.stopped && session.tables.latest == table)
        #expect(session.retireDisplay(source, target: process, seq: 17, current: process))
        #expect(session.connection.sentEvents == 1)
        #expect(session.stopped && source.stopped)
        #expect(session.frames.isEmpty && session.latest == nil)
        #expect(session.pendingElements == nil && session.tables.latest == nil)
        #expect(session.history.latest?.seq == 17)
        #expect(!session.retireDisplay(source, target: process, seq: 17, current: process))
        #expect(stops == [0])  // once, and before the stop goes over the wire
        let moved = session.makeCapturer(moving: process)
        #expect(moved.bound == process && moved.options.mode == .app)
        #expect(moved.options.targetApp == String(process.pid))
        #expect(moved.seq == 17)
        #expect(session.makeCapturer().seq == 17)  // retry if that move failed
        session.close()
    }

    @MainActor @Test func firstRequestAfterAMoveRefreshesTheControls() {
        var config = SessionConfig()
        config.captureMode = .app
        config.targetApp = "SharedFixture"
        let session = ClientSession(config: config)
        session.userStop()
        session.capturer = session.makeCapturer(moving: process)
        let map = Mapping(shotW: 436, shotH: 384, display: left)
        session.history.record(seq: 18, ts: 2, changedRect: nil)
        session.latest = map
        session.readingElements = true  // an outstanding read makes this one queue, without real AX
        session.refreshElements(seq: 18, mapping: map)
        #expect(session.pendingElements == nil && session.stopped)
        session.sendText("Where is Search?")
        #expect(!session.stopped && session.pendingElements?.seq == 18)
        #expect(session.pendingElements?.mapping == map)
        session.pendingElements = nil
        session.userStop()
        session.startLive()
        #expect(session.pendingElements?.seq == 18)
        session.close()
    }
}
