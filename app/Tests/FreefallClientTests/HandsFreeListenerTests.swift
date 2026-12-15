import Testing
@testable import FreefallClient

/// What hands-free does with each finished sentence.
@Suite struct HandsFreeListenerTests {
    final class Seen { var requests: [String] = []; var failures: [LocalTranscriber.Problem] = [] }

    func listener(_ seen: Seen) -> HandsFreeListener {
        let l = HandsFreeListener()
        l.onRequest = { seen.requests.append($0) }
        l.onFailure = { seen.failures.append($0) }
        return l
    }

    @Test func onlyAddressedSentencesBecomeRequests() {
        let seen = Seen(), l = listener(seen)
        l.handle(.words("what time is it"), follow: false)
        l.handle(.words("Freefall, open gmail.com"), follow: false)
        #expect(seen.requests == ["open gmail.com"])
    }

    @Test func aBareWakeWordTakesTheNextSentence() {
        let seen = Seen(), l = listener(seen)
        l.handle(.words("Freefall"), follow: false)
        #expect(seen.requests.isEmpty)
        l.handle(.words("open Notes"), follow: true)
        #expect(seen.requests == ["open Notes"])
    }

    @Test func problemsThatNeedTheUserStopListening() {
        let seen = Seen(), l = listener(seen)
        l.handle(.nothing(.noSpeech), follow: false)
        l.handle(.nothing(.failed), follow: false)
        #expect(seen.failures.isEmpty)
        l.handle(.nothing(.dictationOff), follow: false)
        #expect(seen.failures == [.dictationOff])
    }
}
