import Foundation
import Testing
@testable import FreefallClient

/// Push-to-talk speech to text on the Mac: what the user is told when no
/// words come back.
@Suite struct LocalTranscriberTests {
    func err(_ domain: String, _ code: Int) -> NSError { NSError(domain: domain, code: code) }

    @Test func wordsWinOverALaterError() {
        #expect(LocalTranscriber.outcome(words: " open terminal ", error: nil) == .words("open terminal"))
        #expect(LocalTranscriber.outcome(words: "open terminal", error: err("kAFAssistantErrorDomain", 1110)) == .words("open terminal"))
    }

    @Test func errorsSayWhatToFix() {
        #expect(LocalTranscriber.outcome(words: "", error: err("kAFAssistantErrorDomain", 1101)) == .nothing(.dictationOff))
        #expect(LocalTranscriber.outcome(words: "", error: err("kAFAssistantErrorDomain", 1110)) == .nothing(.noSpeech))
        #expect(LocalTranscriber.outcome(words: "", error: err("kAFAssistantErrorDomain", 216)) == .nothing(.noSpeech))
        #expect(LocalTranscriber.outcome(words: "", error: err("SomeOtherDomain", 7)) == .nothing(.failed))
        #expect(LocalTranscriber.outcome(words: "  ", error: nil) == .nothing(.noSpeech))
    }

    @Test func messagesFitTheOverlay() {
        let all: [LocalTranscriber.Problem] = [.notAllowed, .restricted, .noOnDeviceModel, .dictationOff, .unavailable, .noSpeech, .failed]
        for p in all { #expect((p.message ?? "").count <= 40) }  // BuddyModel.showError keeps 40
        #expect(LocalTranscriber.Problem.noSpeech.message == nil)  // nothing said: back to idle
    }
}
