import FreefallCore
import Testing
@testable import FreefallApp

/// A request waiting for the brain keeps the selection captured when it was
/// asked, in order, so a reconnect cannot attach one request's text to another.
@Test func pendingRequestsKeepOrderAndPairTheirSelection() {
    var queue: [PendingText] = []
    let first = Selection(text: "first selection", app: "Safari")
    queue.append(PendingText(text: "first", selection: first))
    queue.append(PendingText(text: "second"))
    queue.append(PendingText(text: "third", replay: true, selection: Selection(text: "third selection")))

    #expect(queue.map(\.text) == ["first", "second", "third"])
    let taken = queue
    queue.removeAll()
    #expect(taken[0].selection == first)
    #expect(taken[1].selection == nil)
    #expect(taken[2].selection?.text == "third selection")
    #expect(taken[2].replay == true)
    #expect(taken[0].replay == false)
    #expect(queue.isEmpty)
}
