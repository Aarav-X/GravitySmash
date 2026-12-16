import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

private final class FakeDictationMic: DictationMic {
    var onChunk: ((Data) -> Void)?
    var running = false
    func start() throws { running = true }
    func stop() {
        onChunk?(Data([3, 4]))  // final partial chunk
        running = false
    }
}

/// A synthetic field, a fake microphone, dry-run sessions and recording
/// posters only. No Accessibility queries, event taps or devices.
@Suite struct DictationTests {
    private func client() -> ClientSession {
        var config = SessionConfig()
        config.mode = .dryRun
        return ClientSession(config: config)
    }

    @Test func secureOrUnknownFocusNeverOpensTheMic() {
        let s = client()
        let mic = FakeDictationMic()
        let refused: [(String, String?)] = [
            ("AXTextField", "AXSecureTextField"), ("AXSecureTextField", ""),
            ("AXButton", ""), ("AXTextArea", "AXPasswordField"), ("AXTextField", nil),
        ]
        for (role, subrole) in refused {
            let field = DictationField(isCurrent: { DictationField.eligible(role: role, subrole: subrole) },
                                        insert: { _ in Issue.record("Unexpected write"); return false })
            s.beginDictation(field: field, mic: mic)
            #expect(!s.hasDictation && !mic.running)
        }
        #expect(DictationField.eligible(role: "AXTextField", subrole: "AXSearchField"))
        #expect(DictationField.eligible(role: "AXTextArea", subrole: ""))
    }

    @MainActor @Test func oneHoldOneReplyNoTaskOrHistory() async throws {
        let s = client()
        var sent: [Envelope] = []
        s.connection.sentTap = { sent.append($0) }
        var recording: [Bool] = []
        s.events.dictationRecording = { recording.append($0) }
        s.events.commandDone = { _, _ in Issue.record("Dictation in task history") }
        let mic = FakeDictationMic()
        let field = DictationField(isCurrent: { true }, insert: { _ in Issue.record("Dry-run wrote text"); return false })
        s.beginDictation(field: field, mic: mic)
        mic.onChunk?(Data([1, 2]))
        s.endDictation()
        s.endDictation()
        #expect(recording == [true, false])
        #expect(!mic.running)
        #expect(sent.map(\.type) == [EventType.inputDictation])
        #expect(s.connection.sentFrames == 0)
        let event = try #require(sent.first)
        let recordingEvent = try event.payload(InputDictation.self)
        #expect(Data(base64Encoded: recordingEvent.pcm) == Data([1, 2, 3, 4]))

        var cmd = WireCommand(cmdID: "first", line: #"type "Hello""#, mode: "dry-run")
        cmd.dictation_id = recordingEvent.dictation_id
        let commands = try JSONValue.from(CommandsEvent(cmds: [cmd]))
        s.handle(Envelope(type: EventType.commands, ts: 0, data: commands))
        for _ in 0..<100 where s.busy { try await Task.sleep(nanoseconds: 10_000_000) }
        #expect(!s.hasDictation && !s.busy)
        cmd.cmd_id = "replay"
        s.queue = [cmd]
        s.pump()
        let results = try sent.filter { $0.type == EventType.commandResults }.flatMap { try $0.payload(CommandResults.self).results }
        #expect(results.map(\.ok) == [true, false])
    }

    @Test func oldBrainsAndUnrelatedErrorsCannotClaimARecording() throws {
        let s = client()
        s.handle(Envelope(type: EventType.sessionCreated, ts: 0, data: ["session": .string("old")]))
        #expect(!s.supportsDictation)
        s.handle(Envelope(type: EventType.sessionCreated, ts: 0, data: ["session": .string("new"), "dictation": .bool(true)]))
        #expect(s.supportsDictation)
        let field = DictationField(isCurrent: { true }, insert: { _ in false })
        s.beginDictation(field: field, mic: FakeDictationMic())
        s.endDictation()
        let hold = try #require(s.dictation)
        for id in [UUID().uuidString, hold.id] {
            let data: JSONValue = ["code": .string("dictation"), "message": .string("Declined"), "dictation_id": .string(id)]
            s.handle(Envelope(type: EventType.error, ts: 0, data: data))
            #expect(s.hasDictation == (id != hold.id))
        }
    }

    @Test func focusChangeOverflowAndStopDiscardTheRecording() {
        let s = client()
        var sent: [Envelope] = []
        s.connection.sentTap = { sent.append($0) }
        var focused = true
        let field = DictationField(isCurrent: { focused }, insert: { _ in Issue.record("Unexpected write"); return false })
        let mic = FakeDictationMic()
        s.beginDictation(field: field, mic: mic)
        focused = false
        s.endDictation()
        focused = true
        s.beginDictation(field: field, mic: mic)
        mic.onChunk?(Data(count: Dictation.limit + 2))
        s.endDictation()
        s.beginDictation(field: field, mic: mic)
        s.userInput(.killAll)  // double Esc
        s.endDictation()
        #expect(!mic.running && !s.hasDictation)
        #expect(sent.map(\.type) == [EventType.inputNack])
        #expect(s.connection.sentFrames == 0)
    }

    @Test func stopInvalidatesTheFieldEvenAfterResuming() throws {
        let s = client()
        let field = DictationField(isCurrent: { true }, insert: { _ in Issue.record("Unexpected write"); return false })
        s.beginDictation(field: field, mic: FakeDictationMic())
        s.endDictation()
        let hold = try #require(s.dictation)
        s.userInput(.killAll)
        s.beginDictation(field: field, mic: FakeDictationMic())
        s.endDictation()
        var cmd = WireCommand(cmdID: "old", line: #"type "Late""#, mode: "dry-run")
        cmd.dictation_id = hold.id
        var reply: Envelope?
        s.connection.sentTap = { reply = $0 }
        s.queue = [cmd]
        s.pump()
        let result = try #require(reply).payload(CommandResults.self)
        #expect(result.results.first?.ok == false)
        #expect(s.hasDictation)
    }

    @Test func writeOnlyToOriginalFieldAndNeverFallBackToKeys() {
        let poster = RecordingPoster()
        let executor = Executor(mode: .background, poster: poster)
        var writes: [String] = []
        var focused = true
        let field = DictationField(isCurrent: { focused }, insert: { text in writes.append(text); return true })
        let result = executor.dictate("Hello\nthere", into: field, current: { true })
        #expect(result.ok && result.via == "ax-insert")
        focused = false
        #expect(!executor.dictate("Moved", into: field, current: { true }).ok)
        var current = true
        let stopped = DictationField(isCurrent: { current = false; return true }, insert: field.insert)
        #expect(!executor.dictate("Stopped", into: stopped, current: { current }).ok)
        let readOnly = DictationField(isCurrent: { true }, insert: { _ in false })
        #expect(!executor.dictate("No", into: readOnly, current: { true }).ok)
        focused = true
        executor.mode = .guide
        #expect(!executor.dictate("Guide", into: field, current: { true }).ok)
        #expect(writes == ["Hello\nthere"] && poster.log.isEmpty)
    }
}
