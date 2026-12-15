import Foundation
import FreefallCore

/// One WebSocket to the brain (`/v1/session`). Text frames are JSON
/// envelopes, binary frames are media. Callbacks arrive on the main queue.
public final class BrainConnection: NSObject, URLSessionWebSocketDelegate {
    public let url: URL
    /// Shared secret sent as `Authorization: Bearer <token>` on the upgrade.
    /// Empty = legacy mode (no header; the brain then only serves loopback).
    public var authToken = ""
    public var onEvent: ((Envelope) -> Void)?
    public var onMedia: ((MediaFrame) -> Void)?
    public var onOpen: (() -> Void)?
    public var onClose: ((String) -> Void)?
    var task: URLSessionWebSocketTask?
    lazy var session = URLSession(configuration: .ephemeral, delegate: self, delegateQueue: nil)
    public private(set) var isOpen = false
    public private(set) var sentFrames = 0
    public private(set) var sentEvents = 0

    public init(url: URL) { self.url = url }

    public init(url: URL, token: String) {
        self.url = url
        self.authToken = token
    }

    /// Loopback hosts only: 127.0.0.1, ::1, localhost (mirrors the brain side).
    static func isLoopbackHost(_ host: String?) -> Bool {
        guard let host = host?.lowercased(), !host.isEmpty else { return false }
        return host == "127.0.0.1" || host == "::1" || host == "localhost"
    }

    public func connect() {
        // Cleartext ws:// may only ever reach this Mac: frames and commands
        // would cross the network unencrypted. wss:// is unaffected.
        if url.scheme?.lowercased() == "ws", !Self.isLoopbackHost(url.host) {
            let why = "refusing cleartext ws:// to a non-loopback host (\(url.host ?? "?")): use wss:// or a loopback brain"
            NSLog("Freefall: %@", why)
            DispatchQueue.main.async { [weak self] in self?.onClose?(why) }
            return
        }
        var request = URLRequest(url: url)
        if !authToken.isEmpty {
            request.setValue("Bearer \(authToken)", forHTTPHeaderField: "Authorization")
        }
        let t = session.webSocketTask(with: request)
        t.maximumMessageSize = 16 << 20
        task = t
        t.resume()
        receive()
    }

    public func close() {
        task?.cancel(with: .normalClosure, reason: nil)
        isOpen = false
        // Free the session (and with it this delegate) instead of leaving it
        // alive until the whole connection object is released. A closed
        // connection is never reconnected: each attempt builds a new
        // ClientSession/BrainConnection (AppState.openSession), and
        // ClientSession.start() connects exactly once, so nothing can call
        // connect() on this invalidated session. Accessing the lazy session
        // here is harmless even if connect() never ran.
        session.invalidateAndCancel()
    }

    public func send(_ env: Envelope) {
        guard let text = try? env.encoded() else { return }
        sentEvents += 1
        task?.send(.string(text)) { [weak self] err in
            if let err { self?.closed("send failed: \(err.localizedDescription)") }
        }
    }

    public func send(media: MediaFrame) {
        sentFrames += 1
        task?.send(.data(media.encoded())) { [weak self] err in
            if let err { self?.closed("send failed: \(err.localizedDescription)") }
        }
    }

    func receive() {
        task?.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .failure(let e):
                self.closed(e.localizedDescription)
            case .success(let msg):
                if case .string(let s) = msg, let env = try? Envelope.decode(s) {
                    DispatchQueue.main.async { self.onEvent?(env) }
                } else if case .data(let d) = msg, let m = try? MediaFrame.decode(d) {
                    DispatchQueue.main.async { self.onMedia?(m) }
                }
                self.receive()
            }
        }
    }

    func closed(_ why: String) {
        guard isOpen || task != nil else { return }
        isOpen = false
        task = nil
        DispatchQueue.main.async { self.onClose?(why) }
    }

    public func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask, didOpenWithProtocol protocol: String?) {
        isOpen = true
        DispatchQueue.main.async { self.onOpen?() }
    }

    public func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask,
                           didCloseWith closeCode: URLSessionWebSocketTask.CloseCode, reason: Data?)
    {
        let r = reason.map { String(decoding: $0, as: UTF8.self) } ?? ""
        closed("closed (\(closeCode.rawValue))\(r.isEmpty ? "" : ": " + r)")
    }
}
