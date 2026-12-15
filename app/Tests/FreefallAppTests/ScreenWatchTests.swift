import Foundation
import FreefallCore
import Testing
@testable import FreefallApp

private func offer(_ fields: [String: Any]) throws -> SessionCreated {
    let base: [String: Any] = ["session": "s", "brain": "test"]
    let json = base.merging(fields) { _, new in new }
    return try JSONDecoder().decode(SessionCreated.self, from: JSONSerialization.data(withJSONObject: json))
}

private func update(_ state: String, id: String) throws -> WatchState {
    let json = ["state": state, "id": id, "message": "Watch update"]
    return try JSONDecoder().decode(WatchState.self, from: JSONSerialization.data(withJSONObject: json))
}

private let accepted = Disclosure.Consent(accepted: ["OpenAI"])

private func negotiatedWatch() throws -> ScreenWatch {
    let created = try offer(["decider": "openai:gpt-6-luna", "watch_checks_per_minute": 6, "watch_usd_per_hour": 0.0684])
    return ScreenWatch(created, consent: accepted, target: "FixtureApp")
}

@Test func watchesRequireNegotiatedPricingAndAnAcceptedChecker() throws {
    let old = try offer(["decider": "openai:gpt-6-luna"])
    #expect(ScreenWatch(old, consent: accepted, target: nil).offer == nil)
    for vendor in ["openai", "structured:some-provider"] {
        let server = try offer(["decider": vendor, "watch_checks_per_minute": 6, "watch_usd_per_hour": 0.0684])
        #expect(ScreenWatch(server, consent: .init(accepted: []), target: nil).offer == nil)
    }
    let watch = try negotiatedWatch()
    #expect(watch.offer?.cost.contains("0.068") == true)
    #expect(watch.title == nil)
    #expect(watch.cancellationHint(shortcut: "⌃Space") == nil)
}

@Test func aWatchDisclosesItsTargetUntilCancellationIsAcknowledged() throws {
    var watch = try negotiatedWatch()
    let pending = watch.start(question: "Done?", followUp: nil, minutes: 30)
    let start = try #require(pending)
    #expect(start.follow_up == nil && start.ttl_s == 1800)
    #expect(watch.title == "Watching FixtureApp → OpenAI")
    #expect(watch.indicator?.contains("FixtureApp") == true)
    #expect(watch.cancellationHint(shortcut: "⌃Space") == "Hold ⌃Space and say “stop” to cancel the watch.")
    #expect(watch.cancellationHint(shortcut: "Control Space")?.contains("Control Space") == true)
    let cancel = watch.cancel()
    let stop = try #require(cancel)
    #expect(stop.action == "cancel" && stop.id == start.id && stop.question == nil)
    #expect(watch.title != nil && watch.cancelling)
    _ = watch.receive(try update("cancelled", id: "old"))
    #expect(watch.title != nil)
    _ = watch.receive(try update("cancelled", id: stop.id))
    #expect(watch.title == nil && !watch.matched)
    #expect(watch.cancellationHint(shortcut: "⌃Space") == nil)
}

@Test func theCurrentWatchNotifiesOnlyOnceAndDoesNotKeepTheTask() throws {
    var watch = try negotiatedWatch()
    let pending = watch.start(question: "Done?", followUp: "Open it", minutes: 5)
    let start = try #require(pending)
    #expect(start.follow_up == "Open it")
    let match = try update("matched", id: start.id)
    let first = watch.receive(match)
    let duplicate = watch.receive(match)
    #expect(first && !duplicate && watch.matched && watch.request == nil)
    watch.dismissResult()
    let another = watch.start(question: "Saved?", followUp: nil, minutes: 15)
    let next = try #require(another)
    #expect(next.id != start.id && next.follow_up == nil)
    _ = watch.receive(match)
    #expect(watch.request == next && watch.result == nil)
    _ = watch.receive(try update("expired", id: next.id))
    #expect(watch.request == nil && !watch.matched)
    watch = ScreenWatch()
    #expect(watch.offer == nil && watch.result == nil && watch.request == nil)
}

@Test func watchFieldsHaveTheSameLimitsAsTheWireFormat() throws {
    var watch = try negotiatedWatch()
    let empty = watch.start(question: " \n", followUp: nil, minutes: 30)
    let long = watch.start(question: String(repeating: "é", count: 513), followUp: nil, minutes: 30)
    let blankTask = watch.start(question: "Done?", followUp: " ", minutes: 30)
    let invalidTTL = watch.start(question: "Done?", followUp: nil, minutes: 61)
    #expect(empty == nil && long == nil && blankTask == nil && invalidTTL == nil)
}
