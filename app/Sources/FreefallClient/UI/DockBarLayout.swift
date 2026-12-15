import CoreGraphics

/// Pure window placement for the floating Dock bar (AppKit bottom-left coordinates).
public enum DockBarLayout {
    public static func frame(visibleFrame: CGRect, barSize: CGSize, bottomGap: CGFloat = 12) -> CGRect {
        let margin: CGFloat = 12
        let w = min(barSize.width, max(160, visibleFrame.width - margin * 2))
        let h = min(barSize.height, max(32, visibleFrame.height - bottomGap * 2))
        let x = min(max(visibleFrame.midX - w / 2, visibleFrame.minX + margin), visibleFrame.maxX - w - margin)
        let y = min(visibleFrame.minY + bottomGap, max(visibleFrame.minY, visibleFrame.maxY - h - margin))
        return CGRect(x: x.rounded(), y: y.rounded(), width: w.rounded(), height: h.rounded())
    }
}
