import Foundation
import Testing
@testable import FreefallClient
import FreefallCore

/// Real sessions, suspended tasks. No socket is resumed.
@MainActor
@Suite struct BrainConnectionLifecycleTests {
    private let url = URL(string: "ws://127.0.0.1:1/v1/session")!

    private func drainCallbacks() async {
        await withCheckedContinuation { done in DispatchQueue.main.async { done.resume() } }
    }

    private func waitUntil(_ condition: () -> Bool) async throws {
        for _ in 0..<200 {
            if condition() { return }
            try await Task.sleep(for: .milliseconds(10))
        }
    }

    @Test func closeBeforeConnectDoesNotCreateSession() {
        let connection = BrainConnection(url: url)
        connection.close()
        connection.close()
        #expect(connection.session == nil)
        #expect(connection.task == nil)
        #expect(!connection.isOpen)
    }

    @Test func explicitCloseReleasesDelegate() async throws {
        weak var delegate: BrainConnection?
        // Keep both objects alive to verify that invalidation releases the delegate.
        let session: URLSession
        let task: URLSessionWebSocketTask
        do {
            let connection = BrainConnection(url: url)
            delegate = connection
            task = try #require(connection.prepareTask())
            session = try #require(connection.session)
            #expect(session.delegate === connection)
            connection.urlSession(session, webSocketTask: task, didOpenWithProtocol: nil)
            await drainCallbacks()
            #expect(connection.isOpen)
            connection.close()
            connection.close()
            #expect(connection.task == nil)
            #expect(connection.session == nil)
            #expect(!connection.isOpen)
        }
        try await waitUntil { task.state == .completed && delegate == nil }
        #expect(task.state == .completed)
        #expect((task.error as? URLError)?.code == .cancelled)
        #expect(session.delegate == nil)
        #expect(delegate == nil)
    }

    @Test func failedReceiveBeforeOpenInvalidatesSession() async throws {
        let connection = BrainConnection(url: url)
        defer { connection.close() }
        var reasons: [String] = []
        connection.onClose = { reasons.append($0) }
        let task = try #require(connection.prepareTask())
        let session = try #require(connection.session)
        let error = URLError(.networkConnectionLost)
        connection.received(.failure(error), on: task)
        await drainCallbacks()
        try await waitUntil { session.delegate == nil }
        #expect(session.delegate == nil)
        #expect(reasons == [error.localizedDescription])
        #expect(connection.task == nil)
        #expect(connection.session == nil)
        #expect(!connection.isOpen)
    }

    @Test func remoteCloseNotifiesOnceAndInvalidatesSession() async throws {
        let connection = BrainConnection(url: url)
        defer { connection.close() }
        var reasons: [String] = []
        connection.onClose = { reasons.append($0) }
        let task = try #require(connection.prepareTask())
        let session = try #require(connection.session)
        connection.urlSession(session, webSocketTask: task, didOpenWithProtocol: nil)
        connection.urlSession(session, webSocketTask: task, didCloseWith: .goingAway, reason: Data("bye".utf8))
        connection.urlSession(session, webSocketTask: task, didCloseWith: .normalClosure, reason: nil)
        await drainCallbacks()
        #expect(reasons == ["closed (1001): bye"])
        #expect(connection.task == nil)
        #expect(connection.session == nil)
        #expect(!connection.isOpen)
        try await waitUntil { session.delegate == nil }
        #expect(session.delegate == nil)
    }

    @Test func queuedAndLateCallbacksCannotAffectReplacement() async throws {
        let connection = BrainConnection(url: url)
        defer { connection.close() }
        var opens = 0
        var closes = 0
        connection.onOpen = { opens += 1 }
        connection.onClose = { _ in closes += 1 }
        connection.onEvent = { _ in Issue.record("Delivered an event from a closed task") }
        connection.onMedia = { _ in Issue.record("Delivered media from a closed task") }
        let old = try #require(connection.prepareTask())
        let session = try #require(connection.session)
        connection.urlSession(session, webSocketTask: old, didOpenWithProtocol: nil)
        let event = try Envelope(type: EventType.say, ts: 0, data: [:]).encoded()
        let media = MediaFrame(kind: .voice, ts: 0, seq: 1, payload: Data()).encoded()
        connection.received(.success(.string(event)), on: old)
        connection.received(.success(.data(media)), on: old)
        connection.received(.failure(URLError(.cancelled)), on: old)
        connection.close()
        let current = try #require(connection.prepareTask())
        let replacement = try #require(connection.session)
        connection.urlSession(session, webSocketTask: old, didCloseWith: .goingAway, reason: nil)
        await drainCallbacks()
        #expect(opens == 0 && closes == 0)
        #expect(!connection.isOpen)
        #expect(connection.task === current)
        #expect(replacement !== session)
        connection.urlSession(replacement, webSocketTask: current, didOpenWithProtocol: nil)
        await drainCallbacks()
        #expect(opens == 1 && connection.isOpen)
        try await waitUntil { session.delegate == nil }
        #expect(session.delegate == nil)
    }
}
