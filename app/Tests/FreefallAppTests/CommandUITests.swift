import CoreGraphics
import Testing
@testable import FreefallApp

@Suite struct CommandUITests {
    let screen = CGRect(x: 0, y: 0, width: 1470, height: 956)

    @Test func usesPopoverWhenStatusItemIsVisibleOnScreen() {
        let button = CGRect(x: 1180, y: 924, width: 28, height: 32)
        #expect(CommandUI.presentation(buttonFrame: button, screenFrame: screen, windowVisible: true) == .popover)
    }

    @Test func fallsBackToFloatingWindowWhenStatusItemIsHiddenOrClipped() {
        let button = CGRect(x: 1180, y: 924, width: 28, height: 32)
        #expect(CommandUI.presentation(buttonFrame: button, screenFrame: screen, windowVisible: false) == .window)
        #expect(CommandUI.presentation(buttonFrame: nil, screenFrame: screen, windowVisible: true) == .window)
        #expect(CommandUI.presentation(buttonFrame: button, screenFrame: nil, windowVisible: true) == .window)
        #expect(CommandUI.presentation(buttonFrame: .zero, screenFrame: screen, windowVisible: true) == .window)
        let offScreen = CGRect(x: -100, y: 924, width: 28, height: 32)
        #expect(CommandUI.presentation(buttonFrame: offScreen, screenFrame: screen, windowVisible: true) == .window)
    }
}
