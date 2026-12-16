import Foundation
import FreefallClient
import FreefallCore
import Testing
@testable import FreefallApp

/// A default install makes no update request: the daily check is off until
/// turned on, and with it off the daily tick never starts a check.
@MainActor
@Test func dailyUpdateCheckIsOffByDefaultAndTickDoesNothing() {
    let suite = "ai.freefall.app.update-default-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    #expect(!state.updateDaily)
    let u = UpdateController(state: state, appURL: URL(fileURLWithPath: "/nonexistent/Freefall.app"), current: "0.2.0")
    u.dailyTick()
    #expect(u.phase == .idle)
    #expect(store.object(forKey: "updateLastCheck") == nil)  // nothing was asked

    state.updateDaily = true
    #expect(store.bool(forKey: "updateDailyCheck"))
    #expect(AppState(store: store).updateDaily)
    // Checked within the last day: the tick still waits.
    store.set(Date(), forKey: "updateLastCheck")
    u.dailyTick()
    #expect(u.phase == .idle)
}

@MainActor
@Test func updateMenuFollowsThePhase() {
    let suite = "ai.freefall.app.update-menu-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let u = UpdateController(state: AppState(store: store), appURL: URL(fileURLWithPath: "/nonexistent/Freefall.app"),
                             current: "0.2.0")
    #expect(u.menuTitle == "Check for Updates…" && u.menuEnabled)
}

@MainActor
@Test func installGateAllowsRestingAndPausedConnectedSessions() {
    let suite = "ai.freefall.app.update-gate-resting-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    let u = UpdateController(state: state, appURL: URL(fileURLWithPath: "/nonexistent/Freefall.app"), current: "0.2.0")

    state.status = .connected
    for resting in [BuddyState.idle, .listening, .paused, .done, .error] {
        state.label = resting
        #expect(!u.taskRunning)
        #expect(UpdateCheck.installGate(taskRunning: u.taskRunning) == .ready)
    }

    // Disconnected after a brain failure (e.g. rollback): a stale active label must not block.
    state.status = .unreachable("brain exited")
    state.label = .working
    #expect(!u.taskRunning)
    #expect(UpdateCheck.installGate(taskRunning: u.taskRunning) == .ready)
}

@MainActor
@Test func installGateWaitsForActiveTasksAndOpenMicrophone() {
    let suite = "ai.freefall.app.update-gate-active-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    let u = UpdateController(state: state, appURL: URL(fileURLWithPath: "/nonexistent/Freefall.app"), current: "0.2.0")

    state.status = .connected
    for busy in [BuddyState.thinking, .working, .waiting] {
        state.label = busy
        #expect(u.taskRunning)
        #expect(UpdateCheck.installGate(taskRunning: u.taskRunning) == .waitForTask(UpdateCheck.stopTaskFirst))
    }

    state.label = .listening
    state.listening = true
    #expect(u.taskRunning)
    state.listening = false

    state.live = true
    #expect(u.taskRunning)
    state.live = false

    state.tasks = [TaskRecord(id: "t1", title: "Open mail", state: "active", started: Date(), mode: "background")]
    #expect(u.taskRunning)
}

@MainActor
@Test func installGateWaitsWhilePendingRequestIsQueuedUntilStopped() {
    let suite = "ai.freefall.app.update-gate-pending-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    let u = UpdateController(state: state, appURL: URL(fileURLWithPath: "/nonexistent/Freefall.app"), current: "0.2.0")

    state.status = .connecting
    state.ask("Open Safari")
    #expect(!state.pendingText.isEmpty)
    #expect(u.taskRunning)
    #expect(UpdateCheck.installGate(taskRunning: u.taskRunning) == .waitForTask(UpdateCheck.stopTaskFirst))

    state.stop()
    #expect(state.pendingText.isEmpty)
    #expect(!u.taskRunning)
    #expect(UpdateCheck.installGate(taskRunning: u.taskRunning) == .ready)
}
