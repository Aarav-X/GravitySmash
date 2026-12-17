import AppKit
import AVFoundation
import FreefallClient
import FreefallCore
import SwiftUI

/// What the app knows about each privacy setting (the list and its order live in
/// FreefallCore's PermissionKind).
extension PermissionKind {
    var granted: Bool {
        switch self {
        case .microphone: return AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        case .screen: return CGPreflightScreenCaptureAccess()
        case .accessibility: return AXIsProcessTrusted()
        case .inputMonitoring: return CGPreflightListenEventAccess()
        }
    }

    var why: String {
        switch self {
        case .microphone: return "So Freefall hears what you ask it"
        case .screen: return "So Freefall can see your screen"
        case .accessibility: return "So Freefall can click and type for you"
        case .inputMonitoring: return "Freefall reopens once it is on"
        }
    }

    var done: String {
        switch self {
        case .microphone: return "Freefall can hear you"
        case .screen: return "Freefall can see your screen"
        case .accessibility: return "Freefall can use your apps"
        case .inputMonitoring: return "Freefall can hear the talk keys"
        }
    }

    /// What is left after a drop, while macOS has not reported the grant yet.
    var afterDrop: String {
        switch self {
        case .screen, .inputMonitoring: return "If macOS asks, choose Quit & Reopen"
        case .accessibility, .microphone: return "If its switch is off, switch it on"
        }
    }

    /// Have macOS list Freefall itself (switched off), with its own alert: the fallback
    /// when a drop does not land, no Settings window turns up, or the guide closes first.
    func registerWithSystem() {
        switch self {
        case .microphone:
            if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined { AVCaptureDevice.requestAccess(for: .audio) { _ in } }
        case .screen:
            if !CGPreflightScreenCaptureAccess() { _ = CGRequestScreenCaptureAccess() }
        case .accessibility:
            if !AXIsProcessTrusted() { _ = AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt": true] as CFDictionary) }
        case .inputMonitoring:
            if !CGPreflightListenEventAccess() { _ = CGRequestListenEventAccess() }
        }
    }
}

final class PermissionGuideModel: ObservableObject {
    enum Phase { case waiting, dragging, dropped, granted }
    @Published var kind: PermissionKind = .screen
    @Published var phase: Phase = .waiting
    /// The demo's path and the Drop here pill, in the overlay's coordinates (origin top left).
    @Published var ghostFrom = CGPoint.zero
    @Published var ghostTo = CGPoint.zero
    @Published var pill = CGPoint.zero
    /// Settings refused a drop on its window, so macOS was asked to list Freefall instead.
    @Published var dropRefused = false

    /// Whether the card offers the drag, or points at Freefall's switch.
    var dragsIn: Bool { kind.takesDrop && !dropRefused }
}

/// Walks the user through one privacy setting the way the pane alone cannot. System
/// Settings opens on the right list; a card floats over the bottom of its window with
/// Freefall as a chip to drag into the list, and a short loop shows the move. Dropping
/// the app on the list adds it switched on, so nobody hunts for an empty list or the
/// + button. The card follows the window, hides while another app is in front, and
/// closes itself once macOS reports the permission. When a drop does not land, or the
/// guide ends without the permission, macOS's own request lists Freefall as before.
final class PermissionGuide {
    static let shared = PermissionGuide()
    static let settingsBundle = "com.apple.systempreferences"

    let model = PermissionGuideModel()
    private var card: GuidePanel?
    private var overlay: GuidePanel?
    private var timer: Timer?
    private var started = Date.distantPast
    private var lastSeen: Date?
    private var grantedAt: Date?
    private var lastCheck = Date.distantPast
    private var lastLook = Date.distantPast
    private var askedSystem = false
    /// The Settings window as last seen, in AppKit screen coordinates.
    private(set) var settingsFrame: CGRect?

    func start(_ kind: PermissionKind) {
        model.kind = kind
        model.phase = kind.granted ? .granted : .waiting
        model.dropRefused = false
        started = Date()
        lastSeen = nil
        lastLook = .distantPast
        askedSystem = false
        grantedAt = model.phase == .granted ? started : nil
        if let u = URL(string: kind.settingsURL) {
            NSWorkspace.shared.open(u)
        }
        makePanels()
        timer?.invalidate()
        // Common modes: the card must keep following while a drag runs its own loop.
        let t = Timer(timeInterval: 1.0 / 30, repeats: true) { [weak self] _ in self?.tick() }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    /// A card is up (or waiting for the Settings window to show it).
    var isActive: Bool { timer != nil }

    func stop() {
        timer?.invalidate()
        timer = nil
        card?.orderOut(nil)
        overlay?.orderOut(nil)
        settingsFrame = nil
    }

    /// The guide ends without the permission (closed, or Settings gone): make sure
    /// macOS lists Freefall, as it did before the card.
    private func dismiss() {
        stop()
        fallBack()
    }

    /// macOS's own request, at most once per guide, and never once a drop put Freefall
    /// in the list or the permission came through.
    private func fallBack() {
        guard !askedSystem, model.phase != .dropped, model.phase != .granted, !model.kind.granted else { return }
        askedSystem = true
        model.kind.registerWithSystem()
    }

    /// True over the Settings window: a drop anywhere else (the Desktop, Finder) would
    /// copy or move Freefall.app itself.
    func canDrop(at screenPoint: NSPoint) -> Bool {
        settingsFrame?.contains(screenPoint) ?? false
    }

    private func tick() {
        let now = Date()
        if model.phase != .granted, now.timeIntervalSince(lastCheck) >= 0.5 {
            lastCheck = now
            if model.kind.granted {
                model.phase = .granted
                grantedAt = now
            }
        }
        if let g = grantedAt, now.timeIntervalSince(g) > 1.6 {
            stop()
            NSApp.activate(ignoringOtherApps: true)  // back to onboarding or Settings
            return
        }
        // Out of sight (Settings behind another app, or not open yet): look twice a second.
        let shown = card?.isVisible ?? false
        if !shown, model.phase != .dragging, now.timeIntervalSince(lastLook) < 0.5 { return }
        lastLook = now
        guard let window = Self.findSettingsWindow() else {
            hide()
            if let seen = lastSeen {
                if now.timeIntervalSince(seen) > 1.5 { dismiss() }  // Settings closed
            } else if now.timeIntervalSince(started) > 8 {
                dismiss()  // nothing to drop on
            }
            return
        }
        lastSeen = now
        settingsFrame = window
        let front = NSWorkspace.shared.frontmostApplication?.bundleIdentifier
        guard front == Self.settingsBundle || model.phase == .dragging else { hide(); return }
        place(over: window)
    }

    private func hide() {
        card?.orderOut(nil)
        overlay?.orderOut(nil)
    }

    private func place(over window: CGRect) {
        guard let card, let overlay else { return }
        let size = PermissionGuideCard.panel
        let cardFrame = PermissionGuideLayout.cardPanel(size: size, margin: PermissionGuideCard.margin, in: window)
        let pane = PermissionGuideLayout.pane(of: window)
        if card.frame != cardFrame { card.setFrame(cardFrame, display: false) }
        if overlay.frame != pane { overlay.setFrame(pane, display: false) }
        let chipCentre = CGPoint(x: cardFrame.midX, y: cardFrame.maxY - PermissionGuideCard.margin - PermissionGuideCard.chip.height / 2)
        let from = CGPoint(x: chipCentre.x - pane.minX, y: pane.maxY - chipCentre.y)
        let to = CGPoint(x: pane.width / 2, y: (pane.height * 0.36).rounded())
        let pill = CGPoint(x: pane.width / 2, y: (pane.height * 0.22).rounded())
        if model.ghostFrom != from { model.ghostFrom = from }
        if model.ghostTo != to { model.ghostTo = to }
        if model.pill != pill { model.pill = pill }
        if !overlay.isVisible { overlay.orderFrontRegardless() }
        if !card.isVisible { card.orderFrontRegardless() }
    }

    private func makePanels() {
        if card != nil { return }
        let o = GuidePanel(size: PermissionGuideLayout.pane(of: CGRect(x: 0, y: 0, width: 722, height: 640)).size)
        o.ignoresMouseEvents = true
        o.contentView = NSHostingView(rootView: PermissionGuideOverlay(model: model))
        overlay = o
        let c = GuidePanel(size: PermissionGuideCard.panel)
        c.contentView = FirstClickHostingView(rootView: PermissionGuideCard(
            model: model,
            canDrop: { [weak self] p in self?.canDrop(at: p) ?? false },
            began: { [weak self] in self?.model.phase = .dragging },
            ended: { [weak self] dropped, point in
                guard let self, self.model.phase == .dragging else { return }
                self.model.phase = dropped ? .dropped : .waiting
                self.lastCheck = .distantPast  // look for the grant on the next tick
                if !dropped, self.canDrop(at: point) {
                    // Let go over Settings and refused (another layout, an older macOS):
                    // have macOS list Freefall and point at its switch instead.
                    self.model.dropRefused = true
                    self.fallBack()
                }
            },
            close: { [weak self] in self?.dismiss() }))
        card = c
    }

    /// The Settings window in AppKit screen coordinates. Window bounds need no
    /// Screen Recording permission; only titles would.
    static func findSettingsWindow() -> CGRect? {
        guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: settingsBundle).first,
              let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]
        else { return nil }
        let windows: [PermissionGuideLayout.Window] = info.compactMap { w in
            guard let pid = w[kCGWindowOwnerPID as String] as? Int32,
                  let layer = w[kCGWindowLayer as String] as? Int,
                  let b = w[kCGWindowBounds as String] as? NSDictionary,
                  let r = CGRect(dictionaryRepresentation: b) else { return nil }
            return .init(pid: pid, layer: layer, quartzBounds: r)
        }
        guard let q = PermissionGuideLayout.settingsWindow(in: windows, pid: app.processIdentifier),
              let main = NSScreen.screens.first else { return nil }
        return PermissionGuideLayout.appKitRect(fromQuartz: q, mainScreenHeight: main.frame.height)
    }
}

/// macOS asks for a permission by itself (the keystroke tap, Screen Recording, Accessibility),
/// and its alert's Open System Settings button goes straight to the list. Whenever System
/// Settings comes forward while Freefall still misses a permission and no card is up, the
/// card for it appears, as if Freefall's own button had been clicked (`PermissionWatch.card`).
final class PermissionWatcher {
    static let shared = PermissionWatcher()
    private var observer: NSObjectProtocol?
    private var look: Timer?

    func install() {
        guard observer == nil else { return }
        observer = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
        ) { [weak self] n in
            let app = n.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            guard app?.bundleIdentifier == PermissionGuide.settingsBundle else { return }
            self?.settingsCameForward()
        }
    }

    /// Settings opens on its last page and then moves to the one asked for, so the title
    /// is read a few times over two seconds, while Settings stays in front.
    private func settingsCameForward() {
        look?.invalidate()
        guard !PermissionGuide.shared.isActive, PermissionKind.allCases.contains(where: { !$0.granted }) else { return }
        let until = Date().addingTimeInterval(2)
        let t = Timer(timeInterval: 0.3, repeats: true) { t in
            guard NSWorkspace.shared.frontmostApplication?.bundleIdentifier == PermissionGuide.settingsBundle,
                  !PermissionGuide.shared.isActive, Date() <= until else { t.invalidate(); return }
            // Freefall reads the title with Accessibility or Screen Recording; with neither,
            // the first missing permission is guided and Settings is taken to its page.
            let readable = AXIsProcessTrusted() || CGPreflightScreenCaptureAccess()
            let title = Self.paneTitle()
            if readable && title == nil { return }  // the window is still coming up
            if let kind = PermissionWatch.card(granted: { $0.granted }, paneTitle: readable ? title : nil, showing: false) {
                t.invalidate()
                PermissionsModel.open(kind.rawValue)
            } else if !readable {
                t.invalidate()
            }
            // Readable but not Freefall's page: Settings may still be moving to the one
            // macOS asked for, so look again until the time is up.
        }
        RunLoop.main.add(t, forMode: .common)
        look = t
    }

    /// The Settings window's title: through Accessibility, or the window list with
    /// Screen Recording. Nil when Freefall has neither.
    static func paneTitle() -> String? {
        guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: PermissionGuide.settingsBundle).first
        else { return nil }
        let pid = app.processIdentifier
        if AXIsProcessTrusted() {
            let ax = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(ax, 0.25)
            let node = AXNode(ax)
            if let w = node.attr(kAXFocusedWindowAttribute) ?? node.attr(kAXMainWindowAttribute),
               CFGetTypeID(w) == AXUIElementGetTypeID() {
                let title = AXNode(w as! AXUIElement).title
                if !title.isEmpty { return title }
            }
        }
        if CGPreflightScreenCaptureAccess(),
           let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] {
            let named = info.filter { ($0[kCGWindowOwnerPID as String] as? Int32) == pid && ($0[kCGWindowLayer as String] as? Int) == 0 }
                .compactMap { $0[kCGWindowName as String] as? String }
                .filter { !$0.isEmpty }
            if let first = named.first { return first }
        }
        return nil
    }
}

/// A clear panel above normal windows that never takes focus from System Settings.
final class GuidePanel: NSPanel {
    init(size: CGSize) {
        super.init(contentRect: NSRect(origin: .zero, size: size), styleMask: [.borderless, .nonactivatingPanel],
                   backing: .buffered, defer: false)
        level = .floating
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        isReleasedWhenClosed = false
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle, .transient]
        // Shows in screen recordings and screenshots, so a walkthrough can show the card.
        // Freefall's own capture already leaves its windows out of the model's frames.
        sharingType = .readOnly
    }
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

/// Clicks land on the first try, though Freefall is not the active app.
final class FirstClickHostingView<Content: View>: NSHostingView<Content> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

// MARK: - Views

/// Freefall as a row of the list: the icon macOS shows there, the name, and grip dots.
struct GuideChip: View {
    var granted = false
    var grip = true

    static let icon: NSImage = {
        let i = NSWorkspace.shared.icon(forFile: Bundle.main.bundlePath)
        i.size = NSSize(width: 64, height: 64)
        return i
    }()

    var body: some View {
        HStack(spacing: 10) {
            Image(nsImage: Self.icon).resizable().frame(width: 28, height: 28)
            Text("Freefall").font(.system(size: 14, weight: .semibold)).foregroundStyle(P.ink)
            Spacer(minLength: 0)
            if granted {
                Image(systemName: "checkmark.circle.fill").font(.system(size: 16)).foregroundStyle(P.landed)
            } else if grip {
                GripDots()
            }
        }
        .padding(.leading, 10)
        .padding(.trailing, 12)
        .frame(width: PermissionGuideCard.chip.width, height: PermissionGuideCard.chip.height)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(P.surface))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(P.hairlineStrong, lineWidth: 0.5))
        .shadow(color: .black.opacity(0.12), radius: 6, y: 2)
    }
}

struct GripDots: View {
    var body: some View {
        HStack(spacing: 3) {
            ForEach(0..<2, id: \.self) { _ in
                VStack(spacing: 3) {
                    ForEach(0..<3, id: \.self) { _ in Circle().fill(P.ink3).frame(width: 3, height: 3) }
                }
            }
        }
        .accessibilityHidden(true)
    }
}

/// The card under the list: the chip on top, what to do, why, and which step this is.
struct PermissionGuideCard: View {
    @ObservedObject var model: PermissionGuideModel
    let canDrop: (NSPoint) -> Bool
    let began: () -> Void
    let ended: (Bool, NSPoint) -> Void
    let close: () -> Void

    static let card = CGSize(width: 272, height: 106)
    static let chip = CGSize(width: 176, height: 46)
    /// Clear border around the card for its shadow.
    static let margin: CGFloat = 22
    static var panel: CGSize { CGSize(width: card.width + 2 * margin, height: card.height + chip.height / 2 + 2 * margin) }

    var title: String {
        switch model.phase {
        case .granted: return model.kind.done
        case .dragging: return "Drop it anywhere in the list"
        case .dropped: return "Freefall is in the list"
        case .waiting: return model.dragsIn ? "Drag this into the list above" : "Switch Freefall on in the list above"
        }
    }

    var subtitle: String? {
        switch model.phase {
        case .granted, .dragging: return nil
        case .dropped: return model.kind.afterDrop
        case .waiting: return model.kind.why
        }
    }

    var body: some View {
        ZStack(alignment: .top) {
            VStack(spacing: 3) {
                Text(title).font(.system(size: 14, weight: .semibold)).foregroundStyle(P.ink)
                if let s = subtitle {
                    Text(s).font(.system(size: 12)).foregroundStyle(P.ink2)
                }
                Spacer(minLength: 0)
                dots
            }
            .multilineTextAlignment(.center)
            .lineLimit(1)
            .minimumScaleFactor(0.85)
            .padding(.top, Self.chip.height / 2 + 13)
            .padding(.bottom, 11)
            .padding(.horizontal, 20)
            .frame(width: Self.card.width, height: Self.card.height)
            .floatingSurface(RoundedRectangle(cornerRadius: 22, style: .continuous), material: .regularMaterial)
            .overlay(alignment: .topTrailing) { closeButton }
            .padding(.top, Self.chip.height / 2)
            chipSlot
        }
        .frame(width: Self.card.width, height: Self.card.height + Self.chip.height / 2)
        .padding(Self.margin)
        .animation(.easeOut(duration: Theme.Duration.base), value: model.phase)
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder var chipSlot: some View {
        if model.phase == .granted {
            GuideChip(granted: true)
        } else if !model.dragsIn {
            GuideChip(grip: false)
        } else {
            // One drag source throughout: it must outlive the drag it started.
            DragSource(url: Bundle.main.bundleURL, canDrop: canDrop, began: began, ended: ended) {
                if model.phase == .dragging { leftBehind } else { GuideChip() }
            }
            .frame(width: Self.chip.width, height: Self.chip.height)
            .accessibilityElement()
            .accessibilityLabel("Freefall. Drag into the list above.")
        }
    }

    /// What stays on the card while the chip is out on the pointer.
    var leftBehind: some View {
        RoundedRectangle(cornerRadius: 12, style: .continuous)
            .strokeBorder(P.ink3.opacity(0.6), style: StrokeStyle(lineWidth: 1.2, dash: [5, 4]))
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(P.surface.opacity(0.45)))
            .overlay(GuideChip().opacity(0.3).shadow(radius: 0))
            .frame(width: Self.chip.width, height: Self.chip.height)
    }

    var dots: some View {
        HStack(spacing: 6) {
            ForEach(PermissionKind.allCases, id: \.self) { k in
                Circle().fill(k == model.kind ? P.ink2 : P.hairlineStrong).frame(width: 6, height: 6)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(stepLabel)
    }

    var stepLabel: String {
        let all = PermissionKind.allCases
        let i = (all.firstIndex(of: model.kind) ?? 0) + 1
        return "Permission \(i) of \(all.count)"
    }

    var closeButton: some View {
        Button(action: close) {
            Image(systemName: "xmark").font(.system(size: 10, weight: .bold)).foregroundStyle(P.ink2)
                .frame(width: 22, height: 22)
                .background(Circle().fill(P.surfaceSunken))
        }
        .buttonStyle(.plain)
        .padding(9)
        .accessibilityLabel("Close")
    }
}

/// Over the list: a ghost of Freefall's row rising from the card into the list and
/// switching on, on a loop while nothing happens; "Drop here" while a drag is on.
struct PermissionGuideOverlay: View {
    @ObservedObject var model: PermissionGuideModel
    static let period = 3.0

    var body: some View {
        ZStack(alignment: .topLeading) {
            Color.clear
            if model.phase == .waiting && model.dragsIn && !Theme.Motion.reduce {
                TimelineView(.animation) { ctx in
                    let t = ctx.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: Self.period) / Self.period
                    ghost(at: t)
                }
            }
            if model.phase == .dragging {
                Text("Drop here")
                    .font(.system(size: 13, weight: .semibold)).foregroundStyle(.white)
                    .padding(.horizontal, 14).frame(height: 28)
                    .background(Capsule().fill(Color.accentColor))
                    .shadow(color: .black.opacity(0.15), radius: 4, y: 2)
                    .fixedSize()
                    .position(model.pill)
                    .transition(.opacity.combined(with: .scale(scale: 0.9)))
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .animation(.easeOut(duration: Theme.Duration.fast), value: model.phase)
    }

    /// The loop: appear on the chip (0 to 0.12), rise (to 0.55), switch on (to 0.75), fade (to 0.92), rest.
    func ghost(at t: Double) -> some View {
        func ease(_ x: Double) -> Double { x < 0.5 ? 2 * x * x : 1 - pow(-2 * x + 2, 2) / 2 }
        func span(_ a: Double, _ b: Double) -> Double { min(1, max(0, (t - a) / (b - a))) }
        let move = ease(span(0.12, 0.55))
        let opacity = t < 0.12 ? span(0, 0.12) : t < 0.75 ? 1 : 1 - span(0.75, 0.92)
        let on = span(0.58, 0.68)
        let p = CGPoint(x: model.ghostFrom.x + (model.ghostTo.x - model.ghostFrom.x) * move,
                        y: model.ghostFrom.y + (model.ghostTo.y - model.ghostFrom.y) * move)
        return HStack(spacing: 10) {
            Image(nsImage: GuideChip.icon).resizable().frame(width: 26, height: 26)
            ZStack {
                Capsule().fill(P.hairlineStrong)
                Capsule().fill(Color.accentColor).opacity(on)
                Circle().fill(.white).frame(width: 16, height: 16)
                    .shadow(color: .black.opacity(0.15), radius: 1, y: 0.5)
                    .offset(x: -7 + 14 * on)
            }
            .frame(width: 34, height: 20)
        }
        .padding(.horizontal, 12)
        .frame(height: 46)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(P.surface))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(Color.accentColor.opacity(0.55), lineWidth: 2))
        .shadow(color: .black.opacity(0.14), radius: 8, y: 3)
        .scaleEffect(0.92 + 0.08 * move)
        .opacity(opacity)
        .position(p)
        .accessibilityHidden(true)
    }
}

/// Starts an AppKit drag of a file URL from a SwiftUI view, and says when it starts,
/// whether something took the drop, and where it was let go.
struct DragSource<Content: View>: NSViewRepresentable {
    let url: URL
    let canDrop: (NSPoint) -> Bool
    let began: () -> Void
    let ended: (Bool, NSPoint) -> Void
    @ViewBuilder let content: () -> Content

    func makeNSView(context: Context) -> DragSourceView {
        let v = DragSourceView(root: AnyView(content()))
        updateNSView(v, context: context)
        return v
    }

    func updateNSView(_ v: DragSourceView, context: Context) {
        v.host.rootView = AnyView(content())
        v.url = url
        v.canDrop = canDrop
        v.began = began
        v.ended = ended
    }
}

final class DragSourceView: NSView, NSDraggingSource {
    let host: NSHostingView<AnyView>
    var url = Bundle.main.bundleURL
    var canDrop: (NSPoint) -> Bool = { _ in false }
    var began: () -> Void = {}
    var ended: (Bool, NSPoint) -> Void = { _, _ in }
    private var down: NSEvent?

    init(root: AnyView) {
        host = NSHostingView(rootView: root)
        super.init(frame: .zero)
        host.translatesAutoresizingMaskIntoConstraints = false
        addSubview(host)
        NSLayoutConstraint.activate([
            host.leadingAnchor.constraint(equalTo: leadingAnchor), host.trailingAnchor.constraint(equalTo: trailingAnchor),
            host.topAnchor.constraint(equalTo: topAnchor), host.bottomAnchor.constraint(equalTo: bottomAnchor),
        ])
    }

    required init?(coder: NSCoder) { nil }

    // The whole chip is the handle; the hosted view inside never sees the mouse.
    override func hitTest(_ point: NSPoint) -> NSView? { frame.contains(point) ? self : nil }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func resetCursorRects() { addCursorRect(bounds, cursor: .openHand) }
    override func mouseDown(with event: NSEvent) { down = event }

    override func mouseDragged(with event: NSEvent) {
        guard let down else { return }
        self.down = nil
        let item = NSDraggingItem(pasteboardWriter: url as NSURL)
        item.setDraggingFrame(bounds, contents: snapshot())
        let session = beginDraggingSession(with: [item], event: down, source: self)
        session.animatesToStartingPositionsOnCancelOrFail = true
    }

    func snapshot() -> NSImage? {
        let r = ImageRenderer(content: host.rootView.frame(width: bounds.width, height: bounds.height))
        r.scale = window?.backingScaleFactor ?? 2
        return r.nsImage
    }

    func draggingSession(_ session: NSDraggingSession, sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation {
        guard context == .outsideApplication, canDrop(session.draggingLocation) else { return [] }
        return [.copy, .link, .generic]
    }

    func draggingSession(_ session: NSDraggingSession, willBeginAt screenPoint: NSPoint) { began() }

    func draggingSession(_ session: NSDraggingSession, endedAt screenPoint: NSPoint, operation: NSDragOperation) {
        ended(operation != [], screenPoint)
    }
}
