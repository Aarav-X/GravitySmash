import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// #1051: `open` says when the frame cannot show the app it opened, so the
/// brain can stop the planner from repeating open and the app's shortcuts.
@Suite struct OpenWindowPlacementTests {
    func executor(_ mode: InputMode, placement: WindowPlacement?) -> (Executor, () -> [pid_t]) {
        let ex = Executor(mode: mode, poster: RecordingPoster())
        ex.resolveOpen = { _ in .app(path: "/tmp/FixtureApp.app") }
        ex.performOpen = { _, _ in nil }
        ex.runningPID = { _ in 42 }
        var asked: [pid_t] = []
        ex.openedWindowPlacement = { pid in asked.append(pid); return placement }
        return (ex, { asked })
    }

    @Test func backgroundReportsACoveredOrFarAwayWindow() {
        for placement in [WindowPlacement.covered, .otherDisplay] {
            let (ex, asked) = executor(.background, placement: placement)
            let out = ex.open("FixtureApp")
            #expect(out.ok && out.observed["window"] == placement.rawValue)
            #expect(asked() == [42])  // the opened app's own windows
        }
    }

    /// Drive brings the app forward, so the window list may not show it in
    /// front yet: only another display is reported there.
    @Test func driveReportsOnlyAnotherDisplay() {
        #expect(executor(.drive, placement: .otherDisplay).0.open("FixtureApp").observed["window"] == "other_display")
        #expect(executor(.drive, placement: .covered).0.open("FixtureApp").observed["window"] == nil)
    }

    @Test func aShownWindowOrADryRunReportsNothing() {
        #expect(executor(.background, placement: nil).0.open("FixtureApp").observed["window"] == nil)
        let (dry, asked) = executor(.dryRun, placement: .otherDisplay)
        #expect(dry.open("FixtureApp").observed["window"] == nil && asked().isEmpty)
    }

    /// Without a captured display (Private mode follows the app's windows),
    /// the real lookup knows nothing and reports nothing.
    @Test func noCapturedDisplayIsUnknown() {
        let ex = Executor(mode: .background, poster: RecordingPoster())
        #expect(ex.capturedDisplayID == nil && ex.openedWindowPlacement(42) == nil)
    }
}
