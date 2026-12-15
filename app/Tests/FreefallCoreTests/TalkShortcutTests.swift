import Foundation
import Testing
@testable import FreefallCore

@Test func talkShortcutPresetsAreValidAndDistinct() {
    let shortcuts = Freefall.talkShortcuts
    #expect(!shortcuts.isEmpty)
    #expect(Set(shortcuts.map(\.id)).count == shortcuts.count)
    #expect(shortcuts[0].id == "control-space")
    #expect(shortcuts[0].display == "⌃Space")
    #expect(shortcuts.allSatisfy { $0.keyCode == 49 && $0.modifiers != 0 })
    #expect(shortcuts.allSatisfy { !$0.display.isEmpty && !$0.words.isEmpty })
}

@Test func selectedTalkShortcutResolutionMatchesDefinition() {
    let definition = Freefall.talkShortcutDefinition
    let expected = Freefall.talkShortcuts.first { $0.id == Freefall.talkShortcutID } ?? Freefall.talkShortcuts[0]
    #expect(definition == expected)
    #expect(Freefall.talkShortcut == definition.display)
    #expect(Freefall.talkShortcutWords == definition.words)
}
