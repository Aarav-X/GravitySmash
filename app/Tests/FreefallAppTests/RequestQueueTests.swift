import CoreGraphics
import Testing
@testable import FreefallApp

@Suite struct RequestQueueTests {
    @Test func eachRequestKeepsItsOwnPointer() {
        var q = RequestQueue()
        q.add("scroll down")  // typed, queued first
        q.add("click here", pointer: CGPoint(x: 640, y: 416))  // spoken
        q.add("open notes")  // typed, queued after the spoken one
        #expect(q.drain() == [
            .init(text: "scroll down", pointer: nil),
            .init(text: "click here", pointer: CGPoint(x: 640, y: 416)),
            .init(text: "open notes", pointer: nil),
        ])
    }

    @Test func twoSpokenRequestsKeepTheirOwnPointers() {
        var q = RequestQueue()
        q.add("click", pointer: CGPoint(x: 1, y: 2))
        q.add("click", pointer: CGPoint(x: 3, y: 4))
        #expect(q.drain().map(\.pointer) == [CGPoint(x: 1, y: 2), CGPoint(x: 3, y: 4)])
    }

    @Test func drainingEmptiesTheQueueSoNothingIsSentTwice() {
        var q = RequestQueue()
        q.add("a", pointer: CGPoint(x: 1, y: 1))
        #expect(!q.isEmpty)
        _ = q.drain()
        #expect(q.isEmpty)
        #expect(q.drain().isEmpty)
    }

    @Test func stopDropsEverythingIncludingPointers() {
        var q = RequestQueue()
        q.add("click", pointer: CGPoint(x: 1, y: 1))
        q.removeAll()
        #expect(q.isEmpty)
    }

    @Test func demoTextsHaveNoPointer() {
        var q = RequestQueue(texts: ["scroll down"])
        #expect(q.drain() == [.init(text: "scroll down", pointer: nil)])
    }
}
