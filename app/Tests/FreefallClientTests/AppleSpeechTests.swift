import Foundation
import Speech
import Testing
@testable import FreefallClient

@Suite struct AppleSpeechTests {
    @Test func pcm16BecomesFloatSamples() throws {
        // 0, +max, -min as little-endian Int16.
        let pcm = PCMChunker.littleEndian([0, Int16.max, Int16.min])
        let buf = try #require(AppleSpeech.floatBuffer(pcm, sampleRate: 24_000))
        #expect(buf.frameLength == 3)
        let s = try #require(buf.floatChannelData?[0])
        #expect(s[0] == 0)
        #expect(abs(s[1] - 1) < 0.001)
        #expect(s[2] == -1)
        #expect(buf.format.sampleRate == 24_000)
    }

    @Test func collectorHandsOverEverythingOnce() {
        let c = PCMCollector()
        c.append(Data([1, 2]))
        c.append(Data([3, 4]))
        #expect(c.take() == Data([1, 2, 3, 4]))
        #expect(c.take().isEmpty)
    }

    @Test func tooShortAudioIsNoSpeechAndNeverAsksForAccess() async {
        await #expect(throws: AppleSpeech.Failure.noSpeech) {
            _ = try await AppleSpeech.transcribe(pcm: Data())
        }
    }

    @Test func failuresHaveShortOverlayText() {
        let all: [AppleSpeech.Failure] = [.denied, .restricted, .unavailable, .onDeviceUnavailable, .dictationOff, .noSpeech, .failed(code: 1234, why: "x")]
        for f in all { #expect(f.short.count <= 40) }
    }
}

@Suite struct AppleSpeechErrorMappingTests {
    @Test func dictationOffAndNoSpeechAreRecognised() {
        func err(_ code: Int, _ msg: String) -> Error {
            NSError(domain: "kAFAssistantErrorDomain", code: code, userInfo: [NSLocalizedDescriptionKey: msg])
        }
        #expect(AppleSpeech.map(err(1101, "x")) == .dictationOff)
        #expect(AppleSpeech.map(err(5, "Siri and Dictation are disabled")) == .dictationOff)
        #expect(AppleSpeech.map(err(1110, "No speech detected")) == .noSpeech)
        #expect(AppleSpeech.map(err(7, "boom")) == .failed(code: 7, why: "boom"))
    }
}

@Suite struct AppleSpeechLocaleTests {
    let en = Locale(identifier: "en-US"), sv = Locale(identifier: "sv-SE"), xx = Locale(identifier: "xx-XX")

    @Test func takesTheFirstLanguageThatWorksOnDevice() throws {
        _ = try #require(SFSpeechRecognizer(locale: en), "this Mac has no en-US recognizer")
        let seen = Box()
        let r = AppleSpeech.chooseLocale(preferred: [xx, en]) { l in seen.add(l); return l == en ? .onDevice : .unsupported }
        #expect(try r.get().locale == en)
        #expect(seen.list == [xx, en])  // the user's order, stopping at the first match
    }

    @Test func aLanguageThatNeedsAServerIsRefusedNotSwitchedToAnother() {
        // Swedish first but online-only, English would work: speaking Swedish must not become English
        // guesses, and nothing may go to a server.
        let r = AppleSpeech.chooseLocale(preferred: [sv, en]) { $0 == sv ? .serverOnly : .onDevice }
        #expect(failure(r) == .onDeviceUnavailable)
    }

    @Test func languagesTheMacCannotRecogniseAtAllAreSkipped() throws {
        _ = try #require(SFSpeechRecognizer(locale: en), "this Mac has no en-US recognizer")
        let r = AppleSpeech.chooseLocale(preferred: [xx, en]) { $0 == xx ? .unsupported : .onDevice }
        #expect(try r.get().locale == en)
    }

    @Test func nothingSupportedIsUnavailableNotOnDeviceUnavailable() {
        let r = AppleSpeech.chooseLocale(preferred: [xx]) { _ in .unsupported }
        #expect(failure(r) == .unavailable)
        #expect(failure(AppleSpeech.chooseLocale(preferred: []) { _ in .onDevice }) == .unavailable)
    }

    @Test func preferredLocalesIsNeverEmpty() {
        #expect(!AppleSpeech.preferredLocales().isEmpty)
    }

    @Test func aTapOnTheTalkKeyNeverReachesTheRecognizerOrAsksForAccess() async {
        // 0.1 s of silence at 24 kHz. Throws before any permission prompt.
        let pcm = Data(count: 2_400 * 2)
        await #expect(throws: AppleSpeech.Failure.noSpeech) {
            _ = try await AppleSpeech.transcribe(pcm: pcm)
        }
        #expect(AppleSpeech.minimumSeconds == 0.25)
    }

    func failure(_ r: Result<AppleSpeech.Chosen, AppleSpeech.Failure>) -> AppleSpeech.Failure? {
        if case .failure(let f) = r { return f }
        return nil
    }

    final class Box: @unchecked Sendable {
        var list: [Locale] = []
        func add(_ l: Locale) { list.append(l) }
    }
}

@Suite struct SpokenTextPayloadTests {
    func json(_ t: ClientSession.TextInput) throws -> [String: Any] {
        try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(t)) as? [String: Any])
    }

    @Test func aSpokenRequestCarriesTheReleasePointRoundedLikeEndAudio() throws {
        let p = try json(ClientSession.textInput("click here", pointer: CGPoint(x: 640.4, y: 415.6)))
        #expect(p["text"] as? String == "click here")
        let pt = try #require(p["pointer"] as? [String: Double])
        #expect(pt == ["x": 640, "y": 416])
    }

    @Test func typedTextCarriesNoPointer() throws {
        let p = try json(ClientSession.textInput("scroll down", pointer: nil))
        #expect(p["pointer"] == nil)
        #expect(p.keys.sorted() == ["text"])
    }
}
