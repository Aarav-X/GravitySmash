import Foundation

/// A privacy setting Freefall needs, named by its System Settings pane, in
/// setup's order. Whether each is allowed, and how macOS is asked, live in the
/// app (PermissionGuide.swift); here is only what can be worked out on paper.
public enum PermissionKind: String, CaseIterable, Sendable {
    case accessibility = "Privacy_Accessibility"
    case screen = "Privacy_ScreenCapture"
    case microphone = "Privacy_Microphone"
    case inputMonitoring = "Privacy_ListenEvent"

    /// The pane's plain name, as setup and Settings show it.
    public var name: String {
        switch self {
        case .accessibility: return "Accessibility"
        case .screen: return "Screen Recording"
        case .microphone: return "Microphone"
        case .inputMonitoring: return "Input Monitoring"
        }
    }

    /// Lists that take an app dropped on them and add it switched on. The Microphone
    /// list takes no drops; there the card points at the switch.
    public var takesDrop: Bool { self != .microphone }

    /// Opens System Settings on this list.
    public var settingsURL: String { "x-apple.systempreferences:com.apple.preference.security?\(rawValue)" }

    /// The titles System Settings gives this page (English; older macOS names too).
    public var paneTitles: [String] {
        switch self {
        case .accessibility: return ["Accessibility"]
        case .screen: return ["Screen & System Audio Recording", "Screen Recording"]
        case .microphone: return ["Microphone"]
        case .inputMonitoring: return ["Input Monitoring"]
        }
    }

    /// The permission a System Settings window title names, if any.
    public static func forPaneTitle(_ title: String) -> PermissionKind? {
        let t = title.trimmingCharacters(in: .whitespacesAndNewlines)
        return allCases.first { k in k.paneTitles.contains { $0.caseInsensitiveCompare(t) == .orderedSame } }
    }
}

/// System Settings came forward by itself (macOS's own alert has an Open System
/// Settings button, or the user opened it): which drag card to show, if any.
public enum PermissionWatch {
    /// - granted: whether each permission is allowed now.
    /// - paneTitle: the Settings window's title, when Freefall can read it (it needs
    ///   Accessibility or Screen Recording for that); nil when it cannot.
    /// - showing: a card is up already.
    ///
    /// Nothing when a card is up or everything is allowed. A readable title picks the
    /// card for that page, and only when Freefall still misses it: another page (Wi-Fi,
    /// or a permission already allowed) gets none. Unreadable, the first missing one in
    /// setup's order, and the guide takes Settings to its page so card and list agree.
    public static func card(granted: (PermissionKind) -> Bool, paneTitle: String?, showing: Bool) -> PermissionKind? {
        guard !showing else { return nil }
        let missing = PermissionKind.allCases.filter { !granted($0) }
        guard let first = missing.first else { return nil }
        guard let paneTitle else { return first }
        guard let shown = PermissionKind.forPaneTitle(paneTitle), missing.contains(shown) else { return nil }
        return shown
    }
}
