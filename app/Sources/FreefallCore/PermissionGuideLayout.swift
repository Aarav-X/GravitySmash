import CoreGraphics
import Foundation

/// Where the permission guide sits, worked out from the System Settings window.
/// Rects are in AppKit screen coordinates (origin at the bottom left of the main
/// display) unless a name says Quartz (origin at its top left, y going down).
public enum PermissionGuideLayout {
    /// System Settings' sidebar width; the privacy list sits to its right.
    public static let sidebar: CGFloat = 222
    /// Below this width System Settings has no sidebar beside the list.
    public static let sidebarFrom: CGFloat = 560
    /// Height of the Settings window's title bar.
    public static let titleBar: CGFloat = 52
    /// Gap between the card's bottom edge and the window's bottom edge.
    public static let bottomInset: CGFloat = 24

    /// One on-screen window, as CGWindowListCopyWindowInfo describes it.
    public struct Window: Equatable {
        public var pid: Int32
        public var layer: Int
        public var quartzBounds: CGRect

        public init(pid: Int32, layer: Int, quartzBounds: CGRect) {
            self.pid = pid
            self.layer = layer
            self.quartzBounds = quartzBounds
        }
    }

    /// The Settings window: the largest normal-level window `pid` shows.
    /// Sheets and popovers are smaller, menus sit on other levels.
    public static func settingsWindow(in windows: [Window], pid: Int32) -> CGRect? {
        windows
            .filter { $0.pid == pid && $0.layer == 0 && $0.quartzBounds.width >= 300 && $0.quartzBounds.height >= 200 }
            .max { $0.quartzBounds.width * $0.quartzBounds.height < $1.quartzBounds.width * $1.quartzBounds.height }?
            .quartzBounds
    }

    /// Quartz screen coordinates to AppKit ones.
    public static func appKitRect(fromQuartz r: CGRect, mainScreenHeight h: CGFloat) -> CGRect {
        CGRect(x: r.minX, y: h - r.maxY, width: r.width, height: r.height)
    }

    /// The pane right of the sidebar and below the title bar, where the app list is.
    public static func pane(of window: CGRect) -> CGRect {
        let side = window.width >= sidebarFrom ? sidebar : 0
        return CGRect(x: window.minX + side, y: window.minY,
                      width: window.width - side, height: max(0, window.height - titleBar))
    }

    /// The card's panel: centred on the pane, its visible card `bottomInset` above
    /// the window's bottom edge. `margin` is the clear border the panel keeps
    /// around the card for its shadow.
    public static func cardPanel(size: CGSize, margin: CGFloat, in window: CGRect) -> CGRect {
        let p = pane(of: window)
        return CGRect(x: (p.midX - size.width / 2).rounded(), y: window.minY + bottomInset - margin,
                      width: size.width, height: size.height)
    }
}
