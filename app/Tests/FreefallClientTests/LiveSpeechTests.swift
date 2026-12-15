import Foundation
import Testing
@testable import FreefallCore
@testable import FreefallClient

@MainActor @Test func speechPlannerUsesTheEnabledVoiceOnly() throws {
    let s = ClientSession(config: SessionConfig())
    let speaker = FakeSpeech()
    s.speaker = speaker
    s.handle(try Envelope.decode(#"{"type":"live.state","id":"l","ts":1,"data":{"on":true,"provider":"speech-planner","fps":0}}"#))
    s.say("silent")
    s.speakLive = true
    s.say("spoken")
    s.handle(try Envelope.decode(#"{"type":"live.state","id":"l","ts":2,"data":{"on":true,"provider":"gemini-live:test"}}"#))
    s.say("native audio")
    #expect(speaker.spoken == ["spoken"])
}

@MainActor @Test func emergencyStopIsLocalEvenWithoutBrainAcknowledgement() {
    let s = ClientSession(config: SessionConfig())
    var stopped = false
    s.events.emergencyStop = { stopped = true }
    s.escapePressed()
    #expect(!stopped)
    s.userInput(.killAll)
    #expect(stopped && s.stopped)
}

@Test func speechPlannerAudioIsDistinctFromPushToTalk() throws {
    let frame = MediaFrame(kind: .speechPlanner, ts: 0, seq: 1, payload: Data([0, 0]))
    #expect(frame.encoded().first == 4)
    #expect(frame.kind != .pcm16)
    let data = try JSONEncoder().encode(LiveStart(provider: CustomServer.live, speech_url: BrainLaunch.Voice.localURL))
    let json = try #require(JSONSerialization.jsonObject(with: data) as? [String: String])
    #expect(json["speech_url"] == BrainLaunch.Voice.localURL)
}
