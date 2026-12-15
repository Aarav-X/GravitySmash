import Testing
@testable import FixtureApp

@Test func seedReproducesVariedDelaysAndSlots() throws {
    func plan(seed: UInt64) throws -> [LatencyBenchmark.Trial] {
        var bench = LatencyBenchmark(seed: seed)
        var trials: [LatencyBenchmark.Trial] = []
        for _ in 0..<bench.trialCount {
            let next = bench.begin()
            trials.append(try #require(next))
            _ = bench.timeOut()
        }
        #expect(bench.begin() == nil)
        return trials
    }

    let trials = try plan(seed: 42)
    #expect(trials == (try plan(seed: 42)))
    #expect(trials != (try plan(seed: 43)))
    #expect(Set(trials.map(\.slot)).count > 1)
    #expect(Set(trials.map(\.delayMs)).count > 1)
    #expect(trials.allSatisfy { (0..<LatencyBenchmark.slots).contains($0.slot) })
    #expect(trials.allSatisfy { LatencyBenchmark.allowedDelayMs.contains($0.delayMs) })
}

@Test func onlyTheFirstCorrectActivationScoresAndOnlyVisibleMissesCount() throws {
    var bench = LatencyBenchmark(seed: 42)
    let next = bench.begin()
    let trial = try #require(next)
    #expect(bench.begin() == nil)
    #expect(bench.click(slot: trial.slot, at: 500_000_000) == nil)
    bench.show(at: 1_000_000_000)
    bench.show(at: 1_300_000_000)
    #expect(bench.click(slot: nil, at: 1_400_000_000) == nil)
    #expect(bench.click(slot: (trial.slot + 1) % LatencyBenchmark.slots, at: 1_450_000_000) == nil)
    let response = bench.click(slot: trial.slot, at: 1_500_000_000)
    let hit = try #require(response)
    #expect(hit.outcome == .hit)
    #expect(hit.visibleAtNs == 1_000_000_000)
    #expect(hit.hitAtNs == 1_500_000_000)
    #expect(hit.latencyMs == 500)
    #expect(hit.misses == 2)
    #expect(bench.click(slot: trial.slot, at: 1_600_000_000) == nil)
    #expect(bench.samples.count == 1)
}

@Test func aLateClickIsATimeoutEvenIfTheTimerHasNotRun() throws {
    var bench = LatencyBenchmark(seed: 0)
    let next = bench.begin()
    let trial = try #require(next)
    bench.show(at: 1_000_000_000)
    let response = bench.click(slot: trial.slot, at: 6_000_000_000)
    let sample = try #require(response)
    #expect(sample.outcome == .timeout)
    #expect(sample.latencyMs == nil)
    #expect(bench.timeOut() == nil)
}

@Test func summaryIncludesTimeoutsAndCancellationInTheSuccessRate() throws {
    var bench = LatencyBenchmark(seed: 0)
    for latency in [300, 100, 700, 500] {
        let next = bench.begin()
        let trial = try #require(next)
        bench.show(at: 1_000_000_000)
        _ = bench.click(slot: nil, at: 1_050_000_000)
        _ = bench.click(slot: trial.slot, at: 1_000_000_000 + UInt64(latency) * 1_000_000)
    }
    _ = bench.begin()
    let timeout = bench.timeOut()
    let undrawn = try #require(timeout)
    #expect(undrawn.visibleAtNs == nil)
    _ = bench.begin()
    let cancelled = bench.cancel()
    let stopped = try #require(cancelled)
    #expect(stopped.outcome == .cancelled)
    let summary = bench.summary
    #expect(summary.trials == 6)
    #expect(summary.hits == 4)
    #expect(summary.misses == 4)
    #expect(summary.timeouts == 1)
    #expect(summary.cancelled == 1)
    #expect(summary.successRate == 4.0 / 6)
    #expect(summary.medianMs == 400)
    #expect(summary.p95Ms == 700)
}

@Test func noHitsProducesNoLatencyStatistics() {
    var bench = LatencyBenchmark(seed: 0)
    _ = bench.begin()
    _ = bench.timeOut()
    #expect(bench.summary.successRate == 0)
    #expect(bench.summary.medianMs == nil)
    #expect(bench.summary.p95Ms == nil)
}
