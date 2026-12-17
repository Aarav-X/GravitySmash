import CoreGraphics
import Testing
@testable import FreefallClient

struct PixelCursorTests {
    @Test func fixedTipAndCachedSprites() throws {
        let tip = Theme.Buddy.tip
        for state in BuddyState.allCases {
            let image = PixelCursor.image(for: state)
            #expect(image === PixelCursor.image(for: state))
            #expect(image.width == 28 && image.height == 28 && !image.shouldInterpolate)
            let data = try #require(image.dataProvider?.data)
            let bytes = try #require(CFDataGetBytePtr(data))
            let offset = Int(tip.y) * image.bytesPerRow + Int(tip.x) * 4
            #expect(Array(UnsafeBufferPointer(start: bytes + offset, count: 4)) == [0x40, 0x23, 0x1E, 0xFF])
            #expect(bytes[3] == 0)
        }
    }

    @Test func primaryAndVoiceColours() throws {
        for state in [BuddyState.idle, .working, .listening, .thinking] {
            let image = PixelCursor.image(for: state)
            let data = try #require(image.dataProvider?.data)
            let bytes = try #require(CFDataGetBytePtr(data))
            let tip = Theme.Buddy.tip
            let offset = (Int(tip.y) + 4) * image.bytesPerRow + (Int(tip.x) + 4) * 4
            let pink = state == .idle || state == .working
            let bgra: [UInt8] = pink ? [0xB5, 0x6F, 0xFF, 0xFF] : [0xFF, 0xD7, 0x9B, 0xFF]
            #expect(Array(UnsafeBufferPointer(start: bytes + offset, count: 4)) == bgra)
        }
    }

    @Test func micLevelUsesBoundedSprites() {
        let quiet = PixelCursor.image(for: .listening)
        let loud = PixelCursor.image(for: .listening, micLevel: 1)
        #expect(quiet !== loud)
        #expect(loud === PixelCursor.image(for: .listening, micLevel: 0.9))
        #expect(quiet === PixelCursor.image(for: .listening, micLevel: .nan))
    }

    @Test func shortAndLongTripsLandAtTheRequestedPoint() {
        for (distance, duration) in [(0.0, 0.09), (10, 0.09), (900, 0.15), (8000, 0.22)] {
            let target = CGPoint(x: -distance, y: 0)
            let flight = Flight.plan(from: .zero, to: target, at: 3)
            #expect(abs(flight.duration * Theme.Buddy.speed.factor - duration) < 0.0001)
            #expect(flight.pose(at: 3).point == .zero)
            #expect(flight.pose(at: 3 + flight.duration + 0.001).point == target)
            #expect(flight.trail(at: 3 + flight.duration / 2).isEmpty)
        }
    }
}
