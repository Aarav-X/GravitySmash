import Foundation
import FreefallClient
import FreefallCore
import Testing
@testable import FreefallApp
@testable import FreefallClient

@MainActor
@Test func shortcutAskDefaultsToDryRunAndReturnsTheFinalAnswer() async throws {
    let state = onboardingState()
    state.autoStartBrain = false
    state.brainURL = "ws://127.0.0.1:39999/v1/session"
    // A stand-in connected session already in Dry-run: no socket is opened.
    var cfg = SessionConfig()
    cfg.mode = .dryRun
    cfg.captureEnabled = false
    cfg.inputTap = false
    let session = ClientSession(config: cfg)
    var sent: [Envelope] = []
    session.connection.sentTap = { sent.append($0) }
    state.session = session
    state.status = .connected
    state.forcedMode = nil

    let task = Task { @MainActor in
        await state.shortcutAsk("summarize unread emails", mode: ShortcutMode.dryRun.inputMode, timeout: 2)
    }
    // The request is sent, the task is marked as coming from a Shortcut, and the answer is visible.
    try await Task.sleep(nanoseconds: 100_000_000)
    #expect(sent.map(\.type) == [EventType.inputTextAppend])
    #expect(state.shortcutBusy && state.forcedMode == .dryRun)
    state.taskUpdated(TaskUpdated(taskID: "7", state: "active", title: "summarize unread emails", origin: "user"))
    #expect(state.tasks.first?.source == "Shortcut")
    state.say("3 unread emails: one from Sam.")
    state.taskUpdated(TaskUpdated(taskID: "7", state: "done", title: "summarize unread emails", notes: ["done"]))
    let answer = await task.value
    #expect(answer == "3 unread emails: one from Sam.")
    #expect(state.answer == "3 unread emails: one from Sam.")
    #expect(!state.shortcutBusy && state.forcedMode == nil && state.session === session)
    // The connected session in the requested mode was reused, not replaced: only the
    // request and the memory update went out, with no reconnect.
    #expect(sent.map(\.type) == [EventType.inputTextAppend, EventType.memorySet])
    // Shortcut-started tasks are user tasks and stay in memory.
    #expect(state.rememberedTaskIDs.contains("7"))
}

@MainActor
@Test func shortcutAskFallsBackToTheDoneSummaryAndRefusesUnsafeOrBusyCalls() async {
    let state = onboardingState()
    #expect(await state.shortcutAsk("  ", mode: .dryRun) == "Ask Freefall needs a request.")

    state.consent = Disclosure.Consent()  // first-run disclosure not accepted yet
    #expect(await state.shortcutAsk("open Mail", mode: .dryRun).contains("accept the first-run disclosure"))

    state.consent = Disclosure.Consent(accepted: Set(state.recipients(includeLive: false)))
    // A different mode reconnects through the app's brain seam; a failed start returns the reason.
    state.autoStartBrain = true
    state.brainURL = "ws://127.0.0.1:39999/v1/session"
    state.ensureBrain = { _, done in done(.failed("The brain could not start.")) }
    let failed = await state.shortcutAsk("open Mail", mode: .background, timeout: 1)
    #expect(failed == "The brain could not start.")
    #expect(!state.shortcutBusy && state.forcedMode == nil && state.session == nil)

    // Done summary is returned when there was no say text.
    var cfg = SessionConfig()
    cfg.mode = .dryRun
    cfg.captureEnabled = false
    cfg.inputTap = false
    state.session = ClientSession(config: cfg)
    state.status = .connected
    let task = Task { @MainActor in
        await state.shortcutAsk("count drafts", mode: .dryRun, timeout: 2)
    }
    try? await Task.sleep(nanoseconds: 100_000_000)
    state.taskUpdated(TaskUpdated(taskID: "1", state: "active", title: "count drafts"))
    state.taskUpdated(TaskUpdated(taskID: "1", state: "done", title: "count drafts", notes: ["2 drafts"]))
    #expect(await task.value == "2 drafts")
}

@MainActor
@Test func shortcutStopDropsPendingTextAndStopsTheSession() async {
    let state = onboardingState()
    var cfg = SessionConfig()
    cfg.captureEnabled = false
    cfg.inputTap = false
    let session = ClientSession(config: cfg)
    state.session = session
    state.pendingText = ["still waiting for the brain"]
    state.shortcutStop()
    #expect(state.pendingText.isEmpty)
    #expect(session.stopped)
}

@Test func shortcutModesMapToInputModesWithDryRunAsTheDefault() {
    #expect(ShortcutMode.dryRun.inputMode == .dryRun)
    #expect(ShortcutMode.background.inputMode == .background)
    #expect(ShortcutMode.drive.inputMode == .drive)
    #expect(ShortcutMode(rawValue: "dry-run") == .dryRun)
    #expect(FreefallShortcuts.appShortcuts.count == 2)
}
