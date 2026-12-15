import CoreGraphics
import Foundation

/// Cheap change detection for screen frames: a dense 256 x 160 luma sample
/// grid per frame (one point every ~5 px of a 1280 px frame); a frame counts
/// as changed when any point moves by more than `threshold`. Returns the
/// changed region in frame pixels. Pure, unit tested.
///
/// The grid used to be 32 x 20 with four points per cell, which missed small
/// changes such as a few typed characters or a label update. ScreenCaptureKit
/// then stops delivering frames for the idle screen, so the brain planned and
/// verified on a frame from before the action until something else moved.
public struct FrameGate {
    public static let cols = 256, rows = 160
    public var threshold: Int
    public private(set) var last: [UInt8]?

    public init(threshold: Int = 6) { self.threshold = threshold }

    /// Sample a luma grid from 32-bit BGRA (or RGBA) pixels.
    public static func grid(bytes: UnsafeRawPointer, width: Int, height: Int, bytesPerRow: Int) -> [UInt8] {
        var out = [UInt8](repeating: 0, count: cols * rows)
        let p = bytes.assumingMemoryBound(to: UInt8.self)
        // Sample at cell centers so a cell's point is not always its first pixel.
        let xs = (0..<cols).map { min(width - 1, ($0 * width + width / 2) / cols) * 4 }
        for r in 0..<rows {
            let row = p + min(height - 1, (r * height + height / 2) / rows) * bytesPerRow
            for c in 0..<cols {
                let o = xs[c]
                out[r * cols + c] = UInt8((Int(row[o]) * 29 + Int(row[o + 1]) * 150 + Int(row[o + 2]) * 77) >> 8)
            }
        }
        return out
    }

    /// Feed a grid; returns nil when unchanged, else the changed rect
    /// `[x, y, w, h]` in a `width` x `height` frame.
    public mutating func feed(_ grid: [UInt8], width: Int, height: Int) -> [Int]? {
        guard let prev = last, prev.count == grid.count else {
            last = grid
            return [0, 0, width, height]
        }
        var minC = Int.max, minR = Int.max, maxC = -1, maxR = -1
        for i in 0..<grid.count where abs(Int(grid[i]) - Int(prev[i])) > threshold {
            let r = i / Self.cols, c = i % Self.cols
            minC = min(minC, c); maxC = max(maxC, c); minR = min(minR, r); maxR = max(maxR, r)
        }
        guard maxC >= 0 else { return nil }
        // Keep the baseline until a change is reported so successive small
        // updates can accumulate instead of disappearing into heartbeats.
        last = grid
        let cw = Double(width) / Double(Self.cols), rh = Double(height) / Double(Self.rows)
        let x = Int(Double(minC) * cw), y = Int(Double(minR) * rh)
        return [x, y, Int(Double(maxC + 1) * cw) - x, Int(Double(maxR + 1) * rh) - y]
    }

    public mutating func reset() { last = nil }
}

/// A sampled change is only useful once its JPEG reaches the frame callback.
/// Keep no failed buffer. Retry with the next complete frame, then wait for
/// another change or the usual heartbeat if the same picture still fails.
struct FrameDeliveryGate {
    private enum Pending { case none, retry, wait }
    private var pending = Pending.none
    private var samples = FrameGate()

    mutating func reset() { self = FrameDeliveryGate() }

    mutating func complete(_ grid: [UInt8], width: Int, height: Int, heartbeatDue: Bool,
                           emit: ([Int]) -> Bool) {
        let change = samples.feed(grid, width: width, height: height)
        guard change != nil || pending == .retry || heartbeatDue else { return }
        // A newer change can be somewhere else. Cover the missed one too.
        let rect = pending == .none ? (change ?? []) : [0, 0, width, height]
        if emit(rect) {
            pending = .none
        } else if !rect.isEmpty {
            pending = change == nil ? .wait : .retry
        }
    }

    /// An idle heartbeat has no fresh samples. After a missed change, mark
    /// it conservatively and start the next complete frame with a fresh grid.
    mutating func idleHeartbeat(width: Int, height: Int, emit: ([Int]) -> Bool) {
        if pending == .none {
            _ = emit([])
        } else if emit([0, 0, width, height]) {
            reset()
        }
    }
}
