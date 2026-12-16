import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// #1297: a Background left-click on a non-pressable row/cell selects it via
/// Accessibility before falling back to pid events.
@Suite struct BackgroundSidebarClickTests {
    func executor() -> (Executor, RecordingPoster) {
        let poster = RecordingPoster()
        let e = Executor(mode: .background, poster: poster)
        e.resolveOpen = { _ in .app(path: "/tmp/FixtureApp.app") }
        e.performOpen = { _, _ in nil }
        e.runningPID = { _ in 42 }
        _ = e.execute(.open(target: "FixtureApp"), mapping: nil)  // route to stub pid 42
        return (e, poster)
    }

    @Test func backgroundClickSelectsARowByAXBeforePostingEvents() {
        let (e, poster) = executor()
        let node = AXNode.application(pid: 42)
        var hitPoint: CGPoint?
        e.backgroundHit = { _, p in hitPoint = p; return node }
        e.axSelect = { n in CFEqual(n.element, node.element) }
        let out = e.background(.click(x: 10, y: 20, button: .left, count: 1), planned: [],
                               planHeld: HeldState(), cursor: CGPoint(x: 10, y: 20), selection: nil)
        #expect(out.ok && out.via == "ax-select")
        #expect(hitPoint == CGPoint(x: 10, y: 20))
        #expect(poster.log.isEmpty && e.postedCount == 0)
    }

    @Test func refusedAXSelectionFallsBackToPidEvents() {
        let (e, poster) = executor()
        e.backgroundHit = { _, _ in AXNode.application(pid: 42) }
        e.axSelect = { _ in false }
        let out = e.background(.click(x: 10, y: 20, button: .left, count: 1), planned: [],
                               planHeld: HeldState(), cursor: CGPoint(x: 10, y: 20), selection: nil)
        #expect(out.via != "ax-select")
        #expect(poster.log.isEmpty)  // planned was empty: no event posted either
    }

    @Test func axSelectionIsTriedOnlyAfterTextAndPressPaths() {
        // The synthetic hit is an application element, so neither the text nor
        // the press path matches and selection is consulted once.
        let (e, _) = executor()
        var asked = 0
        e.backgroundHit = { _, _ in AXNode.application(pid: 42) }
        e.axSelect = { _ in asked += 1; return false }
        let out = e.background(.click(x: 10, y: 20, button: .left, count: 1), planned: [],
                               planHeld: HeldState(), cursor: CGPoint(x: 10, y: 20), selection: nil)
        #expect(!out.ok || out.via != "ax-select")
        #expect(asked == 1)
    }

    @Test func onlyRowAndCellRolesAreSelectable() {
        #expect(AXNode.selectRoles.contains("AXRow") && AXNode.selectRoles.contains("AXCell"))
        #expect(!AXNode.selectRoles.contains("AXButton") && !AXNode.selectRoles.contains("AXApplication"))
    }
}
