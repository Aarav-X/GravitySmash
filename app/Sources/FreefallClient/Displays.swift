import AppKit
import CoreGraphics
import FreefallCore

public enum Displays {
    /// Active displays in Quartz global points, main display first.
    public static func all() -> [DisplayGeometry] {
        var count: UInt32 = 0
        CGGetActiveDisplayList(0, nil, &count)
        var ids = [CGDirectDisplayID](repeating: 0, count: Int(count))
        CGGetActiveDisplayList(count, &ids, &count)
        let main = CGMainDisplayID()
        return ids.sorted { a, _ in a == main }.map(geometry(for:))
    }

    public static func geometry(for id: CGDirectDisplayID) -> DisplayGeometry {
        let b = CGDisplayBounds(id)
        var scale = 1.0
        if let mode = CGDisplayCopyDisplayMode(id), mode.width > 0 {
            scale = Double(mode.pixelWidth) / Double(mode.width)
        }
        return DisplayGeometry(id: id, x: b.origin.x, y: b.origin.y, widthPt: b.width, heightPt: b.height, scale: scale)
    }

    public static var main: DisplayGeometry { geometry(for: CGMainDisplayID()) }

    public static func containing(_ p: CGPoint) -> DisplayGeometry? { all().first { $0.contains(p.x, p.y) } }

    /// Keyboard navigation and opening another app can leave the pointer on the old display.
    static func active(in screens: [DisplayGeometry], window: CGRect?, pointer: CGPoint) -> UInt32? {
        var best: UInt32?
        var area: CGFloat = 0
        if let window {
            for d in screens {
                let overlap = window.intersection(CGRect(x: d.x, y: d.y, width: d.widthPt, height: d.heightPt))
                if !overlap.isNull, overlap.width * overlap.height > area {
                    best = d.id
                    area = overlap.width * overlap.height
                }
            }
        }
        return best ?? screens.first { $0.contains(pointer.x, pointer.y) }?.id ?? screens.first?.id
    }

    static func active(front: NSRunningApplication?, pointer: CGPoint) -> UInt32? {
        let screens = all()
        guard screens.count > 1 else { return screens.first?.id }
        let window = front.flatMap { ScreenCapturer.windowBounds(pid: $0.processIdentifier).first }
        return active(in: screens, window: window.map { CGRect(x: $0.x, y: $0.y, width: $0.w, height: $0.h) },
                      pointer: pointer)
    }

    /// Mapping for a frame of the given display, with the default long-edge cap.
    public static func mapping(for d: DisplayGeometry, maxEdge: Int = 1280) -> Mapping {
        let (w, h) = Mapping.frameSize(widthPt: d.widthPt, heightPt: d.heightPt, scale: d.scale, maxEdge: maxEdge)
        return Mapping(shotW: w, shotH: h, display: d)
    }

    public static func info(_ d: DisplayGeometry) -> DisplayInfo {
        DisplayInfo(id: d.id, widthPt: d.widthPt, heightPt: d.heightPt, scale: d.scale, originX: d.x, originY: d.y)
    }

    /// The NSScreen for a display id.
    public static func screen(for id: CGDirectDisplayID) -> NSScreen? {
        NSScreen.screens.first {
            ($0.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value == id
        }
    }

    /// Quartz global (top-left origin) -> AppKit global (bottom-left of the main screen).
    public static func toAppKit(_ p: CGPoint) -> CGPoint {
        let mainH = CGDisplayBounds(CGMainDisplayID()).height
        return CGPoint(x: p.x, y: mainH - p.y)
    }

    public static var pointer: CGPoint { CGEvent(source: nil)?.location ?? .zero }
}
