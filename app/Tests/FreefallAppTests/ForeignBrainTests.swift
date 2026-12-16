import Foundation
import FreefallClient
import FreefallCore
import Testing
@testable import FreefallApp

/// A program the app did not start has the brain port. It would get the screen
/// and could act with no confirmation, so no session may open.
@MainActor
@Test func aForeignProgramOnTheBrainPortGetsNoSession() {
    let state = onboardingState()
    state.autoStartBrain = true
    state.brainURL = "ws://127.0.0.1:9876/v1/session"
    var asked = 0
    state.ensureBrain = { _, done in
        asked += 1
        done(.alreadyRunning)
    }
    state.connect()
    let why = BrainLaunch.foreignBrainMessage(port: 9876)
    #expect(asked == 1 && state.session == nil)
    #expect(state.status == .unreachable(why) && state.brainNote == why)
    #expect(why.contains("9876") && why.contains("Start the brain automatically"))
}
