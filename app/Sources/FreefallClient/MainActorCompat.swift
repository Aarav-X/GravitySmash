import Foundation

/// `MainActor.assumeIsolated` needs macOS 14 and Swift 5.9. This does the same
/// for code already on the main thread, and builds with Swift 5.8 on macOS 13.
public func assumeMainActor<T>(_ body: @MainActor () throws -> T) rethrows -> T {
    dispatchPrecondition(condition: .onQueue(.main))
    typealias Plain = () throws -> T
    return try withoutActuallyEscaping(body) { try unsafeBitCast($0, to: Plain.self)() }
}

import AppKit

/// SwiftUI's `AccessibilityNotification.Announcement` needs macOS 14; this is
/// the AppKit call it wraps, which VoiceOver has read since macOS 10.7.
public func announceForAccessibility(_ text: String) {
    NSAccessibility.post(
        element: NSApp.mainWindow ?? NSApp as Any,
        notification: .announcementRequested,
        userInfo: [.announcement: text, .priority: NSAccessibilityPriorityLevel.high.rawValue])
}

/// `name` when this macOS has that SF Symbol, otherwise `fallback` (symbols
/// added in macOS 14 draw as nothing on macOS 13).
public func symbolName(_ name: String, else fallback: String) -> String {
    NSImage(systemSymbolName: name, accessibilityDescription: nil) != nil ? name : fallback
}
