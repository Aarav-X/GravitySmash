import AppKit
import FreefallClient
import FreefallCore
import SwiftUI

/// "Freefall is ready": what a launch shows instead of setup when everything
/// setup would set is already in place (SetupReadiness). Top right under the
/// menu bar; it never takes focus, and fades after a few seconds or on a click.
struct ReadyNoteView: View {
    let talk: Shortcut

    var body: some View {
        HStack(alignment: .center, spacing: 12) {
            DropMark(size: 18)
            VStack(alignment: .leading, spacing: 2) {
                Text("Freefall is ready").font(T.headline).foregroundStyle(P.ink)
                Text(SetupReadiness.talkLine(talk)).font(T.callout).foregroundStyle(P.ink2)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 16).padding(.vertical, 12)
        .frame(width: 300)
        .floatingSurface(RoundedRectangle(cornerRadius: Theme.Radius.popover))
        .padding(ReadyNote.margin)  // room for the shadow, and the gap to the menu bar and screen edge
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(SetupReadiness.spoken(talk))
    }
}

/// A panel that is never key or main: showing it leaves the focus where it was.
/// Any click on it dismisses it.
final class ReadyNotePanel: NSPanel {
    var clicked: () -> Void = {}

    init(content: NSView) {
        super.init(contentRect: NSRect(origin: .zero, size: content.fittingSize),
                   styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false  // the card draws its own
        level = .statusBar
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        contentView = content
        setAccessibilityLabel("Freefall is ready")
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    override func sendEvent(_ event: NSEvent) {
        if event.type == .leftMouseDown || event.type == .rightMouseDown {
            clicked()
            return
        }
        super.sendEvent(event)
    }
}

final class ReadyNote {
    /// How long the note stays before it fades.
    static let seconds: TimeInterval = 5
    /// Around the card, inside the panel.
    static let margin: CGFloat = 12
    private var panel: ReadyNotePanel?
    private var fadeWork: DispatchWorkItem?

    /// The panel's origin: its top-right corner on the top-right corner of
    /// the area under the menu bar (the card sits `margin` inside it).
    static func origin(size: CGSize, visibleFrame: CGRect) -> CGPoint {
        CGPoint(x: visibleFrame.maxX - size.width, y: visibleFrame.maxY - size.height)
    }

    /// Shows the note with the talk shortcut from Settings. `fadesAfter` nil keeps it (screenshots).
    @discardableResult
    func show(talk: Shortcut, screen: NSScreen? = NSScreen.main, fadesAfter: TimeInterval? = ReadyNote.seconds) -> NSPanel {
        dismiss(animated: false)
        let host = NSHostingView(rootView: ReadyNoteView(talk: talk))
        host.setFrameSize(host.fittingSize)
        let p = ReadyNotePanel(content: host)
        p.clicked = { [weak self] in self?.dismiss() }
        if let screen {
            p.setFrameOrigin(Self.origin(size: p.frame.size, visibleFrame: screen.visibleFrame))
        }
        p.alphaValue = 0
        p.orderFrontRegardless()
        NSAnimationContext.runAnimationGroup { c in
            c.duration = Theme.Duration.base
            p.animator().alphaValue = 1
        }
        panel = p
        if let fadesAfter {
            let work = DispatchWorkItem { [weak self] in self?.dismiss() }
            fadeWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + fadesAfter, execute: work)
        }
        return p
    }

    func dismiss(animated: Bool = true) {
        fadeWork?.cancel()
        fadeWork = nil
        guard let p = panel else { return }
        panel = nil
        p.clicked = {}
        guard animated else { return p.orderOut(nil) }
        NSAnimationContext.runAnimationGroup { c in
            c.duration = Theme.Duration.slow
            p.animator().alphaValue = 0
        } completionHandler: {
            p.orderOut(nil)
        }
    }
}
