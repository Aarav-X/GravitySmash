import Testing
@testable import FreefallClient
@testable import FreefallCore
@testable import FreefallApp

@MainActor
struct PracticeSessionTests {
    func waitingForPractice() -> AppState {
        let state = onboardingState()
        state.mode = .background
        state.autoStartBrain = true
        state.ensureBrain = { _, _ in }  // keep startup pending without a real connection
        state.runInstantDemo()
        return state
    }

    func session(_ state: AppState) -> ClientSession {
        var config = SessionConfig()
        config.mode = state.effectiveMode
        let s = ClientSession(config: config)
        state.session = s
        state.wire(s)
        return s
    }

    @Test(arguments: [false, true])
    func stoppingQueuedPracticeAllowsRetry(sessionOpening: Bool) throws {
        let state = waitingForPractice()
        let opening = sessionOpening ? session(state) : nil
        try #require(state.status == .connecting && state.demo == .running)
        state.stop()
        opening?.events.connected(SessionCreated(session: "late"))
        #expect(state.pendingText.isEmpty)
        #expect(state.demo != .running && state.effectiveMode == .background)
        #expect(state.session == nil)
        state.runInstantDemo()
        #expect(state.demo == .running && state.effectiveMode == .dryRun)
        #expect(state.pendingText == [PendingText(text: AppState.instantDemoText)])
    }

    @Test func changingModeKeepsThePracticeSessionUntilItFinishes() throws {
        let state = waitingForPractice()
        let s = session(state)
        s.events.connected(SessionCreated(session: "practice"))
        try #require(state.pendingText.isEmpty && s.config.mode == .dryRun)
        state.mode = .guide
        #expect(state.session === s && state.effectiveMode == .dryRun)
        state.demoProgress(TaskUpdated(taskID: "1", state: "done", title: "scroll down"))
        #expect(state.demo != .running && state.effectiveMode == .guide)
    }

    @Test func replacingASentPracticeSessionRestoresOrdinaryAnswers() throws {
        let state = waitingForPractice()
        let s = session(state)
        s.events.connected(SessionCreated(session: "practice"))
        try #require(state.pendingText.isEmpty && state.demo == .running)
        // Done on the practice page reconnects before the old task finishes.
        state.connect()
        let next = session(state)
        next.events.connected(SessionCreated(session: "new"))
        state.showAnswer("A normal reply")
        #expect(state.demo != .running && next.config.mode == .background)
        #expect(state.answer == "A normal reply")
    }
}
