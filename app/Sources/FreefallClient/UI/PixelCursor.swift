import CoreGraphics
import Foundation

/// One immutable sprite per appearance. The first dark pixel is the click hotspot.
enum PixelCursor {
    private static let ink: UInt32 = 0x1E2340
    private static let pink: UInt32 = 0xFF6FB5
    private static let blue: UInt32 = 0x9BD7FF
    private static let mint: UInt32 = 0x9DF0CF
    private static let arrow = [
        "##",
        "#W#",
        "#WF#",
        "#WFF#",
        "#WFFF#",
        "#WFFFF#",
        "#WFFFFF#",
        "#FFFF####",
        "#FF#FF#",
        "#F# #FF#",
        "##  #FF#",
        "     ##"
    ]

    private static let idle = render(pink)
    private static let working = render(pink, ["  #  ", "  ## ", "#####", "  ## ", "  #  "])
    private static let thinking = render(blue, ["# # #"])
    private static let paused = render(0xFFD54A, ["## ##", "## ##", "## ##", "## ##", "## ##"])
    private static let done = render(mint, ["    #", "   ##", "# ## ", "###  ", " #   "])
    private static let error = render(0xB4302A, ["##", "##", "##", "  ", "##"])
    private static let listening = [
        render(blue, ["     ", "     ", "# # #", "     ", "     "]),
        render(blue, ["     ", "  #  ", "# # #", "  #  ", "     "]),
        render(blue, ["  #  ", "# # #", "# # #", "# # #", "  #  "])
    ]

    static func image(for state: BuddyState, micLevel: Double = 0) -> CGImage {
        switch state {
        case .idle: return idle
        case .working: return working
        case .thinking: return thinking
        case .paused, .waiting: return paused
        case .done: return done
        case .error: return error
        case .listening: return listening[micLevel > 0.55 ? 2 : micLevel > 0.1 ? 1 : 0]
        }
    }

    private static func render(_ fill: UInt32, _ badge: [String] = []) -> CGImage {
        let size = 28
        var pixels = [UInt32](repeating: 0, count: size * size)
        func paint(_ rows: [String], x: Int, y: Int) {
            for (row, line) in rows.enumerated() {
                for (col, symbol) in line.enumerated() where symbol != " " {
                    let rgb = symbol == "#" ? ink : symbol == "W" ? 0xFFFFFF : fill
                    let start = (y + 2 * row) * size + x + 2 * col
                    for i in [start, start + 1, start + size, start + size + 1] {
                        pixels[i] = 0xFF000000 | rgb
                    }
                }
            }
        }
        paint(arrow, x: Int(Theme.Buddy.tip.x), y: Int(Theme.Buddy.tip.y))
        paint(badge, x: 22 - (badge.first?.count ?? 0), y: 7 - badge.count)
        // One white pixel outside the ink keeps the silhouette readable on dark windows.
        for i in pixels.indices where pixels[i] == (0xFF000000 | ink) {
            for j in [i - size, i - 1, i + 1, i + size] where pixels[j] == 0 {
                pixels[j] = 0xFFFFFFFF
            }
        }
        let bytes = pixels.withUnsafeBytes { Data($0) }
        return CGImage(width: size, height: size, bitsPerComponent: 8, bitsPerPixel: 32,
                       bytesPerRow: size * 4, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                       bitmapInfo: [.byteOrder32Little, CGBitmapInfo(rawValue: CGImageAlphaInfo.premultipliedFirst.rawValue)],
                       provider: CGDataProvider(data: bytes as CFData)!, decode: nil,
                       shouldInterpolate: false, intent: .defaultIntent)!
    }
}
