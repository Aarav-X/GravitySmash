import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore
@testable import FreefallApp

/// Offline voice: records each sentence it is asked to speak.
final class RecordingSpeech: SpeechEngine {
    let name = "recording"
    var spoken: [String] = []
    var onPlaybackStart: (() -> Void)?
    var onPlaybackFinish: (() -> Void)?
    var onPlaybackLevel: ((Double) -> Void)?
    var lastPlaybackActiveAt: Double?
    var reportsPlayback: Bool { false }
    var isSpeaking: Bool { !spoken.isEmpty }

    func speak(_ text: String) { spoken.append(text) }
    func stop() {}
}

@MainActor
struct StreamedAnswerTests {
    @Test func streamedSayKeepsFullAnswerOnScreenAndSpeaksEachSentenceOnce() {
        let state = onboardingState()
        let s = ClientSession(config: SessionConfig(), overlay: state.overlay)
        state.session = s
        state.wire(s)
        let voice = RecordingSpeech()
        s.speaker = voice

        for sentence in ["First sentence.", "Second sentence.", "Third sentence."] {
            s.handle(Envelope(type: EventType.say, ts: 0, data: ["text": .string(sentence)]))
        }

        #expect(state.answer == "First sentence. Second sentence. Third sentence.")
        #expect(state.overlay.model.bubble?.text == "First sentence. Second sentence. Third sentence.")
        #expect(voice.spoken == ["First sentence.", "Second sentence.", "Third sentence."])
    }

    @Test func aNewReplyStartsFreshOnScreenAndInTheBubble() {
        let state = onboardingState()
        let s = ClientSession(config: SessionConfig(), overlay: state.overlay)
        state.session = s
        state.wire(s)
        let voice = RecordingSpeech()
        s.speaker = voice

        s.handle(Envelope(type: EventType.say, ts: 0, data: ["text": .string("First sentence.")]))
        s.handle(Envelope(type: EventType.say, ts: 0, data: ["text": .string("Second sentence.")]))
        #expect(state.answer == "First sentence. Second sentence.")

        s.handle(Envelope(type: EventType.taskUpdated, ts: 0, data: ["task_id": .number(2), "state": .string("active"), "title": .string("next")]))
        s.handle(Envelope(type: EventType.say, ts: 0, data: ["text": .string("A new reply.")]))
        #expect(state.answer == "A new reply.")
        #expect(state.overlay.model.bubble?.text == "A new reply.")
        #expect(voice.spoken == ["First sentence.", "Second sentence.", "A new reply."])
    }
}
