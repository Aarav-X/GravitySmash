import AppKit

final class LatencyBenchmarkView: NSView {
    private var benchmark: LatencyBenchmark
    private let status = NSTextField(labelWithString: "Click the target as soon as it appears.")
    private let start = NSButton(title: "Start trial", target: nil, action: nil)
    private let board = LatencyBoard(frame: NSRect(x: 20, y: 20, width: 380, height: 250))
    private var target: LatencyTarget?
    private var timer: DispatchWorkItem?
    private var summaryWritten = false

    init(seed: UInt64) {
        benchmark = LatencyBenchmark(seed: seed)
        super.init(frame: NSRect(x: 0, y: 0, width: 420, height: 340))
        status.frame = NSRect(x: 20, y: 292, width: 250, height: 32)
        start.frame = NSRect(x: 287, y: 292, width: 115, height: 32)
        start.bezelStyle = .rounded
        start.target = self
        start.action = #selector(begin)
        board.wantsLayer = true
        board.layer?.backgroundColor = NSColor.controlBackgroundColor.cgColor
        board.layer?.cornerRadius = 8
        board.onMiss = { [weak self] in self?.click(slot: nil) }
        addSubview(status)
        addSubview(start)
        addSubview(board)
        write(RunInfo(seed: String(seed), plannedTrials: benchmark.trialCount))
    }

    required init?(coder: NSCoder) { nil }

    @objc private func begin() {
        guard let trial = benchmark.begin() else { return }
        start.isEnabled = false
        status.stringValue = "Trial \(trial.number) of \(benchmark.trialCount) · wait for the target"
        schedule(afterMs: trial.delayMs) { [weak self] in self?.reveal(trial) }
    }

    private func reveal(_ trial: LatencyBenchmark.Trial) {
        let button = LatencyTarget(title: "Click target", target: self, action: #selector(targetClicked))
        let column = trial.slot % 3
        let row = trial.slot / 3
        button.frame = NSRect(x: 10 + column * 125, y: 37 + row * 126, width: 110, height: 50)
        button.bezelStyle = .regularSquare
        button.setAccessibilityIdentifier("latency-target")
        button.onFirstDraw = { [weak self] in
            guard let self else { return }
            self.benchmark.show(at: DispatchTime.now().uptimeNanoseconds)
            self.scheduleTimeout()
        }
        target = button
        scheduleTimeout()  // Also record a timeout if the target is never drawn.
        board.addSubview(button)
    }

    @objc private func targetClicked() {
        guard let trial = benchmark.current else { return }
        click(slot: trial.slot)
    }

    private func click(slot: Int?) {
        if let sample = benchmark.click(slot: slot, at: DispatchTime.now().uptimeNanoseconds) {
            record(sample)
        }
    }

    private func scheduleTimeout() {
        schedule(afterMs: LatencyBenchmark.timeoutMs) { [weak self] in
            guard let self, let sample = self.benchmark.timeOut() else { return }
            self.record(sample)
        }
    }

    private func schedule(afterMs milliseconds: Int, action: @escaping () -> Void) {
        timer?.cancel()
        let work = DispatchWorkItem(block: action)
        timer = work
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(milliseconds), execute: work)
    }

    private func record(_ sample: LatencyBenchmark.Sample) {
        timer?.cancel()
        target?.removeFromSuperview()
        target = nil
        write(sample)
        if benchmark.samples.count == benchmark.trialCount {
            status.stringValue = "Complete · \(benchmark.summary.hits) hits in \(benchmark.trialCount) trials"
            end()
        } else {
            status.stringValue = sample.outcome == .hit ? "Hit. Start the next trial when ready." : "Timed out. Start the next trial when ready."
            start.title = "Next trial"
            start.isEnabled = true
        }
    }

    func end() {
        guard !summaryWritten else { return }
        timer?.cancel()
        if let sample = benchmark.cancel() { write(sample) }
        write(benchmark.summary)
        summaryWritten = true
    }

    private struct RunInfo: Encodable {
        let event = "start"
        let seed: String
        let plannedTrials: Int
    }

    private func write(_ value: some Encodable) {
        do {
            var line = try JSONEncoder().encode(value)
            line.append(0x0A)
            try FileHandle.standardOutput.write(contentsOf: line)
        } catch {
            FileHandle.standardError.write(Data("FixtureApp: could not write latency record: \(error)\n".utf8))
        }
    }
}

private final class LatencyBoard: NSView {
    var onMiss: (() -> Void)?
    override func mouseDown(with event: NSEvent) { onMiss?() }
}

private final class LatencyTarget: NSButton {
    var onFirstDraw: (() -> Void)?

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        let callback = onFirstDraw
        onFirstDraw = nil
        callback?()
    }
}
