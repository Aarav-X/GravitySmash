import Foundation
import FreefallClient
import FreefallCore
import Testing
@testable import FreefallApp

/// #1297: a failed step keeps its refusal reason instead of showing only "Clicked".
@MainActor
@Test func failedCommandKeepsItsRefusalReasonInHistoryStep() {
    let suite = "ai.freefall.app.step-error-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    state.brainSession = "s_test"
    state.tasks = [TaskRecord(id: "t1", run: "s_test/1", title: "Open Wi-Fi", state: "active", started: Date(),
                              mode: "background")]
    let wire = WireCommand(cmdID: "c1", line: "click 102 390 left")
    state.commandDone(wire, ExecOutcome(ok: false, error: "off_target_window: blocked by another app's window", via: "none"))
    let step = state.tasks[0].steps.first
    #expect(step?.ok == false && step?.status == .failed)
    #expect(step?.error == "off_target_window: blocked by another app's window")
    #expect(step?.text == "Clicked")  // the error is kept alongside the plain words

    state.commandDone(WireCommand(cmdID: "c2", line: "click 10 20 left"),
                      ExecOutcome(ok: true, error: nil, via: "ax-select"))
    #expect(state.tasks[0].steps[1].error == nil)
}
