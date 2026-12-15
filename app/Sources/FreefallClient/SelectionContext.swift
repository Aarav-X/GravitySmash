import AppKit
import ApplicationServices
import FreefallCore

/// The app a selected-text request can come from.
public struct SelectionSource: Equatable, Sendable {
    public var pid: pid_t
    public var name: String
    public var bundleID: String?

    public init(pid: pid_t, name: String, bundleID: String? = nil) {
        self.pid = pid
        self.name = name
        self.bundleID = bundleID
    }

    public init(_ app: NSRunningApplication) {
        self.init(pid: app.processIdentifier, name: app.localizedName ?? "", bundleID: app.bundleIdentifier)
    }
}

/// The focused-field facts selection capture needs. `selectedText` is a
/// closure so tests can prove a secure field is rejected before it is called.
public struct FocusedField {
    public var role: String
    public var subrole: String
    public var selectedText: () -> String?

    public init(role: String, subrole: String, selectedText: @escaping () -> String?) {
        self.role = role
        self.subrole = subrole
        self.selectedText = selectedText
    }
}

/// Reads the selected text of another app's focused field for one request.
/// Never uses the clipboard, never reads a secure field, and never reads
/// Freefall's own field.
public enum SelectionReader {
    /// Wire and UI cap: selected text is trimmed and cut to this many characters.
    public static let maxCharacters = 4000
    /// The protocol caps the app name too; the wire counts Unicode scalars.
    public static let maxAppCharacters = 256

    /// Trims surrounding whitespace and caps the text. `trimmed` is true only
    /// when the text had to be cut to fit the cap.
    public static func shape(_ raw: String, limit: Int = maxCharacters) -> (text: String, trimmed: Bool)? {
        let cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty, limit > 0 else { return nil }
        var text = cleaned
        var capped = false
        if text.count > limit {
            text = String(text.prefix(limit))
            capped = true
        }
        // The wire schema caps Unicode scalars. Keep grapheme clusters whole
        // while making sure the encoded string never exceeds the same cap.
        while text.unicodeScalars.count > limit {
            text.removeLast()
            capped = true
        }
        guard !text.isEmpty else { return nil }
        return (text, capped)
    }

    /// Builds a selection from one field snapshot. A secure field is rejected
    /// from its role and subrole before `selectedText` is ever called.
    public static func selection(role: String, subrole: String, selectedText: () -> String?, app: String?) -> Selection? {
        if AXSearch.isSecure(role: role, subrole: subrole) { return nil }
        guard let raw = selectedText(), let shaped = shape(raw) else { return nil }
        let name = app?.trimmingCharacters(in: .whitespacesAndNewlines)
        var appName = name.flatMap { $0.isEmpty ? nil : String($0.prefix(maxAppCharacters)) }
        if var current = appName {
            while current.unicodeScalars.count > maxAppCharacters {
                current.removeLast()
            }
            appName = current.isEmpty ? nil : current
        }
        return Selection(text: shaped.text, app: appName, trimmed: shaped.trimmed ? true : nil)
    }

    /// Does this running app match the session's target app (pid, bundle id
    /// or localized name, case-insensitive)?
    public static func matches(_ app: SelectionSource, target: String, targetPID: pid_t? = nil) -> Bool {
        if let targetPID, app.pid == targetPID { return true }
        let t = target.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !t.isEmpty else { return false }
        if let pid = pid_t(t), app.pid == pid { return true }
        if let bundle = app.bundleID?.lowercased(), bundle == t { return true }
        return app.name.lowercased() == t
    }

    /// Which app to read from, per mode. Private mode (a target app is set)
    /// reads only that target, and only when it is the relevant app: in front
    /// now, or the app that was in front before Freefall took focus. Normal
    /// mode reads the frontmost external app, falling back to the last one
    /// when Freefall itself is in front. Freefall is never a source.
    public static func source(targetApp: String?, targetPID: pid_t? = nil,
                              frontmost: SelectionSource?, lastExternal: SelectionSource?,
                              ownPID: pid_t) -> SelectionSource? {
        let front = frontmost.flatMap { $0.pid == ownPID ? nil : $0 }
        let external = lastExternal.flatMap { $0.pid == ownPID ? nil : $0 }
        let target = targetApp?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if !target.isEmpty {
            let candidate = front ?? ((frontmost == nil || frontmost?.pid == ownPID) ? external : nil)
            guard let candidate, matches(candidate, target: target, targetPID: targetPID) else { return nil }
            return candidate
        }
        return front ?? external
    }

    /// AX-backed focused field of one app's process. Role and subrole are read
    /// first; selectedText is not touched for a secure field.
    public static func focusedField(pid: pid_t) -> FocusedField? {
        let app = AXNode.application(pid: pid)
        guard let node = app.focused else { return nil }
        let role = node.role
        let subrole = node.subrole
        return FocusedField(role: role, subrole: subrole) {
            guard !AXSearch.isSecure(role: role, subrole: subrole) else { return nil }
            return node.selectedText
        }
    }

    /// Live capture path. `focused` is injectable so offline tests need no
    /// accessibility permission or real AX elements.
    public static func capture(targetApp: String?, targetPID: pid_t? = nil,
                               frontmost: SelectionSource?, lastExternal: SelectionSource?,
                               ownPID: pid_t = ProcessInfo.processInfo.processIdentifier,
                               focused: ((pid_t) -> FocusedField?)? = nil) -> Selection? {
        guard let app = source(targetApp: targetApp, targetPID: targetPID, frontmost: frontmost,
                               lastExternal: lastExternal, ownPID: ownPID) else { return nil }
        let read = focused ?? { SelectionReader.focusedField(pid: $0) }
        guard let field = read(app.pid) else { return nil }
        return selection(role: field.role, subrole: field.subrole, selectedText: field.selectedText, app: app.name)
    }

}

/// What the popover chip shows for a selection: app name, a short single-line
/// preview, and whether the text was capped.
public struct SelectionChipModel: Equatable, Sendable {
    public let appLabel: String
    public let preview: String
    public let trimmed: Bool

    public init?(_ selection: Selection, previewLimit: Int = 36) {
        let flat = selection.text.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
        guard !flat.isEmpty else { return nil }
        let app = (selection.app ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        self.appLabel = app.isEmpty ? "Selected text" : app
        if previewLimit > 0, flat.count > previewLimit {
            self.preview = String(flat.prefix(previewLimit)).trimmingCharacters(in: .whitespaces) + "..."
        } else {
            self.preview = flat
        }
        self.trimmed = selection.trimmed == true
    }
}

/// Remembers the last app other than Freefall that was frontmost, so a
/// selection can still be read after Freefall's popover or shortcut takes focus.
public final class SelectionSourceTracker {
    public private(set) var lastExternal: SelectionSource?
    private let ownPID: pid_t
    private var observer: NSObjectProtocol?

    public init(ownPID: pid_t = ProcessInfo.processInfo.processIdentifier) {
        self.ownPID = ownPID
        remember(Apps.frontmost)
        observer = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
        ) { [weak self] note in
            let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            self?.remember(app)
        }
    }

    deinit {
        if let observer { NSWorkspace.shared.notificationCenter.removeObserver(observer) }
    }

    /// Records a frontmost app when it is not Freefall.
    public func remember(_ app: NSRunningApplication?) {
        guard let app, app.processIdentifier != ownPID else { return }
        lastExternal = SelectionSource(app)
    }

    /// The frontmost app now, when it is not Freefall.
    public func frontmost() -> SelectionSource? {
        guard let app = Apps.frontmost, app.processIdentifier != ownPID else { return nil }
        return SelectionSource(app)
    }

    /// Records the current frontmost app and returns the last external one.
    @discardableResult
    public func refresh() -> SelectionSource? {
        remember(Apps.frontmost)
        return lastExternal
    }
}
