import Testing
@testable import FreefallClient

/// Generated luma samples and a fake encoder. No stream, display or clock.
struct FrameDeliveryTests {
    private let full = [0, 0, 1280, 800]
    private let cell = 10 * FrameGate.cols + 9

    private struct Stream {
        var gate = FrameDeliveryGate()
        var grid = [UInt8](repeating: 80, count: FrameGate.cols * FrameGate.rows)

        // nil means no attempt. An empty rectangle is an unchanged heartbeat.
        mutating func frame(sent: Bool = true, due: Bool = false) -> [Int]? {
            var attempted: [Int]?
            gate.complete(grid, width: 1280, height: 800, heartbeatDue: due) {
                attempted = $0
                return sent
            }
            return attempted
        }

        mutating func idle(sent: Bool = true) -> [Int]? {
            var attempted: [Int]?
            gate.idleHeartbeat(width: 1280, height: 800) {
                attempted = $0
                return sent
            }
            return attempted
        }
    }

    @Test func retryTheFirstFrameAndAnIdenticalSuccessorToAMissedChange() {
        var s = Stream()
        #expect(s.frame(sent: false) == full)
        #expect(s.frame() == full)
        #expect(s.frame() == nil)
        s.grid[cell] = 120
        #expect(s.frame(sent: false) == [45, 50, 5, 5])
        #expect(s.frame() == full)
        #expect(s.frame() == nil)
        #expect(s.frame(due: true) == [])
    }

    @Test func theNextFrameCoversBothTheMissedAndTheNewChange() {
        var s = Stream()
        _ = s.frame()
        s.grid[cell] = 120
        _ = s.frame(sent: false)
        s.grid[0] = 100
        #expect(s.frame() == full)
        s.grid[0] = 110
        #expect(s.frame() == [0, 0, 5, 5])
    }

    @Test func oneImmediateRetryPerChangeThenWaitForTheHeartbeat() {
        var s = Stream()
        _ = s.frame()
        s.grid[cell] = 120
        _ = s.frame(sent: false)
        #expect(s.frame(sent: false) == full)
        for _ in 0..<12 { #expect(s.frame() == nil) }
        #expect(s.frame(due: true) == full)
        #expect(s.frame() == nil)
    }

    @Test func anIdleHeartbeatCannotHideTheMissedChange() {
        var s = Stream()
        _ = s.frame()
        s.grid[cell] = 120
        _ = s.frame(sent: false)
        #expect(s.idle(sent: false) == full)
        #expect(s.idle() == full)
        #expect(s.idle() == [])
        #expect(s.frame() == full)
        #expect(s.frame() == nil)
    }

    @Test func anUnchangedHeartbeatFailureDoesNotResetAccumulatedDrift() {
        var s = Stream()
        _ = s.frame()
        s.grid[cell] = 84
        #expect(s.frame(sent: false, due: true) == [])
        #expect(s.frame() == nil)
        s.grid[cell] = 88
        #expect(s.frame() == [45, 50, 5, 5])
    }

    @Test func resettingTheCropStartsWithItsOwnDimensions() {
        var s = Stream()
        _ = s.frame(sent: false)
        s.gate.reset()
        #expect(s.idle() == [])
        var rect: [Int]?
        s.gate.complete(s.grid, width: 640, height: 400, heartbeatDue: false) {
            rect = $0
            return true
        }
        #expect(rect == [0, 0, 640, 400])
    }
}
