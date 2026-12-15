import CoreGraphics
import Foundation

/// Requests waiting for the brain to connect. A spoken request keeps its own pointer (where the
/// pointer was when the talk keys were released), so an instant "click" lands there; typed text has none.
/// Each item carries its own pointer: one shared slot would hand a spoken pointer to a typed request
/// queued before it, or erase it for one queued after.
struct RequestQueue {
    struct Item: Equatable {
        var text: String
        var pointer: CGPoint?
    }

    private var items: [Item] = []

    init() {}
    init(texts: [String]) { items = texts.map { Item(text: $0, pointer: nil) } }

    var isEmpty: Bool { items.isEmpty }

    mutating func add(_ text: String, pointer: CGPoint? = nil) { items.append(Item(text: text, pointer: pointer)) }

    /// Everything queued, in order, and the queue is empty afterwards.
    mutating func drain() -> [Item] {
        defer { items.removeAll() }
        return items
    }

    mutating func removeAll() { items.removeAll() }
}
