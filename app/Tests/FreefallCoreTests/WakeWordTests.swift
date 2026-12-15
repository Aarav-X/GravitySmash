import Testing
@testable import FreefallCore

/// Hands-free: only a sentence that starts with "Freefall" is a request.
@Suite struct WakeWordTests {
    @Test func aSentenceThatStartsWithTheWakeWordIsARequest() {
        #expect(WakeWord.parse("Freefall, open gmail.com") == .command("open gmail.com"))
        #expect(WakeWord.parse("freefall open Terminal.") == .command("open Terminal"))
        #expect(WakeWord.parse("Free fall open notes") == .command("open notes"))
        #expect(WakeWord.parse("Free-fall: scroll down") == .command("scroll down"))
        #expect(WakeWord.parse("Hey Freefall, what's on screen?") == .command("what's on screen"))
        #expect(WakeWord.parse("OK free fall open Safari") == .command("open Safari"))
    }

    @Test func theWakeWordAloneWaitsForTheNextSentence() {
        #expect(WakeWord.parse("Freefall") == .wakeOnly)
        #expect(WakeWord.parse("Hey Freefall.") == .wakeOnly)
        #expect(!WakeWord.addressed("Hey free"))
        #expect(WakeWord.addressed("Freefall open"))
    }

    @Test func everythingElseIsIgnored() {
        #expect(WakeWord.parse("we tested Freefall today") == .notForUs)
        #expect(WakeWord.parse("I felt free yesterday") == .notForUs)
        #expect(WakeWord.parse("free time") == .notForUs)
        #expect(WakeWord.parse("hey hey hey Freefall open Notes") == .notForUs)  // at most two fillers
        #expect(WakeWord.parse("") == .notForUs)
    }
}
