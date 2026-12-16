import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Offline speech engine: records queued sentences and start times.
final class ScriptedSpeech: SpeechEngine {
    let name = "scripted"
    var clock: () -> Double = { 0 }
    var spoken: [String] = []
    var queue: [String] = []
    var startedAt: [String: Double] = [:]
    var stops = 0
    var autoStart = false
    var onPlaybackStart: (() -> Void)?
    var onPlaybackFinish: (() -> Void)?
    var onPlaybackLevel: ((Double) -> Void)?
    var lastPlaybackActiveAt: Double?
    var reportsPlayback: Bool { true }
    var isSpeaking: Bool { !queue.isEmpty }

    func speak(_ text: String) {
        spoken.append(text)
        queue.append(text)
        startedAt[text] = clock()
        if autoStart { notePlaybackStart() }
    }

    func notePlaybackStart() {
        lastPlaybackActiveAt = clock()
        onPlaybackStart?()
    }

    func notePlaybackFinishOne() {
        if !queue.isEmpty { queue.removeFirst() }
        lastPlaybackActiveAt = clock()
        onPlaybackFinish?()
    }

    func stop() {
        stops += 1
        queue.removeAll()
        lastPlaybackActiveAt = clock()
    }
}

@Suite struct SpeechStreamingTests {
    @Test func sentenceSplitterHandlesAbbreviationsDecimalsUrlsAndChunks() {
        var splitter = SentenceSplitter()
        #expect(splitter.feed("Dr. Smith paid 3.") == [])
        #expect(splitter.feed("5 dollars at example.com. ") == ["Dr. Smith paid 3.5 dollars at example.com."])
        #expect(splitter.feed("It works, e.g. in tests! ") == ["It works, e.g. in tests!"])
        #expect(splitter.feed("Trailing fragment") == [])
        #expect(splitter.flush() == ["Trailing fragment"])
        #expect(splitter.flush() == [])
    }

    @Test func streamingSpeakerStartsFirstSentenceBeforeLaterTextAndLogsLatency() {
        var now = 0.0
        let engine = ScriptedSpeech()
        engine.clock = { now }
        let speaker = StreamingSpeaker(engine: engine, clock: { now })
        var logs: [String] = []
        var starts = 0
        var callbackLatency: Double?
        speaker.onLog = { logs.append($0) }
        speaker.onFirstAudioStart = { starts += 1 }
        speaker.onFirstAudioLatency = { callbackLatency = $0 }

        #expect(speaker.feed("First sentence. ") == ["First sentence."])
        #expect(engine.spoken == ["First sentence."])
        #expect(engine.startedAt["First sentence."] == 0)
        #expect(speaker.isSpeaking)

        now = 0.05
        engine.notePlaybackStart()
        #expect(starts == 1)
        #expect(abs((speaker.firstAudioLatency ?? -1) - 0.05) < 0.0001)
        #expect(abs((callbackLatency ?? -1) - 0.05) < 0.0001)
        #expect(logs.contains { $0.contains("first audio") && $0.contains("ms") })

        // The second sentence arrives much later; the first is already playing.
        now = 0.5
        #expect(speaker.feed("Second sentence.") == [])
        #expect(speaker.flush() == ["Second sentence."])
        #expect(engine.spoken == ["First sentence.", "Second sentence."])
        #expect(engine.startedAt["Second sentence."] == 0.5)
        #expect((speaker.firstAudioLatency ?? .infinity) < 0.5)
    }

    @Test func echoGuardIgnoresMatchingPlaybackAndTriggersOnLouderSustainedVoice() {
        var now = 0.0
        let detector = BargeInDetector(clock: { now })
        detector.micAllowed = true
        var fired = 0
        detector.onBargeIn = { fired += 1 }
        let matching = Array(repeating: Int16(16_000), count: 480)  // ~0.49 RMS
        let loud = Array(repeating: Int16(30_000), count: 480)  // ~0.92 RMS

        for i in 0..<4 {
            now = Double(i) * 0.04
            detector.recordPlayback(level: 0.5, at: now)
            #expect(!detector.processMic(samples: matching, at: now))
        }
        #expect(fired == 0)

        now = 0.20
        detector.recordPlayback(level: 0.5, at: now)
        #expect(!detector.processMic(samples: loud, at: now))
        now = 0.24
        detector.recordPlayback(level: 0.5, at: now)
        #expect(detector.processMic(samples: loud, at: now))
        #expect(fired == 1)
    }

    @Test func bargeInStopsPlaybackAndDropsQueuedSentences() async {
        await MainActor.run {
            let s = ClientSession(config: SessionConfig())
            let fake = ScriptedSpeech()
            fake.clock = { s.clock.now() }
            s.speaker = fake
            s.handsFree = true
            s.handle(Envelope(type: EventType.say, ts: 0, data: ["text": .string("First sentence. Second sentence. Third sentence.")]))
            #expect(fake.spoken == ["First sentence.", "Second sentence.", "Third sentence."])
            #expect(fake.queue.count == 3)
            #expect(s.streamingSpeaker?.isSpeaking == true)

            let loud = Array(repeating: Int16(30_000), count: 480)
            let t = s.clock.now()
            #expect(!s.processMicrophone(samples: loud, at: t))
            #expect(s.processMicrophone(samples: loud, at: t + 0.04))
            #expect(fake.stops == 1)
            #expect(fake.queue.isEmpty)
            #expect(s.streamingSpeaker?.isSpeaking == false)
        }
    }

    @Test func bargeInNeverFiresOrOpensMicWhenListeningIsNotAllowed() async {
        await MainActor.run {
            let s = ClientSession(config: SessionConfig())
            let fake = ScriptedSpeech()
            fake.clock = { s.clock.now() }
            s.speaker = fake
            #expect(s.micAllowed == false)
            #expect(s.handsFree == false)
            s.handle(Envelope(type: EventType.say, ts: 0, data: ["text": .string("First sentence. Second sentence.")]))
            #expect(fake.spoken.count == 2)

            let loud = Array(repeating: Int16(30_000), count: 480)
            for i in 0..<4 {
                #expect(!s.processMicrophone(samples: loud, at: s.clock.now() + Double(i) * 0.04))
            }
            #expect(fake.stops == 0)
            #expect(fake.queue.count == 2)

            let detector = BargeInDetector(clock: { 0 })
            detector.micAllowed = false
            detector.handsFree = false
            var fired = false
            detector.onBargeIn = { fired = true }
            #expect(!detector.processMic(samples: loud, at: 0))
            #expect(!detector.processMic(pcm: PCMChunker.littleEndian(loud), at: 0.04))
            #expect(!fired)
        }
    }

    @Test func echoGuardStaysActiveAcrossLongAndMultiSentenceSystemSpeech() {
        var now = 0.0
        let engine = ScriptedSpeech()
        engine.clock = { now }
        let speaker = StreamingSpeaker(engine: engine, clock: { now })
        let detector = BargeInDetector(clock: { now }, handsFree: true)
        var fired = 0
        detector.onBargeIn = { fired += 1 }
        speaker.onPlaybackActivity = { level, at in
            if level > 0 { detector.recordPlayback(level: level, at: at) }
            else { detector.setPlaybackActive(false, at: at) }
        }

        speaker.speak("First long sentence. Second long sentence.")
        engine.notePlaybackStart()
        // 2.5s into SystemSpeech (no per-chunk levels): playback floor must
        // still guard against self-echo (~0.24 RMS).
        now = 2.5
        #expect(!detector.processMicLevel(0.24, at: now))
        #expect(!detector.processMicLevel(0.24, at: now + 0.04))
        #expect(fired == 0)

        // Sentence 1 finishes while sentence 2 is still queued: playback stays active.
        now = 3.0
        engine.notePlaybackFinishOne()
        #expect(speaker.isSpeaking)
        #expect(detector.isPlaybackActive)
        now = 4.0
        #expect(!detector.processMicLevel(0.24, at: now))
        #expect(!detector.processMicLevel(0.24, at: now + 0.04))
        #expect(fired == 0)

        // Loud user speech above the floor triggers barge-in cleanly.
        now = 4.2
        #expect(!detector.processMicLevel(0.50, at: now))
        #expect(detector.processMicLevel(0.50, at: now + 0.04))
        #expect(fired == 1)

        // After all queued sentences finish and echo tail decays, normal voice triggers.
        now = 5.0
        engine.notePlaybackFinishOne()
        #expect(!speaker.isSpeaking)
        #expect(!detector.isPlaybackActive)
        now = 8.0
        #expect(!detector.processMicLevel(0.12, at: now))
        #expect(detector.processMicLevel(0.12, at: now + 0.04))
        #expect(fired == 2)
    }
}
