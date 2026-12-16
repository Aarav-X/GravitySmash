import AppKit
import Combine
import SwiftUI

/// An accessory window that leaves typing and focus with the app underneath.
final class FloatingMicPanel: NSPanel {
    private static let savedFrame = "Freefall Floating Microphone"
    static let size = NSSize(width: 118, height: 42)

    init(state: AppState, openCommands: @escaping () -> Void, hide: @escaping () -> Void) {
        super.init(contentRect: NSRect(origin: .zero, size: Self.size),
                   styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        title = "Freefall microphone"
        setAccessibilityLabel(title)
        level = .floating
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        isReleasedWhenClosed = false
        hidesOnDeactivate = false
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        sharingType = .none
        contentView = MicHost(rootView: FloatingMicView(state: state, openCommands: openCommands, hide: hide))
        let restored = setFrameUsingName(Self.savedFrame)
        if !restored || !NSScreen.screens.contains(where: { $0.visibleFrame.contains(frame) }),
           let screen = NSScreen.main {
            setFrameOrigin(NSPoint(x: screen.visibleFrame.maxX - Self.size.width - 20,
                                   y: screen.visibleFrame.minY + 24))
        }
        setFrameAutosaveName(Self.savedFrame)
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

private final class MicHost: NSHostingView<FloatingMicView> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

private struct MicGrip: NSViewRepresentable {
    final class Handle: NSImageView {
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
        override func mouseDown(with event: NSEvent) { window?.performDrag(with: event) }
        override func resetCursorRects() { addCursorRect(bounds, cursor: .openHand) }
    }

    func makeNSView(context: Context) -> Handle {
        let view = Handle()
        view.image = NSImage(systemSymbolName: "circle.grid.2x3.fill", accessibilityDescription: nil)
        view.contentTintColor = .secondaryLabelColor
        view.toolTip = "Drag to move the microphone"
        view.setAccessibilityElement(false)
        return view
    }
    func updateNSView(_ nsView: Handle, context: Context) {}
}

struct FloatingMicView: View {
    @ObservedObject var state: AppState
    let openCommands: () -> Void
    let hide: () -> Void
    @ViewState private var level = 0.0

    var body: some View {
        HStack(spacing: 0) {
            Button {
                state.toggleFloatingMic()
            } label: {
                HStack(spacing: 6) {
                    ZStack {
                        Circle().fill(state.listening || state.live ? P.canopy : P.surfaceSunken)
                        Image(systemName: state.listening || state.live ? "mic.fill" : "mic.slash.fill")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(state.listening || state.live ? Color.white : P.ink2)
                    }.frame(width: 27, height: 27)
                    Text(state.floatingMicLabel).font(T.label).foregroundStyle(P.ink)
                        .lineLimit(1).minimumScaleFactor(0.8)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(state.floatingMicAction)
            .accessibilityValue(state.floatingMicLabel)
            .help(state.floatingMicHelp)
            MicGrip().frame(width: 19).padding(.trailing, 4)
        }
        .padding(3)
        .background(.regularMaterial, in: Capsule())
        .overlay {
            Capsule().strokeBorder(state.listening ? P.canopy.opacity(0.35 + level * 0.65) : P.hairlineStrong,
                                   lineWidth: state.listening ? 1 + level * 2 : 0.7)
                .allowsHitTesting(false)
        }
        .frame(width: FloatingMicPanel.size.width, height: FloatingMicPanel.size.height)
        .contextMenu {
            Button("Open command window", action: openCommands)
            Button("Hide floating mic", action: hide)
        }
        .onReceive(state.inputLevel.throttle(for: .milliseconds(90), scheduler: RunLoop.main, latest: true)) {
            if level != $0 { level = $0 }
        }
    }
}
