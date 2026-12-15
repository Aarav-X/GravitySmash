import AppKit
import Foundation
import Testing
@testable import FreefallApp
@testable import FreefallClient
@testable import FreefallCore

private final class MemoryDefaults: UserDefaults {
    private var values: [String: Any] = [:]
    init() { super.init(suiteName: "freefall.tests.pairing-memory")! }
    override func object(forKey key: String) -> Any? { values[key] }
    override func set(_ value: Any?, forKey key: String) { values[key] = value }
    override func string(forKey key: String) -> String? { values[key] as? String }
    override func bool(forKey key: String) -> Bool { values[key] as? Bool ?? false }
}

@MainActor
@Test func pairingStateAppliesEventsAndStaysOffByDefault() {
    let state = AppState(store: MemoryDefaults())
    #expect(!state.pairingOn && state.pairingDevices.isEmpty && state.pairingURL == nil)
    let on = PairingUpdated(on: true, address: "http://127.0.0.1:51234",
                            pair_url: "http://127.0.0.1:51234/pair#token", expires_in: 600,
                            devices: [PairingDevice(id: "d1", name: "Alice's phone")])
    state.applyPairing(on)
    #expect(state.pairingOn && state.pairingAddress == "http://127.0.0.1:51234")
    #expect(state.pairingURL == "http://127.0.0.1:51234/pair#token" && state.pairingExpiresIn == 600)
    #expect(state.pairingDevices == [PairingDevice(id: "d1", name: "Alice's phone")])
    state.applyPairing(PairingUpdated(on: false))
    #expect(!state.pairingOn && state.pairingURL == nil && state.pairingDevices.isEmpty)

    // Turning it on while not connected asks to connect; turning it off with no session stays off.
    state.status = .connecting
    state.setPairing(true)
    #expect(state.wantsPairing)
    state.session = nil
    state.status = .off
    state.setPairing(false)
    #expect(!state.wantsPairing && !state.pairingOn)
    // A stale on state clears when there is no connected session to ask.
    state.applyPairing(PairingUpdated(on: true, pair_url: "http://127.0.0.1:51234/pair#token"))
    state.status = .connecting
    state.setPairing(false)
    #expect(!state.pairingOn && state.pairingURL == nil)
    state.revokePairingDevice("missing")  // no session: safe no-op
}

@MainActor
@Test func pairingQRCodeRendersTheURL() {
    let image = PairingQR.image("http://127.0.0.1:51234/pair#token")
    #expect(image != nil && image!.size.width > 100 && image!.size.height > 100)
}
