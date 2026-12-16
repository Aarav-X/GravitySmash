import Foundation

/// The file is a complete snapshot. While a write is in flight, only the
/// newest pending snapshot needs to be encoded. Never wait for disk on a
/// task update, and never let an older write overtake a newer one.
final class HistoryWriter {
    private let queue = DispatchQueue(label: "ai.freefall.history", qos: .utility)
    private let lock = NSLock()
    private var pending: (tasks: [TaskRecord], session: String?)?
    private let write: (Data) throws -> Void

    init(write: @escaping (Data) throws -> Void) {
        self.write = write
    }

    func save(_ tasks: [TaskRecord], session: String?) {
        lock.withLock {
            if pending == nil { queue.async { self.writePending() } }
            // Keep the session that owns the active and queued runs in this snapshot.
            pending = (tasks, session)
        }
    }

    private func writePending() {
        let snapshot = lock.withLock {
            defer { pending = nil }
            return pending
        }
        guard let snapshot else { return }
        let retained = TaskBook.retainingHistory(snapshot.tasks, session: snapshot.session)
        try? write(JSONEncoder().encode(retained))
    }

    /// Called before a reload or a normal quit. The worker never needs the main queue.
    func flush() { queue.sync {} }
}
