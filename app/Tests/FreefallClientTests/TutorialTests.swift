import CoreGraphics
import Testing
@testable import FreefallClient

@Suite struct TutorialTests {
    @Test func oneClippedPointAtATime() throws {
        let model = BuddyModel()
        let area = [CGRect(x: -400, y: 0, width: 400, height: 300)]
        model.showTutorialPoint(CGPoint(x: -230, y: 40), clip: area, fields: [])
        let first = try #require(model.ink.first)
        #expect(first.clip == area)
        #expect(first.rect.midX == -230)
        #expect(first.until.isInfinite)
        model.showTutorialPoint(CGPoint(x: -90, y: 100), clip: area, fields: [])
        #expect(model.ink.count == 1)
        #expect(model.ink.first?.rect.midX == -90)
        #expect(model.ink.first?.id != first.id)
        model.clearTutorialPoint()
        #expect(model.ink.isEmpty)
    }

    @Test func secureAndOffWindowPointsAreRefused() {
        let model = BuddyModel()
        let window = CGRect(x: 10, y: 10, width: 300, height: 150)
        let field = CGRect(x: 90, y: 80, width: 100, height: 20)
        #expect(!model.showTutorialPoint(CGPoint(x: 80, y: 80), clip: [window], fields: [field]))
        #expect(!model.showTutorialPoint(CGPoint(x: 0, y: 0), clip: [window], fields: []))
        #expect(model.ink.isEmpty)
    }
}
