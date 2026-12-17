import Testing
@testable import FreefallClient

@Suite struct AccentColorTests {
    @Test func parsesHashAndBareHex() {
        #expect(Theme.parseAccentHex("#00D4FF") == 0x00D4FF)
        #expect(Theme.parseAccentHex("00d4ff") == 0x00D4FF)
        #expect(Theme.parseAccentHex("  #FF6233 \n") == 0xFF6233)
    }

    @Test func rejectsAnythingElse() {
        #expect(Theme.parseAccentHex(nil) == nil)
        #expect(Theme.parseAccentHex("") == nil)
        #expect(Theme.parseAccentHex("#00D4F") == nil)
        #expect(Theme.parseAccentHex("#00D4FF80") == nil)
        #expect(Theme.parseAccentHex("cyan") == nil)
        #expect(Theme.parseAccentHex("#GG0000") == nil)
    }

    @Test func keyIsStable() {
        #expect(Theme.accentKey == "accentColor")
    }
}
