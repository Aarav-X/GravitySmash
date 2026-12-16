import CoreImage
import CoreMedia
import Foundation
import FreefallCore
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers

/// One encoded screen frame, ready for the wire.
public struct CapturedFrame: Sendable {
    public var jpeg: Data
    public var seq: UInt32
    public var ts: Double
    public var width: Int
    public var height: Int
    /// The screen area this frame shows: the whole display, or (when cropped
    /// to the target app) the app's windows, as a display-like geometry so
    /// `Mapping` works unchanged.
    public var display: DisplayGeometry
    public var changedRect: [Int]?
    public var cropped = false
    /// Target-app capture: how many of the app's windows the frame shows.
    public var windows: Int?
    /// When ScreenCaptureKit captured the pixels (session clock, at most `ts`);
    /// nil when unknown, e.g. the gray placeholder frame.
    public var captured: Double?

    public var mapping: Mapping { Mapping(shotW: width, shotH: height, display: display) }
    public var meta: FrameMeta {
        FrameMeta(seq: seq, width: width, height: height, display: display.id, scale: display.scale, changedRect: changedRect,
                  region: cropped ? [display.x, display.y, display.widthPt, display.heightPt] : nil, windows: windows,
                  captured: captured.map { min($0, ts) })
    }
}

public struct CaptureOptions: Sendable {
    public var maxFPS: Double = 4
    public var maxEdge: Int = 1280
    public var jpegQuality: Double = 0.7
    /// Send at least one frame this often even when nothing changed (s).
    public var heartbeat: Double = 1.0
    /// Let the model see Freefall's own windows (overlay, popover).
    public var includeOwnWindows = false
    /// `screen`: the whole display, every window. `app` (Private mode): only
    /// `targetApp`'s windows, masked; nothing at all without a target app.
    public var mode: CaptureMode = .defaultMode
    /// The app input is aimed at (name, bundle id or pid). In `app` mode
    /// only its windows are captured, at their screen positions.
    public var targetApp: String?
    /// Bundle ids of apps the user chose to never touch: excluded from the
    /// ScreenCaptureKit filter when possible and blacked out per frame.
    public var neverTouchBundleIDs: Set<String> = []
    /// Private mode with a target app: mask, crop and bind to its process.
    public var guardsFrames: Bool { mode.guardsFrames(targetApp: targetApp) }
    /// How long a just-launched target app gets to appear on screen.
    public var targetWait: Double = 5
    /// With a target app, crop frames to the bounding box of its windows
    /// instead of sending the whole display with everything else black.
    /// Fewer pixels to encode and upload, fewer image tokens, and larger
    /// targets for the model to point at. The window mask still applies.
    public var cropToTarget = true
    public var displayID: CGDirectDisplayID = CGMainDisplayID()
    public init() {}
}

/// Whole-display ScreenCaptureKit filter composition. Pure, so exclusions are
/// testable without real windows: Freefall's own app is excluded by
/// application (not by a snapshot of its current windows), and running Never
/// touch apps are excluded by application as well.
public enum CaptureFilterComposition: Equatable, Sendable {
    case excludeApplications(pids: Set<pid_t>, exceptingWindowIDs: Set<UInt32>)
    case excludeWindows(Set<UInt32>)

    public var excludedApplicationPIDs: Set<pid_t> {
        switch self {
        case .excludeApplications(let pids, _): return pids
        case .excludeWindows: return []
        }
    }
}

/// Tracks which running never-touch apps the live SCStream filter was last
/// rebuilt for. Both the refresh check and the recorded set come from the
/// same NSWorkspace running-app source; ScreenCaptureKit's app list can omit
/// windowless helpers. A launch or a new pid (an app relaunched or a helper
/// opening) triggers a fresh SCContentFilter.
public struct NeverTouchFilterTracker: Equatable, Sendable {
    private let neverTouch: Set<String>
    private(set) var appliedPIDs: Set<pid_t>

    public init(neverTouch: Set<String>, apps: [(pid: pid_t, bundleID: String?)]) {
        self.neverTouch = NeverTouchApps.normalized(neverTouch)
        self.appliedPIDs = Self.matchingPIDs(apps: apps, ids: self.neverTouch)
    }

    public static func matchingPIDs(apps: [(pid: pid_t, bundleID: String?)], ids: Set<String>) -> Set<pid_t> {
        let active = NeverTouchApps.normalized(ids)
        guard !active.isEmpty else { return [] }
        return Set(apps.filter { NeverTouchApps.matches(bundleID: $0.bundleID, ids: active) }.map(\.pid))
    }

    public func needsRefresh(apps: [(pid: pid_t, bundleID: String?)]) -> Bool {
        Self.matchingPIDs(apps: apps, ids: neverTouch) != appliedPIDs
    }

    public mutating func markApplied(apps: [(pid: pid_t, bundleID: String?)]) {
        appliedPIDs = Self.matchingPIDs(apps: apps, ids: neverTouch)
    }
}

/// Continuous ScreenCaptureKit capture of one display, change-gated by
/// SCFrameStatus plus a cheap luma diff, downscaled, JPEG, session-clock
/// timestamped, with strictly increasing sequence numbers.
public final class ScreenCapturer: NSObject, SCStreamOutput, SCStreamDelegate {
    public let options: CaptureOptions
    let clock: SessionClock
    let onFrame: (CapturedFrame) -> Void
    public var onError: ((String) -> Void)?
    /// Diagnostics (target window changes, region switches), logged only,
    /// never sent to the brain.
    public var onLog: ((String) -> Void)?
    var stream: SCStream?
    let queue = DispatchQueue(label: "freefall.capture")
    var gate = FrameGate()
    var seq: UInt32 = 0
    var lastSent: Double = -1
    let ci = CIContext(options: [.cacheIntermediates: false])
    var display: DisplayGeometry
    public private(set) var framesSeen = 0
    public private(set) var framesSent = 0

    public init(options: CaptureOptions, clock: SessionClock, onFrame: @escaping (CapturedFrame) -> Void) {
        self.options = options
        self.clock = clock
        self.onFrame = onFrame
        self.display = Displays.geometry(for: options.displayID)
        self.fullDisplay = display
    }

    public static var hasPermission: Bool { CGPreflightScreenCaptureAccess() }

    /// Error code for a Private-mode target on the Never touch list; the
    /// session maps it to an explicit user-facing message.
    public static let neverTouchErrorCode = 4

    static func neverTouchError(_ target: String) -> NSError {
        NSError(domain: "Freefall", code: neverTouchErrorCode, userInfo: [NSLocalizedDescriptionKey:
            "never_touch_app: target app '\(target)' is on the Never touch list; not capturing anything"])
    }

    /// The running process for `targetApp`: a pid, or the same lookup the
    /// executor uses (bundle id, then name), so capture and input agree on
    /// one process even when a second instance of the app is running.
    static func targetProcess(_ target: String) -> NSRunningApplication? {
        if let pid = Int32(target) { return NSRunningApplication(processIdentifier: pid) }
        return Apps.find(target)
    }

    /// The target's SCRunningApplication, matched by pid, when that process
    /// has a normal window on screen (all of its windows are searched).
    static func capturableApp(pid: pid_t, in content: SCShareableContent) -> SCRunningApplication? {
        let wins = content.windows.compactMap { w in
            w.owningApplication.map { CaptureSource.Window(pid: $0.processID, onScreen: w.isOnScreen, layer: w.windowLayer) }
        }
        guard CaptureSource.capturable(pid: pid, windows: wins) else { return nil }
        return content.applications.first { $0.processID == pid }
    }

    public func start() async throws {
        var content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
        // A just-launched app can take a moment to appear in the shareable
        // content. Wait for it; never fall back to the whole display, or the
        // model would see everything else on screen.
        var targetApp: SCRunningApplication?
        var running: NSRunningApplication?
        if options.mode == .app, let target = options.targetApp {
            // A never-touch target is refused before the wait and before any
            // frame can leave; never fall back to the whole display.
            running = Self.targetProcess(target)
            if NeverTouchApps.blocksTarget(targetApp: target, bundleID: running?.bundleIdentifier,
                                           ids: options.neverTouchBundleIDs) {
                throw Self.neverTouchError(target)
            }
            let deadline = Date().addingTimeInterval(options.targetWait)
            while true {
                running = Self.targetProcess(target)
                if NeverTouchApps.blocksTarget(targetApp: target, bundleID: running?.bundleIdentifier,
                                               ids: options.neverTouchBundleIDs) {
                    throw Self.neverTouchError(target)
                }
                if let pid = running?.processIdentifier { targetApp = Self.capturableApp(pid: pid, in: content) }
                if targetApp != nil || Date() >= deadline { break }
                try await Task.sleep(nanoseconds: 250_000_000)
                content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
            }
        }
        if stopped { throw Self.stoppedError }  // stop() during the startup wait
        let plan = CaptureSource.choose(mode: options.mode, targetApp: options.targetApp, appCapturable: targetApp != nil,
                                        targetBundleID: running?.bundleIdentifier, neverTouch: options.neverTouchBundleIDs)
        if plan == .refuse {
            if NeverTouchApps.blocksTarget(targetApp: options.targetApp, bundleID: running?.bundleIdentifier,
                                           ids: options.neverTouchBundleIDs) {
                throw Self.neverTouchError(options.targetApp ?? "")
            }
            let why = options.targetApp.map { "target app '\($0)' has no capturable window; not capturing anything else" }
                ?? "Private mode needs an app to share; not capturing anything"
            throw NSError(domain: "Freefall", code: 2, userInfo: [NSLocalizedDescriptionKey: why])
        }
        // With a target app, capture the display that holds its first
        // on-screen window (it may live on a secondary display).
        var displayID = options.displayID
        if let app = targetApp, let w = content.windows.first(where: {
            $0.owningApplication?.processID == app.processID && $0.isOnScreen && $0.windowLayer == 0
        }), let d = content.displays.first(where: { $0.frame.contains(CGPoint(x: w.frame.midX, y: w.frame.midY)) }) {
            displayID = d.displayID
        }
        guard let scDisplay = content.displays.first(where: { $0.displayID == displayID }) ?? content.displays.first else {
            throw NSError(domain: "Freefall", code: 1, userInfo: [NSLocalizedDescriptionKey: "no display to capture"])
        }
        fullDisplay = Displays.geometry(for: scDisplay.displayID)
        display = fullDisplay
        let me = ProcessInfo.processInfo.processIdentifier
        let filter: SCContentFilter
        switch plan {
        case .targetApp:
            // Bind to this process instance (pid + start time) for the whole
            // capture; a later owner of the same pid is never captured.
            guard let app = targetApp, let id = ProcessIdentity.of(app.processID) else { throw Self.stoppedError }
            filter = SCContentFilter(display: scDisplay, including: [app], exceptingWindows: [])
            bound = id
            // Crop only here, to the process matched and bound above.
            if options.cropToTarget {
                targetPID = id.pid
                if let r = Self.appRegion(pid: id.pid, in: fullDisplay) { display = r }
                onLog?("capture region \(Self.describe(display)); windows: \(Self.regionWindows(pid: id.pid))")
            }
        case .display:
            // Whole display: only in screen mode, never in Private mode.
            guard options.mode == .screen else { throw Self.stoppedError }
            filter = Self.displayFilter(scDisplay, content: content, includeOwn: options.includeOwnWindows, me: me,
                                        neverTouch: options.neverTouchBundleIDs)
            captureDisplay = scDisplay
            neverTouchTracker = NeverTouchFilterTracker(neverTouch: options.neverTouchBundleIDs,
                                                         apps: Self.neverTouchRunningApps())
            followDrawLayer(scDisplay)
            followNeverTouchApps()
        case .refuse:
            throw Self.stoppedError  // handled above; never capture on refuse
        }
        let s = SCStream(filter: filter, configuration: configuration(for: display), delegate: self)
        try s.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
        if stopped { throw Self.stoppedError }
        try await s.startCapture()
        stream = s
        lastRegionCheck = clock.now()
        if stopped { stop() }  // stop() raced the asynchronous start
    }

    static let stoppedError = NSError(domain: "Freefall", code: 3, userInfo: [NSLocalizedDescriptionKey: "capture stopped"])

    /// Set once by stop() (or when the bound process goes away); no frame is
    /// emitted afterwards.
    private let stopLock = NSLock()
    private var _stopped = false
    var stopped: Bool {
        stopLock.lock(); defer { stopLock.unlock() }
        return _stopped
    }

    var fullDisplay: DisplayGeometry
    var targetPID: pid_t?
    var lastRegionCheck: Double = 0

    func configuration(for area: DisplayGeometry) -> SCStreamConfiguration {
        let cfg = SCStreamConfiguration()
        let (w, h) = Mapping.frameSize(widthPt: area.widthPt, heightPt: area.heightPt, scale: area.scale, maxEdge: options.maxEdge)
        cfg.width = w
        cfg.height = h
        if area != fullDisplay {
            cfg.sourceRect = CGRect(x: area.x - fullDisplay.x, y: area.y - fullDisplay.y, width: area.widthPt, height: area.heightPt)
        }
        cfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(max(1, options.maxFPS.rounded())))
        cfg.pixelFormat = kCVPixelFormatType_32BGRA
        cfg.showsCursor = true
        cfg.queueDepth = 3
        return cfg
    }

    /// The crop for `pid`: the bounding box of exactly the windows the mask
    /// keeps (on-screen, layer 0; `windowBounds`), padded and clipped to the
    /// display. Nil when the app shows no such window there.
    ///
    /// It used to take every window of the process in any state and most
    /// layers, so a popup opened by typing, the capture indicator or a window
    /// on another Space could stretch the crop (872x776, 1280x439 seen live)
    /// while the mask still blacked those windows out.
    public static func appRegion(pid: pid_t, in display: DisplayGeometry, pad: Double = 8) -> DisplayGeometry? {
        CaptureSource.cropRegion(windows: windowBounds(pid: pid), display: display, pad: pad)
    }

    /// Follow the target app's windows (moved, resized, a dialog opened).
    /// Runs on the capture queue at most once a second.
    func refreshRegionIfDue() {
        guard let pid = targetPID, let s = stream, !regionPending, clock.now() - lastRegionCheck >= 1 else { return }
        lastRegionCheck = clock.now()
        if let onLog {
            // Diagnostics: every change in the process's windows (any layer,
            // on screen or not), even when the crop does not move.
            let wins = Self.regionWindows(pid: pid)
            if wins != lastWindowsLogged {
                lastWindowsLogged = wins
                onLog("capture windows: \(wins)")
            }
        }
        // No window to crop to (closed, minimised, screen locked): keep the
        // current crop instead of widening to the whole display. The mask
        // drops frames that show no window anyway.
        guard let next = Self.appRegion(pid: pid, in: fullDisplay), next != display else { return }
        onLog?("capture region \(Self.describe(display)) -> \(Self.describe(next))")
        // Until the new configuration is live, frames are dropped; afterwards
        // only frames captured after the switch (and of the new size) are
        // used, so no frame is masked or mapped with the other geometry.
        regionPending = true
        s.updateConfiguration(configuration(for: next)) { [weak self] error in
            guard let self else { return }
            let applied = mach_absolute_time()
            self.queue.async {
                if error == nil {
                    self.display = next
                    self.regionSince = applied
                    self.gate.reset()
                }
                self.regionPending = false
            }
        }
    }

    static func describe(_ g: DisplayGeometry) -> String {
        "\(Int(g.x)),\(Int(g.y)) \(Int(g.widthPt))x\(Int(g.heightPt))pt"
    }

    var lastWindowsLogged = ""

    /// Diagnostics: every window of `pid` (any layer, on screen or not), with
    /// the fields that decide whether the mask and crop (windowBounds) count it.
    static func regionWindows(pid: pid_t) -> String {
        guard let list = CGWindowListCopyWindowInfo([.optionAll, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]
        else { return "?" }
        return list.compactMap { w -> String? in
            guard (w[kCGWindowOwnerPID as String] as? Int).map(pid_t.init) == pid,
                  let b = w[kCGWindowBounds as String] as? NSDictionary,
                  let r = CGRect(dictionaryRepresentation: b as CFDictionary), r.width >= 8, r.height >= 8 else { return nil }
            let layer = w[kCGWindowLayer as String] as? Int ?? -1
            let on = w[kCGWindowIsOnscreen as String] as? Bool ?? false
            let alpha = w[kCGWindowAlpha as String] as? Double ?? 1
            return "[layer \(layer) onscreen \(on) alpha \(alpha) \(Int(r.minX)),\(Int(r.minY)) \(Int(r.width))x\(Int(r.height))]"
        }.joined(separator: " ")
    }

    /// Capture-queue state for region switches (see refreshRegionIfDue).
    var regionPending = false
    var regionSince: UInt64 = 0

    /// The geometry `pb` was captured with, or nil when the frame may belong
    /// to a configuration other than the current one.
    func geometry(of pb: CVPixelBuffer, displayTime: UInt64?) -> DisplayGeometry? {
        if regionPending { return nil }
        if let t = displayTime, t < regionSince { return nil }
        let (w, h) = Mapping.frameSize(widthPt: display.widthPt, heightPt: display.heightPt, scale: display.scale, maxEdge: options.maxEdge)
        guard CVPixelBufferGetWidth(pb) == w, CVPixelBufferGetHeight(pb) == h else { return nil }
        return display
    }

    /// The whole-display filter plan: own app (when not included) and running
    /// never-touch apps excluded by application, with the drawing layer
    /// excepted when visible.
    public static func filterComposition(includeOwn: Bool, drawVisible: Bool, drawWindows: [UInt32], me: pid_t,
                                         apps: [(pid: pid_t, bundleID: String?)],
                                         windows: [(id: UInt32, pid: pid_t)] = [],
                                         neverTouch: Set<String>) -> CaptureFilterComposition
    {
        let neverTouchPIDs = NeverTouchFilterTracker.matchingPIDs(apps: apps, ids: neverTouch)
        let draw = Set(drawWindows)
        if !includeOwn {
            // Exclude Freefall's whole application so pills/popovers created
            // after capture starts are still hidden; only visible drawings
            // (if any) are excepted.
            return .excludeApplications(pids: neverTouchPIDs.union([me]),
                                        exceptingWindowIDs: drawVisible ? draw : [])
        }
        if !drawVisible, !draw.isEmpty {
            if neverTouchPIDs.isEmpty { return .excludeWindows(draw) }
            let ownVisible = Set(windows.filter { $0.pid == me && !draw.contains($0.id) }.map(\.id))
            return .excludeApplications(pids: neverTouchPIDs.union([me]), exceptingWindowIDs: ownVisible)
        }
        if neverTouchPIDs.isEmpty { return .excludeWindows([]) }
        return .excludeApplications(pids: neverTouchPIDs, exceptingWindowIDs: [])
    }

    static func appSnapshots(_ apps: [SCRunningApplication]) -> [(pid: pid_t, bundleID: String?)] {
        apps.map { (pid: $0.processID, bundleID: $0.bundleIdentifier) }
    }

    /// Running apps as NSWorkspace reports them: the single source for both
    /// the Never touch refresh check and the set recorded as applied.
    /// ScreenCaptureKit's applications can omit windowless helpers, so mixing
    /// the two lists would keep needsRefresh true forever.
    static func neverTouchRunningApps() -> [(pid: pid_t, bundleID: String?)] {
        NSWorkspace.shared.runningApplications.map { (pid: $0.processIdentifier, bundleID: $0.bundleIdentifier) }
    }

    static func windowSnapshots(_ windows: [SCWindow]) -> [(id: UInt32, pid: pid_t)] {
        windows.compactMap { w in
            guard let pid = w.owningApplication?.processID else { return nil }
            return (id: w.windowID, pid: pid)
        }
    }

    /// Test seam: whether a launch/new pid of a listed app needs a fresh
    /// SCContentFilter. The live capturer calls this from its refresh path.
    func shouldRefreshNeverTouchFilter(apps: [(pid: pid_t, bundleID: String?)]) -> Bool {
        neverTouchTracker?.needsRefresh(apps: apps) ?? false
    }

    /// Test seam: record the running apps represented by the filter just applied.
    func markNeverTouchFilterApplied(apps: [(pid: pid_t, bundleID: String?)]) {
        neverTouchTracker?.markApplied(apps: apps)
    }

    /// The whole display, with Freefall's own windows left out except the
    /// drawing layer while the model may see its drawings (OwnWindowFilter),
    /// and with running never-touch apps excluded by application.
    static func displayFilter(_ d: SCDisplay, content: SCShareableContent, includeOwn: Bool, me: pid_t,
                              neverTouch: Set<String> = []) -> SCContentFilter {
        let layer = OwnWindows.drawLayer()
        let plan = filterComposition(includeOwn: includeOwn, drawVisible: layer.visible, drawWindows: layer.ids, me: me,
                                     apps: appSnapshots(content.applications), windows: windowSnapshots(content.windows),
                                     neverTouch: neverTouch)
        switch plan {
        case .excludeApplications(let pids, let excepting):
            let excluded = content.applications.filter { pids.contains($0.processID) }
            let keep = content.windows.filter { excepting.contains($0.windowID) }
            return SCContentFilter(display: d, excludingApplications: excluded, exceptingWindows: keep)
        case .excludeWindows(let ids):
            return SCContentFilter(display: d, excludingWindows: content.windows.filter { ids.contains($0.windowID) })
        }
    }

    var drawObserver: NSObjectProtocol?
    var neverTouchObserver: NSObjectProtocol?
    var captureDisplay: SCDisplay?
    var neverTouchTracker: NeverTouchFilterTracker?
    var neverTouchRefreshPending = false
    var lastNeverTouchCheck: Double = 0

    /// The drawing panels were rebuilt or the user hid or showed them to the
    /// model: rebuild the filter of a running full-display capture.
    func followDrawLayer(_ d: SCDisplay) {
        guard drawObserver == nil else { return }
        let includeOwn = options.includeOwnWindows
        let neverTouch = options.neverTouchBundleIDs
        drawObserver = NotificationCenter.default.addObserver(forName: DrawOverlayController.windowsChanged, object: nil,
                                                              queue: .main) { [weak self] _ in
            guard let self, let s = self.stream else { return }
            let requested = Self.neverTouchRunningApps()
            Task {
                guard let content = try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
                else { return }
                let me = ProcessInfo.processInfo.processIdentifier
                try? await s.updateContentFilter(Self.displayFilter(d, content: content, includeOwn: includeOwn, me: me,
                                                                    neverTouch: neverTouch))
                self.queue.async { [weak self] in self?.markNeverTouchFilterApplied(apps: requested) }
            }
        }
    }

    /// A listed never-touch app launched (or appeared): refresh the filter so
    /// its application is excluded at the window-server level too. The
    /// per-frame blackout mask stays active as defense in depth.
    func followNeverTouchApps() {
        guard neverTouchObserver == nil, NeverTouchApps.isActive(options.neverTouchBundleIDs) else { return }
        neverTouchObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didLaunchApplicationNotification, object: nil, queue: .main
        ) { [weak self] _ in
            guard let self else { return }
            self.queue.async { [weak self] in self?.refreshNeverTouchFilterIfDue(force: true) }
        }
    }

    /// Runs on the capture queue at most once a second (and immediately on a
    /// launch notification): detects a newly running listed app and rebuilds
    /// the SCContentFilter on a fresh SCShareableContent snapshot.
    func refreshNeverTouchFilterIfDue(force: Bool = false) {
        guard let tracker = neverTouchTracker, let s = stream, let d = captureDisplay,
              !neverTouchRefreshPending, !stopped else { return }
        if !force, clock.now() - lastNeverTouchCheck < 1 { return }
        lastNeverTouchCheck = clock.now()
        let running = Self.neverTouchRunningApps()
        guard tracker.needsRefresh(apps: running) else { return }
        neverTouchRefreshPending = true
        let includeOwn = options.includeOwnWindows
        let neverTouch = options.neverTouchBundleIDs
        let me = ProcessInfo.processInfo.processIdentifier
        Task { [weak self] in
            guard let content = try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
            else {
                self?.queue.async { [weak self] in self?.neverTouchRefreshPending = false }
                return
            }
            let filter = Self.displayFilter(d, content: content, includeOwn: includeOwn, me: me, neverTouch: neverTouch)
            try? await s.updateContentFilter(filter)
            self?.queue.async { [weak self] in
                guard let self else { return }
                // Record the requested NSWorkspace running set (the source
                // needsRefresh checks), not content.applications (which can
                // omit windowless helpers and would loop every second).
                self.markNeverTouchFilterApplied(apps: running)
                self.neverTouchRefreshPending = false
            }
        }
    }

    public func stop() {
        if let o = drawObserver { NotificationCenter.default.removeObserver(o); drawObserver = nil }
        if let o = neverTouchObserver {
            NSWorkspace.shared.notificationCenter.removeObserver(o)
            neverTouchObserver = nil
        }
        captureDisplay = nil
        stopLock.lock()
        _stopped = true
        stopLock.unlock()
        let s = stream
        stream = nil
        Task { try? await s?.stopCapture() }
    }

    /// The target process instance this capture is bound to (nil without a target app).
    var bound: ProcessIdentity?

    public func stream(_ stream: SCStream, didStopWithError error: Error) {
        onError?("capture stopped: \(error.localizedDescription)")
    }

    public func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sb.isValid, let pb = sb.imageBuffer else { return }
        refreshRegionIfDue()
        refreshNeverTouchFilterIfDue()
        let info = (CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]])?.first
        // This frame's own geometry: masking and mapping never use another config's.
        let displayTime = (info?[.displayTime] as? NSNumber)?.uint64Value
        guard let area = geometry(of: pb, displayTime: displayTime) else { return }
        // When these pixels were on screen (an idle frame: nothing changed
        // since), so the brain can place the frame after an input it saw
        // posted even when the frame beats that input's acknowledgement.
        let captured = displayTime.flatMap { clock.at(hostTicks: $0) }
        // Only complete frames carry new pixels; idle/blank/suspended do not.
        if let raw = info?[.status] as? Int, let status = SCFrameStatus(rawValue: raw), status != .complete {
            if status != .idle { return }
            heartbeatIfDue(pb, area: area, captured: captured)
            return
        }
        framesSeen += 1
        let w = CVPixelBufferGetWidth(pb), h = CVPixelBufferGetHeight(pb)
        CVPixelBufferLockBaseAddress(pb, .readOnly)
        let grid = CVPixelBufferGetBaseAddress(pb).map {
            FrameGate.grid(bytes: $0, width: w, height: h, bytesPerRow: CVPixelBufferGetBytesPerRow(pb))
        }
        CVPixelBufferUnlockBaseAddress(pb, .readOnly)
        guard let grid else { return }
        let changed = gate.feed(grid, width: w, height: h)
        if changed != nil || clock.now() - lastSent >= options.heartbeat {
            // An empty rect marks a heartbeat: same picture, nothing to re-check.
            emit(pb, width: w, height: h, changed: changed ?? [], area: area, captured: captured)
        }
    }

    func heartbeatIfDue(_ pb: CVPixelBuffer, area: DisplayGeometry, captured: Double? = nil) {
        guard clock.now() - lastSent >= options.heartbeat else { return }
        emit(pb, width: CVPixelBufferGetWidth(pb), height: CVPixelBufferGetHeight(pb), changed: [], area: area, captured: captured)
    }

    func emit(_ pb: CVPixelBuffer, width: Int, height: Int, changed: [Int]?, area: DisplayGeometry, captured: Double? = nil) {
        guard !stopped else { return }
        let jpeg: Data?
        var windows: Int?
        if options.guardsFrames {
            // Private mode: only while the bound process instance is
            // alive, and only the pixels inside its own window rectangles,
            // whatever the capture filter returned. No window here: send nothing.
            guard let id = bound, boundAlive(id) else { return }
            guard let out = Self.maskedJPEG(CIImage(cvPixelBuffer: pb), windows: Self.windowBounds(pid: id.pid),
                                            width: width, height: height, area: area, quality: options.jpegQuality, context: ci)
            else { return }
            windows = out.windows
            jpeg = out.jpeg
            // The process may have exited while encoding: drop the frame.
            guard boundAlive(id) else { return }
        } else {
            if NeverTouchApps.isActive(options.neverTouchBundleIDs) {
                // Fail closed when the window list cannot be read: paint the
                // whole frame black rather than risk showing a never-touch app.
                if let wins = Self.onScreenWindows() {
                    jpeg = Self.screenJPEG(CIImage(cvPixelBuffer: pb), windows: wins,
                                           neverTouch: options.neverTouchBundleIDs, width: width, height: height,
                                           area: area, quality: options.jpegQuality, context: ci)
                } else {
                    let black = CIImage(color: .black).cropped(to: CGRect(x: 0, y: 0, width: width, height: height))
                    jpeg = Self.jpeg(black, quality: options.jpegQuality, context: ci)
                }
            } else {
                jpeg = Self.jpeg(pb, quality: options.jpegQuality, context: ci)
            }
        }
        guard let jpeg, !stopped else { return }
        send(jpeg, width: width, height: height, changed: changed, area: area, windows: windows, captured: captured)
    }

    /// True while the bound process still runs under its pid. Once it exits
    /// (or the pid now belongs to another process) capture stops for good:
    /// a relaunch needs an explicit new session.
    func boundAlive(_ id: ProcessIdentity) -> Bool {
        if ProcessIdentity.stillBound(id, current: ProcessIdentity.of(id.pid)) { return true }
        stop()
        onError?("capture stopped: the target app exited")
        return false
    }

    /// On-screen normal windows of one process, Quartz global points.
    static func windowBounds(pid: pid_t) -> [(x: Double, y: Double, w: Double, h: Double)] {
        guard let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else {
            return []
        }
        return info.compactMap { w in
            guard (w[kCGWindowOwnerPID as String] as? pid_t) == pid, (w[kCGWindowLayer as String] as? Int) == 0,
                  let b = w[kCGWindowBounds as String] as? [String: CGFloat] else { return nil }
            return (Double(b["X"] ?? 0), Double(b["Y"] ?? 0), Double(b["Width"] ?? 0), Double(b["Height"] ?? 0))
        }
    }

    /// Every on-screen window (any layer), with its owning app's bundle id
    /// when identifiable; nil when the window list itself cannot be read.
    static func onScreenWindows() -> [CaptureSource.Window]? {
        guard let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]
        else { return nil }
        return info.compactMap { w in
            guard let b = w[kCGWindowBounds as String] as? [String: CGFloat] else { return nil }
            if let a = (w[kCGWindowAlpha as String] as? NSNumber)?.doubleValue, a <= 0 { return nil }
            let pid = (w[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value ?? -1
            let on = (w[kCGWindowIsOnscreen as String] as? Bool) ?? true
            let layer = (w[kCGWindowLayer as String] as? Int) ?? 0
            let owner = w[kCGWindowOwnerName as String] as? String
            let bundleID = pid > 0 ? NSRunningApplication(processIdentifier: pid)?.bundleIdentifier : nil
            return CaptureSource.Window(pid: pid, onScreen: on, layer: layer,
                                        x: Double(b["X"] ?? 0), y: Double(b["Y"] ?? 0),
                                        w: Double(b["Width"] ?? 0), h: Double(b["Height"] ?? 0),
                                        bundleID: bundleID, owner: owner)
        }
    }

    /// The pure part of whole-screen emit for Never touch: paint every
    /// matching or unknown-owner window rectangle solid black in the frame
    /// pixels, then encode.
    static func screenJPEG(_ img: CIImage, windows: [CaptureSource.Window], neverTouch: Set<String>,
                           width: Int, height: Int, area: DisplayGeometry, quality: Double,
                           context: CIContext) -> Data? {
        let rects = CaptureSource.blackoutRects(
            windows: windows,
            mapping: Mapping(shotW: width, shotH: height, display: area),
            neverTouch: neverTouch, mode: .screen)
        return jpeg(rects.isEmpty ? img : blackedOut(img, rects: rects, height: height), quality: quality, context: context)
    }

    /// Paint solid black over `rects` (frame pixels, top-left origin) on an image.
    static func blackedOut(_ img: CIImage, rects: [[Int]], height: Int) -> CIImage {
        var out = img
        for r in rects {
            let ci = CGRect(x: r[0], y: height - r[1] - r[3], width: r[2], height: r[3])
            out = CIImage(color: .black).cropped(to: ci).composited(over: out)
        }
        return out
    }

    /// The pure part of emit() for target-app capture: black out everything
    /// outside the app's window rectangles (Quartz points) in a frame showing
    /// `area`, then encode. Nil when no window is in the frame (send nothing).
    static func maskedJPEG(_ img: CIImage, windows: [(x: Double, y: Double, w: Double, h: Double)], width: Int, height: Int,
                           area: DisplayGeometry, quality: Double, context: CIContext) -> (jpeg: Data, windows: Int)? {
        let rects = CaptureSource.maskRects(windows: windows, mapping: Mapping(shotW: width, shotH: height, display: area))
        guard !rects.isEmpty, let data = jpeg(masked(img, rects: rects, height: height), quality: quality, context: context) else {
            return nil
        }
        return (data, rects.count)
    }

    /// Black frame with only `rects` (frame pixels, top-left origin) copied in.
    static func masked(_ img: CIImage, rects: [[Int]], height: Int) -> CIImage {
        var out = CIImage(color: .black).cropped(to: img.extent)
        for r in rects {
            let ci = CGRect(x: r[0], y: height - r[1] - r[3], width: r[2], height: r[3])  // CI is bottom-left
            out = img.cropped(to: ci).composited(over: out)
        }
        return out
    }

    func send(_ jpeg: Data, width: Int, height: Int, changed: [Int]?, area: DisplayGeometry, windows: Int?, captured: Double? = nil) {
        seq &+= 1
        let ts = clock.now()
        lastSent = ts
        framesSent += 1
        onFrame(CapturedFrame(jpeg: jpeg, seq: seq, ts: ts, width: width, height: height, display: area, changedRect: changed,
                              cropped: area != fullDisplay, windows: windows, captured: captured))
    }

    static func jpeg(_ pb: CVPixelBuffer, quality: Double, context: CIContext) -> Data? {
        jpeg(CIImage(cvPixelBuffer: pb), quality: quality, context: context)
    }

    static func jpeg(_ img: CIImage, quality: Double, context: CIContext) -> Data? {
        guard let cg = context.createCGImage(img, from: img.extent) else { return nil }
        return jpeg(cg, quality: quality)
    }

    static func jpeg(_ cg: CGImage, quality: Double) -> Data? {
        let data = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(dest, cg, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
        return CGImageDestinationFinalize(dest) ? data as Data : nil
    }
}
