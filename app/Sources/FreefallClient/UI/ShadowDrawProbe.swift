import AppKit
import SwiftUI

/// Transparent marker for the first draw of a voice command's progress label.
/// No caption text, accessibility events or input interception.
struct ShadowDrawProbe: NSViewRepresentable {
    let request: String
    func makeNSView(context: Context) -> Marker { Marker() }
    func updateNSView(_ view: Marker, context: Context) {
        if view.request != request {
            view.request = request
            view.needsDisplay = true
        }
    }

    final class Marker: NSView {
        var request = ""
        private var recorded = ""
        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func draw(_ dirtyRect: NSRect) {
            guard recorded != request, request.count == 32, request.allSatisfy({ $0.isHexDigit }),
                  window?.isVisible == true, !isHiddenOrHasHiddenAncestor,
                  Bundle.main.object(forInfoDictionaryKey: "FreefallSparkModel") != nil else { return }
            recorded = request
            let stamp = Date().timeIntervalSince1970
            let id = request
            DispatchQueue.global(qos: .utility).async {
                let folder = Bundle.main.bundleURL.deletingLastPathComponent()
                    .appendingPathComponent("logs/shadow100")
                let url = folder.appendingPathComponent(id + ".draw")
                try? Data(String(stamp).utf8).write(to: url, options: .withoutOverwriting)
            }
        }
    }
}
