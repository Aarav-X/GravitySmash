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
