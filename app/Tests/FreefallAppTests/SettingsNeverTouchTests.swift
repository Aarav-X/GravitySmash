import Testing
@testable import FreefallApp

/// Never touch settings copy stays honest about what is not covered yet.
@Test func neverTouchSettingsNamesTheUncoveredPaths() {
    let note = SettingsView.neverTouchLimitations.lowercased()
    #expect(note.contains("global hotkeys"))
    #expect(note.contains("spotlight launches"))
    #expect(note.contains("windows client"))
    #expect(note.contains("freefall-client") && note.contains("cli"))
    #expect(note.contains("not covered yet"))
    #expect(!note.contains("`"))
    #expect(note.contains("menu bar") && note.contains("visible"))
}
