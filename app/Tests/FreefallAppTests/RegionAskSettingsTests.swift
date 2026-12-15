import Foundation
import FreefallClient
import FreefallCore
import Testing
@testable import FreefallApp

@MainActor
@Test func askRegionShortcutDefaultsOffAndNotifiesRegistrationOnChange() {
    let state = onboardingState()
    #expect(state.companion.askRegion == nil)
    var registrations = 0
    state.shortcutsChanged = { registrations += 1 }
    let chosen = Shortcut("option+cmd+a")!
    state.companion.askRegion = chosen
    #expect(registrations == 1 && state.companion.askRegion == chosen)
    state.companion.askRegion = nil
    #expect(registrations == 2 && state.companion.askRegion == nil)
}

@MainActor
@Test func askRegionWaitsForDisclosureAndStopClearsQueuedRegion() {
    let state = onboardingState()
    state.consent = Disclosure.Consent()  // disclosure not accepted yet
    var disclosureShown = 0
    state.showDisclosure = { disclosureShown += 1 }
    let crop = RegionCrop.Rendered(
        jpeg: Data([0xFF, 0xD8, 0xFF, 0xD9]),
        width: 100,
        height: 80,
        display: DisplayGeometry(id: 1, x: 10, y: 20, widthPt: 100, heightPt: 80, scale: 1)
    )
    state.askRegion("what is this?", crop: crop)
    #expect(disclosureShown == 1 && state.needsDisclosure && state.pendingRegion.count == 1)
    #expect(state.status == .off)
    state.stop()
    #expect(state.pendingRegion.isEmpty)
}
