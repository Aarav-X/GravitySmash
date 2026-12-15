import Darwin
import FreefallCore
import Testing
@testable import FreefallClient

/// Offline selection tests: no accessibility permission, real app or clipboard.
@Suite struct SelectionContextTests {
    private let ownPID = pid_t(42)

    @Test func secureFieldsAreRejectedBeforeTheirTextIsRead() {
        var read = false
        let rejected = SelectionReader.selection(
            role: "AXTextField", subrole: "AXSecureTextField",
            selectedText: { read = true; return "secret" }, app: "Safari")
        #expect(rejected == nil)
        #expect(read == false)

        let secureRole = SelectionReader.selection(
            role: "AXSecureTextField", subrole: "",
            selectedText: { read = true; return "secret" }, app: nil)
        #expect(secureRole == nil)
        #expect(read == false)
    }

    @Test func captureNeverTouchesASecureField() {
        let field = FocusedField(role: "AXTextField", subrole: "AXSecureTextField") {
            Issue.record("a secure field was read")
            return "secret"
        }
        let source = SelectionSource(pid: 7, name: "Safari")
        let selection = SelectionReader.capture(
            targetApp: nil, frontmost: source, lastExternal: nil, ownPID: ownPID,
            focused: { _ in field })
        #expect(selection == nil)
    }

    @Test func shapeTrimsAndCapsWithoutBreakingUnicode() {
        #expect(SelectionReader.shape("  hello \n")?.text == "hello")
        #expect(SelectionReader.shape("  hello \n")?.trimmed == false)
        #expect(SelectionReader.shape("   ") == nil)
        #expect(SelectionReader.shape("") == nil)

        let exact = String(repeating: "a", count: 4000)
        #expect(SelectionReader.shape(exact)?.text == exact)
        #expect(SelectionReader.shape(exact)?.trimmed == false)

        let long = String(repeating: "a", count: 4001)
        let capped = SelectionReader.shape(long)
        #expect(capped?.text.count == 4000)
        #expect(capped?.trimmed == true)

        // One grapheme can hold several Unicode scalars; the wire cap counts
        // scalars, so the shaped string must fit both limits.
        let family = "👨‍👩‍👧‍👦"
        let shaped = SelectionReader.shape(String(repeating: family, count: 1000))
        #expect(shaped?.trimmed == true)
        #expect(shaped?.text.count ?? 0 <= 4000)
        #expect(shaped?.text.unicodeScalars.count ?? 0 <= 4000)
        #expect(shaped?.text.unicodeScalars.last != "\u{200D}")
    }

    @Test func selectionShapesAppNameAndKeepsTextExact() {
        let selection = SelectionReader.selection(
            role: "AXTextField", subrole: "", selectedText: { "  selected words \n" },
            app: "  Safari  ")
        #expect(selection?.text == "selected words")
        #expect(selection?.app == "Safari")
        #expect(selection?.trimmed == nil)

        let noApp = SelectionReader.selection(
            role: "AXTextArea", subrole: "", selectedText: { "words" }, app: "   ")
        #expect(noApp?.app == nil)

        let longApp = SelectionReader.selection(
            role: "AXTextArea", subrole: "", selectedText: { "words" },
            app: String(repeating: "a", count: 300))
        #expect(longApp?.app?.count == 256)

        let emojiApp = SelectionReader.selection(
            role: "AXTextArea", subrole: "", selectedText: { "words" },
            app: String(repeating: "👨‍👩‍👧‍👦", count: 50))
        #expect(emojiApp?.app?.unicodeScalars.count ?? 0 <= 256)
    }

    @Test func appMatchingUsesNameBundleOrPID() {
        let safari = SelectionSource(pid: 7, name: "Safari", bundleID: "com.apple.Safari")
        #expect(SelectionReader.matches(safari, target: "safari"))
        #expect(SelectionReader.matches(safari, target: "com.apple.safari"))
        #expect(SelectionReader.matches(safari, target: "7"))
        #expect(SelectionReader.matches(safari, target: "Safari", targetPID: 7))
        #expect(!SelectionReader.matches(safari, target: "Notes"))
        #expect(!SelectionReader.matches(safari, target: ""))
    }

    @Test func privateModeReadsOnlyTheFocusedTargetApp() {
        let safari = SelectionSource(pid: 7, name: "Safari")
        let notes = SelectionSource(pid: 8, name: "Notes")
        let freefall = SelectionSource(pid: ownPID, name: "Freefall")

        #expect(SelectionReader.source(targetApp: "Safari", frontmost: safari, lastExternal: notes,
                                       ownPID: ownPID) == safari)
        #expect(SelectionReader.source(targetApp: "Safari", frontmost: notes, lastExternal: safari,
                                       ownPID: ownPID) == nil)
        // Freefall in front: the target app was the last external one.
        #expect(SelectionReader.source(targetApp: "Safari", frontmost: freefall, lastExternal: safari,
                                       ownPID: ownPID) == safari)
        #expect(SelectionReader.source(targetApp: "Safari", frontmost: freefall, lastExternal: notes,
                                       ownPID: ownPID) == nil)
    }

    @Test func normalModeUsesTheFrontmostExternalApp() {
        let safari = SelectionSource(pid: 7, name: "Safari")
        let notes = SelectionSource(pid: 8, name: "Notes")
        let freefall = SelectionSource(pid: ownPID, name: "Freefall")

        #expect(SelectionReader.source(targetApp: nil, frontmost: notes, lastExternal: safari,
                                       ownPID: ownPID) == notes)
        #expect(SelectionReader.source(targetApp: nil, frontmost: freefall, lastExternal: safari,
                                       ownPID: ownPID) == safari)
        #expect(SelectionReader.source(targetApp: nil, frontmost: nil, lastExternal: safari,
                                       ownPID: ownPID) == safari)
        #expect(SelectionReader.source(targetApp: nil, frontmost: freefall, lastExternal: freefall,
                                       ownPID: ownPID) == nil)
    }

    @Test func captureUsesTheInjectedFocusedField() {
        let notes = SelectionSource(pid: 8, name: "Notes")
        let field = FocusedField(role: "AXTextArea", subrole: "", selectedText: { "from Notes" })
        let selection = SelectionReader.capture(
            targetApp: nil, frontmost: notes, lastExternal: nil, ownPID: ownPID,
            focused: { pid in
                #expect(pid == 8)
                return field
            })
        #expect(selection == Selection(text: "from Notes", app: "Notes", trimmed: nil))
    }

    @Test func noRelevantAppMeansNoSelectionRead() {
        var read = false
        let selection = SelectionReader.capture(
            targetApp: "Safari", frontmost: nil, lastExternal: nil, ownPID: ownPID,
            focused: { _ in read = true; return nil })
        #expect(selection == nil)
        #expect(read == false)
    }

    @Test func chipFlattensTextAndMarksTrimmed() {
        let selection = Selection(text: "one\n two\tthree", app: "Safari", trimmed: true)
        let chip = SelectionChipModel(selection)
        #expect(chip?.appLabel == "Safari")
        #expect(chip?.preview == "one two three")
        #expect(chip?.trimmed == true)

        let long = SelectionChipModel(Selection(text: String(repeating: "word ", count: 20)))
        #expect(long?.appLabel == "Selected text")
        #expect(long?.preview.hasSuffix("...") == true)
        #expect(long?.preview.count == 39)

        #expect(SelectionChipModel(Selection(text: " \n ")) == nil)
    }
}
