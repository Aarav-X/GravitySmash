import Foundation

/// The user's "Never touch" list: sensitive apps that are blacked out in every
/// outgoing frame, kept out of element tables and AX answers, and refused by
/// input execution and `open`. Pure, so matching and fail-closed masking are
/// testable without any real app or window.
public enum NeverTouchApps {
    /// A curated suggestion shown in Settings; the user opts in per app.
    public struct Suggestion: Equatable, Hashable, Sendable {
        public var bundleID: String
        public var name: String
        public init(bundleID: String, name: String) {
            self.bundleID = bundleID
            self.name = name
        }
    }

    public static let suggestions: [Suggestion] = [
        Suggestion(bundleID: "com.1password.1password", name: "1Password"),
        Suggestion(bundleID: "com.agilebits.onepassword7", name: "1Password 7"),
        Suggestion(bundleID: "com.bitwarden.desktop", name: "Bitwarden"),
        Suggestion(bundleID: "org.keepassxc.keepassxc", name: "KeePassXC"),
        Suggestion(bundleID: "com.apple.Passwords", name: "Passwords"),
        Suggestion(bundleID: "com.apple.keychainaccess", name: "Keychain Access"),
    ]

    /// Bundle ids are matched case-insensitively after trimming whitespace.
    public static func normalize(_ bundleID: String) -> String {
        bundleID.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    public static func normalized(_ ids: Set<String>) -> Set<String> {
        Set(ids.map(normalize).filter { !$0.isEmpty })
    }

    public static func normalized(_ ids: [String]) -> Set<String> {
        Set(ids.map(normalize).filter { !$0.isEmpty })
    }

    public static func isActive(_ ids: Set<String>) -> Bool {
        !normalized(ids).isEmpty
    }

    public static func isActive(_ ids: [String]) -> Bool {
        !normalized(ids).isEmpty
    }

    /// True when a bundle id is in the list (both sides normalized), or is a
    /// helper/extension/launcher of a listed app: `id.` or `id-` followed by
    /// more characters (e.g. `com.agilebits.onepassword7-helper`). The
    /// delimiter prevents unrelated apps whose id merely starts with the
    /// listed id (such as `com.agilebits.onepassword70`) from matching.
    public static func matches(bundleID: String?, ids: Set<String>) -> Bool {
        guard let raw = bundleID else { return false }
        let id = normalize(raw)
        guard !id.isEmpty else { return false }
        return normalized(ids).contains { listed in
            id == listed || id.hasPrefix(listed + ".") || id.hasPrefix(listed + "-")
        }
    }

    public static func matches(bundleID: String?, ids: [String]) -> Bool {
        matches(bundleID: bundleID, ids: Set(ids))
    }

    /// True when a spoken/typed app name equals a suggested app whose bundle
    /// id is in the list (e.g. "Passwords" for `com.apple.Passwords`).
    public static func matchesAppName(_ name: String, ids: Set<String>) -> Bool {
        let n = normalize(name)
        guard !n.isEmpty else { return false }
        return suggestions.contains { normalize($0.name) == n && matches(bundleID: $0.bundleID, ids: ids) }
    }

    /// True when an app may not be listed or read: matching bundle id, or an
    /// unidentifiable app (nil/empty bundle id) while the list is active.
    public static func blocksApp(bundleID: String?, ids: Set<String>) -> Bool {
        let active = normalized(ids)
        guard !active.isEmpty else { return false }
        guard let raw = bundleID else { return true }
        let id = normalize(raw)
        return id.isEmpty || matches(bundleID: id, ids: active)
    }

    public static func blocksApp(bundleID: String?, ids: [String]) -> Bool {
        blocksApp(bundleID: bundleID, ids: Set(ids))
    }

    /// True when a target app (by its configured name/bundle id or its
    /// resolved bundle id) is in the list, including helpers matched by prefix.
    public static func blocksTarget(targetApp: String?, bundleID: String?, ids: Set<String>) -> Bool {
        let active = normalized(ids)
        guard !active.isEmpty else { return false }
        if let targetApp {
            let n = normalize(targetApp)
            if matches(bundleID: n, ids: active) { return true }
            if let s = suggestions.first(where: { normalize($0.name) == n }), matches(bundleID: s.bundleID, ids: active) {
                return true
            }
        }
        guard let bundleID else { return false }
        return matches(bundleID: bundleID, ids: active)
    }

    public static func blocksTarget(targetApp: String?, bundleID: String?, ids: [String]) -> Bool {
        blocksTarget(targetApp: targetApp, bundleID: bundleID, ids: Set(ids))
    }

    public static func suggestionName(for bundleID: String) -> String? {
        suggestions.first { matches(bundleID: bundleID, ids: [$0.bundleID]) }?.name
    }
}

/// The capture setting. `screen` (the default) streams the whole display the
/// user works on, every window, like other screen agents. `app` is Private
/// mode: only the target app's windows, fail-closed, masked, first frame
/// checked; without a target app nothing is captured.
public enum CaptureMode: String, Codable, CaseIterable, Sendable {
    case screen
    case app

    public static let defaultMode: CaptureMode = .screen

    /// `freefall-client connect --capture`: an explicit value wins. Without one, naming a
    /// target app keeps its old meaning (capture only that app), so older
    /// scripts never start streaming the whole screen; otherwise `screen`.
    public static func resolve(_ raw: String?, targetApp: String?) -> CaptureMode? {
        if let raw { return CaptureMode(rawValue: raw) }
        return targetApp == nil ? defaultMode : .app
    }

    /// Frames are masked to the target's windows, cropped, and bound to its
    /// process instance (Private mode only).
    public func guardsFrames(targetApp: String?) -> Bool { self == .app && targetApp != nil }

    /// Drive mode refuses clicks that would land on another app's window
    /// (Private mode only; on the whole screen the agent may act anywhere).
    public func restrictsClicks(targetApp: String?) -> Bool { self == .app && targetApp != nil }
}

/// What the screen capturer may show the brain. Pure, so the privacy rule is
/// testable: in Private mode the rest of the display is never captured.
public enum CaptureSource: String, Equatable, Sendable {
    /// Whole display (minus Freefall's own windows).
    case display
    /// Only the target app's windows, at their screen positions.
    case targetApp = "target-app"
    /// Capture nothing.
    case refuse

    public static func choose(mode: CaptureMode, targetApp: String?, appCapturable: Bool,
                              targetBundleID: String? = nil, neverTouch: Set<String> = []) -> CaptureSource {
        switch mode {
        case .screen:
            return .display
        case .app:
            // Fail closed: no app named, none on screen, or the target itself
            // is on the Never touch list means no frames.
            guard targetApp != nil, appCapturable else { return .refuse }
            guard !NeverTouchApps.blocksTarget(targetApp: targetApp, bundleID: targetBundleID, ids: neverTouch) else {
                return .refuse
            }
            return .targetApp
        }
    }

    /// One window as ScreenCaptureKit or CGWindowList lists it. Position is in
    /// Quartz global points; `bundleID` is nil when the owner is unknown, and
    /// `owner` is kCGWindowOwnerName when known (e.g. "Window Server").
    public struct Window: Equatable, Sendable {
        public var pid: Int32
        public var onScreen: Bool
        public var layer: Int
        public var x: Double
        public var y: Double
        public var w: Double
        public var h: Double
        public var bundleID: String?
        public var owner: String?

        public init(pid: Int32, onScreen: Bool, layer: Int, x: Double = 0, y: Double = 0, w: Double = 0, h: Double = 0,
                    bundleID: String? = nil, owner: String? = nil)
        {
            self.pid = pid
            self.onScreen = onScreen
            self.layer = layer
            self.x = x
            self.y = y
            self.w = w
            self.h = h
            self.bundleID = bundleID
            self.owner = owner
        }
    }

    /// The target is capturable only when the exact process (by pid, so a
    /// second instance of the same app does not count) has a normal window on
    /// screen. Off-screen windows would capture as black at best.
    public static func capturable(pid: Int32, windows: [Window]) -> Bool {
        windows.contains { $0.pid == pid && $0.onScreen && $0.layer == 0 }
    }

    /// The crop around the target's windows (the same windows the mask
    /// keeps): their bounding box grown by `pad` points, rounded outward and
    /// clipped to the display. Nil without a window on this display. The
    /// result is a display-like geometry, so `Mapping` maps it unchanged.
    public static func cropRegion(windows: [(x: Double, y: Double, w: Double, h: Double)], display d: DisplayGeometry,
                                  pad: Double = 8) -> DisplayGeometry? {
        var x0 = Double.infinity, y0 = Double.infinity, x1 = -Double.infinity, y1 = -Double.infinity
        for r in windows where r.w >= 8 && r.h >= 8 {
            x0 = min(x0, r.x); y0 = min(y0, r.y); x1 = max(x1, r.x + r.w); y1 = max(y1, r.y + r.h)
        }
        guard x1 > x0, y1 > y0 else { return nil }
        let cx0 = max(d.x, (x0 - pad).rounded(.down)), cy0 = max(d.y, (y0 - pad).rounded(.down))
        let cx1 = min(d.x + d.widthPt, (x1 + pad).rounded(.up)), cy1 = min(d.y + d.heightPt, (y1 + pad).rounded(.up))
        guard cx1 - cx0 >= 16, cy1 - cy0 >= 16 else { return nil }
        return DisplayGeometry(id: d.id, x: cx0, y: cy0, widthPt: cx1 - cx0, heightPt: cy1 - cy0, scale: d.scale)
    }

    /// Frame-pixel rectangles [x, y, w, h] of the target's windows (Quartz
    /// global points), clipped to the frame. Everything outside them is
    /// blacked out before a frame leaves the client, whatever the capture
    /// filter returned. Windows on other displays are dropped.
    public static func maskRects(windows: [(x: Double, y: Double, w: Double, h: Double)], mapping m: Mapping) -> [[Int]] {
        let d = m.display
        var out: [[Int]] = []
        for r in windows {
            let x0 = max(r.x, d.x), y0 = max(r.y, d.y)
            let x1 = min(r.x + r.w, d.x + d.widthPt), y1 = min(r.y + r.h, d.y + d.heightPt)
            guard x1 > x0, y1 > y0 else { continue }
            let sx = Double(m.shotW) / d.widthPt, sy = Double(m.shotH) / d.heightPt
            let px = Int(((x0 - d.x) * sx).rounded(.down)), py = Int(((y0 - d.y) * sy).rounded(.down))
            let pw = min(m.shotW - px, Int(((x1 - x0) * sx).rounded(.up)))
            let ph = min(m.shotH - py, Int(((y1 - y0) * sy).rounded(.up)))
            if pw > 0, ph > 0 { out.append([px, py, pw, ph]) }
        }
        return out
    }

    /// Frame-pixel rectangles [x, y, w, h] to paint solid black before JPEG
    /// encoding: every on-screen window of a never-touch app (including
    /// helper bundles matched by prefix), and (while the list is active)
    /// every on-screen normal app window whose owning app cannot be
    /// identified, fail closed. macOS's own system chrome — the menu bar and
    /// other non-normal layers, and Window Server windows — is not blacked
    /// out just because it has no app bundle id. Whole-screen mode only;
    /// Private mode already masks everything outside the target app and
    /// capture refuses a never-touch target.
    public static func blackoutRects(windows: [Window], mapping m: Mapping, neverTouch: Set<String>,
                                     mode: CaptureMode = .screen) -> [[Int]] {
        guard mode == .screen else { return [] }
        let ids = NeverTouchApps.normalized(neverTouch)
        guard !ids.isEmpty else { return [] }
        let hits = windows.filter { w in
            guard w.onScreen else { return false }
            if let raw = w.bundleID, !NeverTouchApps.normalize(raw).isEmpty {
                return NeverTouchApps.matches(bundleID: raw, ids: ids)
            }
            // Unknown owner: fail closed for normal app windows, but leave
            // macOS's own menu bar / Window Server chrome out of the blackout.
            return !isSystemChrome(owner: w.owner, layer: w.layer)
        }
        return maskRects(windows: hits.map { (x: $0.x, y: $0.y, w: $0.w, h: $0.h) }, mapping: m)
    }

    /// Window-server / menu bar chrome owner names that are not app windows.
    public static func isSystemChromeOwner(_ owner: String) -> Bool {
        let name = owner.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return name == "window server" || name == "windowserver" || name == "window server (menubar)"
    }

    /// True for macOS's own chrome that has no app bundle id: the menu bar /
    /// Window Server windows, or any window outside the normal app layer. A
    /// normal (layer 0) window with an unknown owner is still an app window
    /// and fails closed while Never touch is active.
    public static func isSystemChrome(owner: String?, layer: Int) -> Bool {
        if let owner, isSystemChromeOwner(owner) { return true }
        return layer != 0
    }

    /// Tuple form for callers that only have geometry and an optional owner.
    public static func blackoutRects(windows: [(x: Double, y: Double, w: Double, h: Double, bundleID: String?)],
                                     mapping m: Mapping, neverTouch: Set<String>, mode: CaptureMode = .screen) -> [[Int]] {
        let converted = windows.map {
            Window(pid: 0, onScreen: true, layer: 0, x: $0.x, y: $0.y, w: $0.w, h: $0.h, bundleID: $0.bundleID)
        }
        return blackoutRects(windows: converted, mapping: m, neverTouch: neverTouch, mode: mode)
    }

    /// The first point where `planned` would press, release or scroll that is
    /// not on any of the target's windows (Quartz global points), e.g. a gap
    /// between two windows or the crop's padding. In drive mode such an event
    /// reaches whatever app is under that point. A press without a point
    /// (`hold_mouse`) acts at `pointer`. A release without a point is never
    /// refused, so a held button can always be let go. Nil when all are on a window.
    public static func offWindow(_ planned: [OSEvent], windows: [(x: Double, y: Double, w: Double, h: Double)],
                                 pointer: (x: Double, y: Double)) -> (x: Double, y: Double)? {
        offWindow(planned, stack: windows.map { StackedWindow(x: $0.x, y: $0.y, w: $0.w, h: $0.h, isTarget: true) }, pointer: pointer)
    }

    /// Same, with stacking order: `stack` is every on-screen window on every layer,
    /// front to back (CGWindowListCopyWindowInfo order). A point passes only
    /// when the frontmost window under it is the target's, so a point on the
    /// target's window but covered by another app's window is refused.
    public static func offWindow(_ planned: [OSEvent], stack: [StackedWindow],
                                 pointer: (x: Double, y: Double)) -> (x: Double, y: Double)? {
        offTarget(planned, stack: stack, pointer: pointer)?.point
    }

    /// Same, plus the window that would take the event instead: another
    /// app's window on top, or nil for a point no window covers (a gap, the
    /// padding, the desktop).
    public static func offTarget(_ planned: [OSEvent], stack: [StackedWindow], pointer: (x: Double, y: Double))
        -> (point: (x: Double, y: Double), blocker: StackedWindow?)?
    {
        for e in planned {
            let p: (x: Double, y: Double)
            switch e.kind {
            case .mouseDown, .mouseUp, .scroll:
                if let x = e.x, let y = e.y { p = (x, y) } else if e.kind == .mouseDown { p = pointer } else { continue }
            default:
                continue
            }
            let top = stack.first(where: { $0.contains(p.x, p.y) })
            if top?.isTarget != true { return (p, top) }
        }
        return nil
    }
}

/// One on-screen window (Quartz global points), whether the target owns it,
/// its owning app's name (kCGWindowOwnerName), bundle id and window layer.
public struct StackedWindow: Equatable, Sendable {
    public var x, y, w, h: Double
    public var isTarget: Bool
    public var owner: String?
    public var bundleID: String?
    public var layer: Int
    public init(x: Double, y: Double, w: Double, h: Double, isTarget: Bool, owner: String? = nil,
                bundleID: String? = nil, layer: Int = 0)
    {
        self.x = x
        self.y = y
        self.w = w
        self.h = h
        self.isTarget = isTarget
        self.owner = owner
        self.bundleID = bundleID
        self.layer = layer
    }

    public func contains(_ px: Double, _ py: Double) -> Bool { px >= x && px < x + w && py >= y && py < y + h }
}

/// A process instance: pid plus kernel start time. A pid alone can be reused
/// by an unrelated app after the target exits; the start time cannot.
public struct ProcessIdentity: Equatable, Sendable {
    public var pid: Int32
    public var startSec: Int
    public var startUsec: Int
    public init(pid: Int32, startSec: Int, startUsec: Int) {
        self.pid = pid
        self.startSec = startSec
        self.startUsec = startUsec
    }

    /// Frames may be emitted only while the bound process is the one running
    /// under that pid. `current` is nil once the pid has exited.
    public static func stillBound(_ bound: ProcessIdentity, current: ProcessIdentity?) -> Bool {
        current == bound
    }
}
