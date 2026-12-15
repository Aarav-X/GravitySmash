import AppKit
import FreefallCore
import SwiftUI

extension CustomServer {
    var liveNotice: String {
        let local = URL(string: baseURL)?.host.map { Disclosure.isLoopback(host: $0) } ?? false
        let whereTo = local ? "on this Mac (\(recipient))" : "on another machine (\(recipient))"
        return "The speech server \(whereTo) will transcribe background speech, too. Freefall does not save audio. Press Esc twice or click Stop Live to stop listening."
    }
}

/// Independent of the popover, the menu bar and the optional buddy.
struct LiveIndicator: View {
    @ObservedObject var state: AppState

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: "mic.fill").foregroundStyle(.orange)
            Text(state.liveReady ? "Freefall is listening" : "Starting Freefall Live…").font(.headline)
            Button("Stop Live") { state.setLive(false) }
                .help("Stop listening (Esc twice)")
        }
        .padding(10)
        .background(.regularMaterial, in: Capsule())
        .fixedSize()
    }

    @MainActor static func make(state: AppState) -> NSPanel {
        let view = NSHostingView(rootView: LiveIndicator(state: state))
        let panel = NSPanel(contentRect: NSRect(origin: .zero, size: view.fittingSize),
                            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.title = "Freefall Live"
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hidesOnDeactivate = false
        panel.isMovableByWindowBackground = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.contentView = view
        if let frame = NSScreen.main?.visibleFrame {
            panel.setFrameTopLeftPoint(NSPoint(x: frame.midX - panel.frame.width / 2, y: frame.maxY - 12))
        }
        return panel
    }
}
