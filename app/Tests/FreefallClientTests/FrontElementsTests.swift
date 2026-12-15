import AppKit
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Element tables on the whole screen, where no target app is named.
@Suite struct FrontElementsTests {
    @Test func listsElementsOnTheWholeScreenButNotInPrivateModeWithoutAnApp() {
        #expect(ClientSession.listsElements(capture: .screen, targetApp: nil))
        #expect(ClientSession.listsElements(capture: .app, targetApp: "FixtureApp"))
        #expect(!ClientSession.listsElements(capture: .app, targetApp: nil))
    }

    @Test func coveredPointsDoNotShowTheTarget() {
        let stack = [StackedWindow(x: 0, y: 0, w: 50, h: 50, isTarget: false, owner: "Mail"),
                     StackedWindow(x: 0, y: 0, w: 200, h: 200, isTarget: true)]
        #expect(!CaptureSource.showsTarget(10, 10, stack: stack))  // Mail is on top
        #expect(CaptureSource.showsTarget(100, 100, stack: stack))
        #expect(!CaptureSource.showsTarget(300, 300, stack: stack))  // no window
    }

    @Test func readsRestOnlyWhileIdleInTheSameApp() {
        let now = Date()
        let last: (pid: pid_t?, next: Date) = (7, now.addingTimeInterval(1))
        #expect(abs(ClientSession.frontReadDelay(pid: 7, last: last, working: false, now: now) - 1) < 0.001)
        #expect(ClientSession.frontReadDelay(pid: 7, last: last, working: true, now: now) == 0)
        #expect(ClientSession.frontReadDelay(pid: 8, last: last, working: false, now: now) == 0)
        #expect(ClientSession.frontReadDelay(pid: 7, last: last, working: false, now: now.addingTimeInterval(2)) == 0)
    }

    @Test func elementsOfAnEarlierAppAreStaleInDrive() {
        let e = Executor(mode: .drive, poster: RecordingPoster())
        e.frontmostPID = { 42 }
        #expect(e.elementPID(listed: 42).pid == 42)
        #expect(e.elementPID(listed: 43).error == "stale_target")
        #expect(e.elementPID(listed: ProcessInfo.processInfo.processIdentifier).error == "off_target_element")
        // Background acts in the listed app even when the user moved on.
        let b = Executor(mode: .background, poster: RecordingPoster())
        b.frontmostPID = { 42 }
        #expect(b.elementPID(listed: 43).pid == 43)
        // A target app still wins over whatever is in front.
        let t = Executor(mode: .drive, targetApp: "No such app", poster: RecordingPoster())
        #expect(t.elementPID(listed: 42).error == "no_target_app")
    }
}
