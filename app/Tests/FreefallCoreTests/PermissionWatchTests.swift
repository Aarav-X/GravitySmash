import Testing
@testable import FreefallCore

@Suite struct PermissionWatchTests {
    typealias K = PermissionKind

    func granted(_ allowed: Set<K>) -> (K) -> Bool { { allowed.contains($0) } }

    @Test func fourPermissionsInSetupOrder() {
        #expect(K.allCases == [.accessibility, .screen, .microphone, .inputMonitoring])
        #expect(K.allCases.map(\.name) == ["Accessibility", "Screen Recording", "Microphone", "Input Monitoring"])
        #expect(K.inputMonitoring.rawValue == "Privacy_ListenEvent")
        #expect(K.inputMonitoring.settingsURL == "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent")
        #expect(K.inputMonitoring.takesDrop && K.screen.takesDrop && K.accessibility.takesDrop && !K.microphone.takesDrop)
    }

    @Test func paneTitlesNameTheirPermission() {
        #expect(K.forPaneTitle("Input Monitoring") == .inputMonitoring)
        #expect(K.forPaneTitle("Screen & System Audio Recording") == .screen)
        #expect(K.forPaneTitle("Screen Recording") == .screen)
        #expect(K.forPaneTitle(" accessibility ") == .accessibility)
        #expect(K.forPaneTitle("Microphone") == .microphone)
        #expect(K.forPaneTitle("Wi‑Fi") == nil)
        #expect(K.forPaneTitle("Privacy & Security") == nil)
    }

    @Test func noCardWhenEverythingIsAllowed() {
        let all = granted(Set(K.allCases))
        #expect(PermissionWatch.card(granted: all, paneTitle: nil, showing: false) == nil)
        #expect(PermissionWatch.card(granted: all, paneTitle: "Input Monitoring", showing: false) == nil)
        #expect(PermissionWatch.card(granted: all, paneTitle: "Wi‑Fi", showing: false) == nil)
    }

    @Test func noSecondCardWhileOneIsUp() {
        #expect(PermissionWatch.card(granted: granted([]), paneTitle: nil, showing: true) == nil)
        #expect(PermissionWatch.card(granted: granted([]), paneTitle: "Accessibility", showing: true) == nil)
    }

    @Test func unreadableTitleGuidesTheFirstMissingInSetupOrder() {
        #expect(PermissionWatch.card(granted: granted([]), paneTitle: nil, showing: false) == .accessibility)
        #expect(PermissionWatch.card(granted: granted([.accessibility]), paneTitle: nil, showing: false) == .screen)
        #expect(PermissionWatch.card(granted: granted([.accessibility, .screen]), paneTitle: nil, showing: false) == .microphone)
        #expect(PermissionWatch.card(granted: granted([.accessibility, .screen, .microphone]), paneTitle: nil, showing: false)
            == .inputMonitoring)
        #expect(PermissionWatch.card(granted: granted([.screen, .microphone]), paneTitle: nil, showing: false) == .accessibility)
    }

    @Test func readableTitleGuidesThePageMacOSOpened() {
        // The keystroke tap asked first: Settings is on Input Monitoring though Accessibility is missing too.
        #expect(PermissionWatch.card(granted: granted([.screen]), paneTitle: "Input Monitoring", showing: false) == .inputMonitoring)
        #expect(PermissionWatch.card(granted: granted([.accessibility]), paneTitle: "Screen & System Audio Recording",
                                     showing: false) == .screen)
        #expect(PermissionWatch.card(granted: granted([.screen]), paneTitle: "Accessibility", showing: false) == .accessibility)
    }

    @Test func readableTitleOfAnotherPageShowsNoCard() {
        let some = granted([.accessibility, .microphone])
        #expect(PermissionWatch.card(granted: some, paneTitle: "Wi‑Fi", showing: false) == nil)
        #expect(PermissionWatch.card(granted: some, paneTitle: "Privacy & Security", showing: false) == nil)
        // A page Freefall is already allowed on.
        #expect(PermissionWatch.card(granted: some, paneTitle: "Accessibility", showing: false) == nil)
    }
}
