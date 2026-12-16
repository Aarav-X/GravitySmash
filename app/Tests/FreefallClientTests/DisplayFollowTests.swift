import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Private mode picked the display once, at the start. When the user moved
/// the shared window to another display, no more frames came and every task
/// failed with "waiting for a fresh frame". The capturer now notices and asks
/// for a new capture of the same process.
@Suite struct DisplayFollowTests {
    final class Box: @unchecked Sendable {
        var home: UInt32? = 1
        var moved: [ProcessIdentity] = []
    }

    /// A Private mode capturer on display 1, bound to this test process.
    func capturer(mode: CaptureMode = .app) throws -> (ScreenCapturer, Box, ProcessIdentity) {
        let box = Box()
        var o = CaptureOptions()
        o.mode = mode
        o.targetApp = "FixtureApp"
        let c = ScreenCapturer(options: o, clock: SessionClock()) { _ in }
        c.fullDisplay = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1920, heightPt: 1080, scale: 2)
        let me = try #require(ProcessIdentity.of(ProcessInfo.processInfo.processIdentifier))
        c.bound = me
        c.homeDisplay = { _ in box.home }
        c.onDisplayMoved = { box.moved.append($0) }
        return (c, box, me)
    }

    /// One check, as if the last was over a second ago.
    func check(_ c: ScreenCapturer) {
        c.lastDisplayCheck = c.clock.now() - 2
        c.followDisplayTick()
    }

    @Test func aWindowThatStaysOnAnotherDisplayMovesTheCapture() throws {
        let (c, box, me) = try capturer()
        check(c)
        #expect(box.moved.isEmpty && !c.stopped)
        box.home = 2
        check(c)
        #expect(box.moved.isEmpty && !c.stopped)  // maybe still being dragged
        check(c)
        #expect(box.moved == [me] && c.stopped)
        check(c)
        #expect(box.moved.count == 1)  // asked once
    }

    @Test func aWindowThatComesBackOrIsGoneKeepsTheCapture() throws {
        let (c, box, _) = try capturer()
        for home in [2, 1, 2, nil, 2, 3] as [UInt32?] {
            box.home = home
            check(c)
        }
        #expect(box.moved.isEmpty && !c.stopped)
    }

    @Test func checksAtMostOnceASecond() throws {
        let (c, box, _) = try capturer()
        box.home = 2
        check(c)
        c.followDisplayTick()
        #expect(box.moved.isEmpty && !c.stopped)
    }

    @Test func theWholeScreenModeNeverFollowsAnApp() throws {
        let (c, box, _) = try capturer(mode: .screen)
        box.home = 2
        check(c)
        check(c)
        #expect(box.moved.isEmpty && !c.stopped)
    }

    @Test func anotherProcessUnderTheSamePidIsNotFollowed() throws {
        let (c, box, me) = try capturer()
        c.bound = ProcessIdentity(pid: me.pid, startSec: me.startSec - 100, startUsec: 0)
        box.home = 2
        check(c)
        check(c)
        #expect(box.moved.isEmpty && c.stopped)
    }
}
