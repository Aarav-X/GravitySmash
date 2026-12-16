import Foundation
import FreefallCore

/// One WebSocket to the brain (`/v1/session`). Text frames are JSON
/// envelopes, binary frames are media. Callbacks arrive on the main queue.
public final class BrainConnection: NSObject, URLSessionWebSocketDelegate {
    public let url: URL
    public var onEvent: ((Envelope) -> Void)?
    public var onMedia: ((MediaFrame) -> Void)?
    public var onOpen: (() -> Void)?
    public var onClose: ((String) -> Void)?
    // Audio sends and URLSession completions can run off the main queue.
    private let lock = NSLock()
    private var active: (session: URLSession, task: URLSessionWebSocketTask, isOpen: Bool)?
    var task: URLSessionWebSocketTask? { lock.withLock { active?.task } }
    var session: URLSession? { lock.withLock { active?.session } }
    public var isOpen: Bool { lock.withLock { active?.isOpen == true } }
    public private(set) var sentFrames = 0
    public private(set) var sentEvents = 0

    public init(url: URL) { self.url = url }

    public func connect() {
        guard let t = prepareTask() else { return }
        t.resume()
        receive(on: t)
    }

    func prepareTask() -> URLSessionWebSocketTask? {
        lock.lock()
        defer { lock.unlock() }
        guard active == nil else { return nil }
        let session = URLSession(configuration: .ephemeral, delegate: self, delegateQueue: nil)
        let t = session.webSocketTask(with: url)
        t.maximumMessageSize = 16 << 20
        active = (session, t, false)
        return t
    }

    public func close() {
        tearDown()
    }

    @discardableResult
    private func tearDown(expected: URLSessionWebSocketTask? = nil) -> Bool {
        lock.lock()
        guard let current = active, expected == nil || expected === current.task else {
            lock.unlock()
            return false
        }
        active = nil
        lock.unlock()

        if expected == nil { current.task.cancel(with: .normalClosure, reason: nil) }
        // URLSession retains its delegate until invalidated, even after task cancellation.
        current.session.invalidateAndCancel()
        return true
    }

    /// Tests read outgoing events here (no socket needed).
    var sentTap: ((Envelope) -> Void)?

    public func send(_ env: Envelope) {
        guard let text = try? env.encoded() else { return }
        sentEvents += 1
        sentTap?(env)
        guard let task else { return }
        sendMessage(.string(text), on: task)
    }

    public func send(media: MediaFrame) {
        sentFrames += 1
        guard let task else { return }
        sendMessage(.data(media.encoded()), on: task)
    }

    private func sendMessage(_ message: URLSessionWebSocketTask.Message, on socket: URLSessionWebSocketTask) {
        socket.send(message) { [weak self, weak socket] err in
            if let err, let socket { self?.closed(socket, "send failed: \(err.localizedDescription)") }
        }
    }

    private func receive(on socket: URLSessionWebSocketTask) {
        socket.receive { [weak self, weak socket] result in
            if let socket { self?.received(result, on: socket) }
        }
    }

    func received(_ result: Result<URLSessionWebSocketTask.Message, Error>, on socket: URLSessionWebSocketTask) {
        guard task === socket else { return }
        switch result {
        case .failure(let error):
            closed(socket, error.localizedDescription)
        case .success(let msg):
            if case .string(let s) = msg, let env = try? Envelope.decode(s) {
                DispatchQueue.main.async { [weak self] in
                    guard let self, self.task === socket else { return }
                    self.onEvent?(env)
                }
            } else if case .data(let d) = msg, let m = try? MediaFrame.decode(d) {
                DispatchQueue.main.async { [weak self] in
                    guard let self, self.task === socket else { return }
                    self.onMedia?(m)
                }
            }
            receive(on: socket)
        }
    }

    private func closed(_ socket: URLSessionWebSocketTask, _ why: String) {
        DispatchQueue.main.async { [weak self] in
            guard let self, self.tearDown(expected: socket) else { return }
            self.onClose?(why)
        }
    }

    public func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask, didOpenWithProtocol protocol: String?) {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            let opened = self.lock.withLock {
                guard self.active?.task === webSocketTask else { return false }
                self.active?.isOpen = true
                return true
            }
            if opened { self.onOpen?() }
        }
    }

    public func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask,
                           didCloseWith closeCode: URLSessionWebSocketTask.CloseCode, reason: Data?)
    {
        let r = reason.map { String(decoding: $0, as: UTF8.self) } ?? ""
        closed(webSocketTask, "closed (\(closeCode.rawValue))\(r.isEmpty ? "" : ": " + r)")
    }
}
