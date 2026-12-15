/// Scores the target appearance and activation on the fixture's monotonic clock.
struct LatencyBenchmark {
    struct Trial: Equatable {
        let number: Int
        let slot: Int
        let delayMs: Int
    }

    enum Outcome: String, Encodable {
        case hit, timeout, cancelled
    }

    struct Sample: Encodable {
        let event = "trial"
        let trial: Int
        let slot: Int
        let delayMs: Int
        let outcome: Outcome
        let misses: Int
        let visibleAtNs: UInt64?
        let hitAtNs: UInt64?
        let latencyMs: Double?
    }

    struct Summary: Encodable {
        let event = "summary"
        let trials: Int
        let hits: Int
        let misses: Int
        let timeouts: Int
        let cancelled: Int
        let successRate: Double
        let medianMs: Double?
        let p95Ms: Double?
    }

    static let slots = 6
    static let timeoutMs = 5_000
    static let allowedDelayMs = 600...1_800

    let trialCount = 20
    private var randomState: UInt64
    private(set) var current: Trial?
    private var visibleAtNs: UInt64?
    private(set) var samples: [Sample] = []
    private var misses = 0

    init(seed: UInt64) { randomState = seed }

    mutating func begin() -> Trial? {
        guard current == nil, samples.count < trialCount else { return nil }
        let delay = Self.allowedDelayMs.lowerBound + Int(next() % UInt64(Self.allowedDelayMs.count))
        let slot = Int(next() % UInt64(Self.slots))
        let trial = Trial(number: samples.count + 1, slot: slot, delayMs: delay)
        current = trial
        return trial
    }

    mutating func show(at timestamp: UInt64) {
        guard current != nil, visibleAtNs == nil else { return }
        visibleAtNs = timestamp
    }

    mutating func click(slot: Int?, at timestamp: UInt64) -> Sample? {
        guard let current, let visibleAtNs, timestamp >= visibleAtNs else { return nil }
        if timestamp - visibleAtNs >= UInt64(Self.timeoutMs) * 1_000_000 {
            return finish(.timeout)
        }
        guard slot == current.slot else {
            misses += 1
            return nil
        }
        return finish(.hit, hitAtNs: timestamp)
    }

    mutating func timeOut() -> Sample? { finish(.timeout) }

    mutating func cancel() -> Sample? { finish(.cancelled) }

    private mutating func finish(_ outcome: Outcome, hitAtNs: UInt64? = nil) -> Sample? {
        guard let current else { return nil }
        let latencyMs = hitAtNs.flatMap { hit in visibleAtNs.map { Double(hit - $0) / 1_000_000 } }
        let sample = Sample(trial: current.number, slot: current.slot, delayMs: current.delayMs,
                            outcome: outcome, misses: misses, visibleAtNs: visibleAtNs,
                            hitAtNs: hitAtNs, latencyMs: latencyMs)
        samples.append(sample)
        self.current = nil
        visibleAtNs = nil
        misses = 0
        return sample
    }

    var summary: Summary {
        let latencies = samples.compactMap(\.latencyMs).sorted()
        let median = latencies.isEmpty ? nil : (latencies[(latencies.count - 1) / 2] + latencies[latencies.count / 2]) / 2
        let p95Index = (latencies.count * 95 + 99) / 100 - 1
        return Summary(trials: samples.count, hits: latencies.count, misses: samples.reduce(0) { $0 + $1.misses },
                       timeouts: samples.filter { $0.outcome == .timeout }.count,
                       cancelled: samples.filter { $0.outcome == .cancelled }.count,
                       successRate: samples.isEmpty ? 0 : Double(latencies.count) / Double(samples.count),
                       medianMs: median, p95Ms: latencies.isEmpty ? nil : latencies[p95Index])
    }

    private mutating func next() -> UInt64 {
        // Use the upper bits so seeded trials agree across builds and runs.
        randomState = randomState &* 6_364_136_223_846_793_005 &+ 1_442_695_040_888_963_407
        return randomState >> 32
    }
}
