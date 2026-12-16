import AppKit
import SwiftUI
import Testing
@testable import FreefallApp

/// Lay out the real SwiftUI view in an off-screen window. A tall task must
/// scroll inside the available space and leave the footer on screen.
@MainActor
@Test func popoverGrowsToFitThenScrollsAndShrinks() async throws {
    _ = NSApplication.shared
    let state = AppState(store: UserDefaults(suiteName: "ai.freefall.popover-tests")!)
    state.keyIsSaved = { _ in true }
    state.chatgptSignIn = .missing
    state.status = .connected
    state.tasks = []  // AppState loads history independently of the settings suite.
    let limit: CGFloat = 600
    let host = PopoverView(state: state, maximumHeight: limit).makePopoverController()
    // AppKit positions the popover before the first window layout.
    #expect(host.preferredContentSize.width == 360)
    #expect(host.view.frame.width == 360)
    let window = NSWindow(contentViewController: host)
    defer { window.orderOut(nil) }

    func scrollView(in view: NSView) -> NSScrollView? {
        if let scroll = view as? NSScrollView { return scroll }
        for child in view.subviews {
            if let scroll = scrollView(in: child) { return scroll }
        }
        return nil
    }

    // SwiftUI sends the measured activity height on a later layout pass.
    func layout(overflow: Bool) async throws -> CGSize {
        for _ in 0..<100 {
            host.view.layoutSubtreeIfNeeded()
            let size = host.sizeThatFits(in: CGSize(width: 360, height: limit))
            if let scroll = scrollView(in: host.view), let doc = scroll.documentView,
               scroll.contentSize.height > 0, doc.frame.height >= scroll.contentSize.height,
               (doc.frame.height > scroll.contentSize.height) == overflow,
               (size.height == limit) == overflow {
                return size
            }
            try await Task.sleep(for: .milliseconds(10))
        }
        Issue.record("Popover did not settle with overflow = \(overflow)")
        return host.sizeThatFits(in: CGSize(width: 360, height: limit))
    }

    let idle = try await layout(overflow: false)
    #expect(idle.width == 360)
    #expect(idle.height < limit)
    var task = TaskRecord(id: "1", title: "Test", state: "active", started: Date(), mode: "background")
    task.steps = (1...28).map { Step(id: String($0), line: "test", text: "Step \($0)", status: .done) }
    state.tasks = [task]
    let tall = try await layout(overflow: true)
    #expect(tall.height == limit)
    let scroll = try #require(scrollView(in: host.view))
    let document = try #require(scroll.documentView)
    document.scrollToVisible(CGRect(x: 0, y: document.frame.maxY - 1, width: 1, height: 1))
    #expect(scroll.documentVisibleRect.maxY >= document.frame.maxY - 1)
    state.tasks = []
    let restored = try await layout(overflow: false)
    #expect(restored == idle)
}
