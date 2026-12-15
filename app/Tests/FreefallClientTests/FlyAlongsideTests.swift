import CoreGraphics
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// With the overlay on, an approved action runs as soon as it is ready; the
/// companion flies to it alongside and ripples when the executor reports it.
/// The overlay is never shown and nothing advances its frames, so a command
/// that waited for the landing would never finish here.
@Suite struct FlyAlongsideTests {
    let m = Mapping(shotW: 1000, shotH: 500, display: DisplayGeometry(id: 1, x: 100, y: 50, widthPt: 500, heightPt: 250, scale: 2))

    @MainActor func session() -> (ClientSession, OverlayController) {
        let overlay = OverlayController()
        let s = ClientSession(config: SessionConfig(), overlay: overlay)  // dry-run: nothing is posted
        s.latest = m
        return (s, overlay)
    }

    func waitUntil(_ cond: () -> Bool, timeout: Double = 2) async {
        let end = Date().addingTimeInterval(timeout)
        while !cond() && Date() < end { try? await Task.sleep(nanoseconds: 5_000_000) }
    }

    @MainActor @Test func coordinateClickRunsDuringTheFlightAndRipplesAtTheTarget() async {
        let (s, overlay) = session()
        var done: [(String, ExecOutcome)] = []
        s.events.commandDone = { c, out in done.append((c.cmd_id, out)) }
        overlay.model.advance(pointer: .zero)  // the companion rests by the pointer, far from the target
        let ready = BuddyModel.now
        s.queue = [WireCommand(cmdID: "c1", line: "click 500 250", mode: "dry-run")]
        s.pump()
        let flight = overlay.model.flight
        await waitUntil { !done.isEmpty }

        #expect(done.count == 1 && done[0].0 == "c1" && done[0].1.ok, "\(done.map(\.0))")
        #expect(done.first?.1.planned.filter { $0.kind == .mouseDown }.count == 1)  // one click, not two
        let posted = BuddyModel.now
        if let f = flight {  // no flight under Reduce Motion
            let landed = f.startTime + f.duration
            #expect(posted < landed, "ready \(ready), done \(posted), landing \(landed)")
            #expect(overlay.model.flight != nil)  // still in the air
            print("fly alongside: ready→done \(Int((posted - ready) * 1000)) ms, flight \(Int(f.duration * 1000)) ms")
        }
        let target = CGPoint(x: 350, y: 175)  // 500,250 of a 2x 1000x500 shot at (100,50)
        let ripple = try? #require(overlay.model.ripple)
        #expect(ripple.map { abs($0.point.x - target.x) < 0.5 && abs($0.point.y - target.y) < 0.5 } == true)
        // Landing later does not run the command again.
        let landing = flight.map { $0.startTime + $0.duration } ?? BuddyModel.now
        overlay.model.advance(pointer: .zero, now: landing + 0.02)
        try? await Task.sleep(nanoseconds: 50_000_000)
        #expect(done.count == 1 && overlay.model.flight == nil)
        #expect(recorded(s).filter { $0.kind == .mouseDown }.count == 1)
    }

    /// Events the dry-run executor recorded, i.e. what a real run would have posted.
    func recorded(_ s: ClientSession) -> [OSEvent] {
        (s.simulation.poster as? RecordingPoster)?.log.map(\.0) ?? []
    }

    /// The action's ripple is the click: the flight it rides along with does not add a second one.
    @MainActor @Test func flightWithoutRippleLandsQuietly() {
        let b = BuddyModel()
        b.advance(pointer: .zero)
        b.fly(to: CGPoint(x: 600, y: 400), ripple: false)
        let landing = b.flight.map { $0.startTime + $0.duration } ?? BuddyModel.now
        b.advance(pointer: .zero, now: landing + 0.01)
        #expect(b.flight == nil && b.ripple == nil)
    }

    @MainActor @Test func elementActionRunsDuringTheFlightAndAFailureDoesNotRipple() async {
        let (s, overlay) = session()
        var done: [ExecOutcome] = []
        s.events.commandDone = { _, out in done.append(out) }
        overlay.model.advance(pointer: .zero)
        let info = AXElementInfo(role: "AXButton", title: "Search", x: 400, y: 200, w: 100, h: 40, n: 1)
        let snap = ElementSnapshot(role: "AXButton", name: "Search", frame: [300, 150, 50, 20], enabled: true, pid: 1)
        let table = s.tables.add([ElementEntry(info: info, actionable: true, snapshot: snap, ref: AXNode.systemWide)])
        s.queue = [WireCommand(cmdID: "c1", line: "press #1", mode: "dry-run", element: .init(table: table, n: 1))]
        s.pump()
        let flight = overlay.model.flight
        await waitUntil { !done.isEmpty }

        #expect(done.count == 1 && !done[0].ok)  // no target app: refused by the executor
        if let f = flight {
            #expect(BuddyModel.now < f.startTime + f.duration)
            #expect(abs(f.end.x - 325) < 0.5 && abs(f.end.y - 160) < 0.5)  // the element's centre
        }
        #expect(overlay.model.ripple == nil)
    }

    @MainActor @Test func stopBeforeTheExecutorRunsPostsNothing() async {
        let (s, _) = session()
        var done: [String] = []
        s.events.commandDone = { c, _ in done.append(c.cmd_id) }
        s.queue = [WireCommand(cmdID: "c1", line: "click 500 250", mode: "dry-run")]
        // Hold the executor queue so the stop lands before the command runs.
        let gate = DispatchSemaphore(value: 0)
        s.work.async { gate.wait() }
        s.pump()
        DispatchQueue.global().asyncAfter(deadline: .now() + .milliseconds(50)) { gate.signal() }
        s.halt(nack: nil)  // waits on the executor queue: the command runs after the stop
        try? await Task.sleep(nanoseconds: 50_000_000)
        #expect(done.isEmpty && s.inFlight == nil)
        #expect(recorded(s).isEmpty)  // the click itself never ran, not just its result
    }

    /// Esc in the same main-queue turn as the dispatch: the action may already be
    /// running on the executor queue (that is the point of not waiting for the
    /// flight), but it must not report, stay in flight, or run again on landing.
    /// The test above covers a stop that reaches the queue first.
    @MainActor @Test func userStopRightAfterDispatchCancelsTheAction() async {
        let (s, overlay) = session()
        var done = 0
        s.events.commandDone = { _, _ in done += 1 }
        overlay.model.advance(pointer: .zero)
        s.queue = [WireCommand(cmdID: "c1", line: "click 500 250", mode: "dry-run")]
        s.pump()
        s.userStop()
        overlay.model.advance(pointer: .zero, now: BuddyModel.now + 2)  // the flight lands
        try? await Task.sleep(nanoseconds: 100_000_000)
        #expect(done == 0 && s.inFlight == nil && s.queue.isEmpty)
        #expect(recorded(s).filter { $0.kind == .mouseDown }.count <= 1)
    }
}
