import Foundation
import Testing
@testable import FreefallCore

private func isIgnored(_ outcome: AppLink.Outcome) -> Bool {
    if case .ignored = outcome { return true }
    return false
}

@Suite struct AppLinkTests {
    @Test func parsesAskLinkWithEncodedSpaces() {
        #expect(AppLink.parse("freefall://ask?text=open%20my%20calendar")
            == .ask(AppLink.Ask(text: "open my calendar")))
    }

    @Test func decodesUnicodeAndReservedCharacters() {
        #expect(AppLink.parse("freefall://ask?text=caf%C3%A9%20%E2%9C%93")
            == .ask(AppLink.Ask(text: "café ✓")))
        #expect(AppLink.parse("freefall://ask?text=a%26b%3Dc")
            == .ask(AppLink.Ask(text: "a&b=c")))
        #expect(AppLink.parse(URL(string: "freefall://ask?text=open%20my%20calendar")!)
            == .ask(AppLink.Ask(text: "open my calendar")))
    }

    @Test func trimsOuterWhitespaceAndKeepsInnerText() {
        #expect(AppLink.parse("freefall://ask?text=%20%20open%20my%20calendar%0A")
            == .ask(AppLink.Ask(text: "open my calendar")))
    }

    @Test(arguments: [
        "freefall://ask",
        "freefall://ask?text",
        "freefall://ask?text=",
        "freefall://ask?text=%20%20%0A",
    ])
    func missingOrEmptyTextIsIgnored(_ link: String) {
        #expect(isIgnored(AppLink.parse(link)))
    }

    @Test func malformedURLsAreIgnoredSafely() {
        #expect(isIgnored(AppLink.parse("")))
        #expect(isIgnored(AppLink.parse("not a link")))
        #expect(isIgnored(AppLink.parse("http://[bad")))
        #expect(isIgnored(AppLink.parse("freefall://ask?text=%FF")))
        #expect(isIgnored(AppLink.parse("freefall://")))
    }

    @Test func unknownHostsAndPathsAreIgnored() {
        #expect(AppLink.parse("freefall://other?text=hello") == .ignored("unknown host"))
        #expect(AppLink.parse("freefall://ask/run?text=hello") == .ignored("unknown path"))
        #expect(AppLink.parse("freefall://ask/other?text=hello") == .ignored("unknown path"))
        #expect(AppLink.parse("freefall:ask?text=hello") == .ignored("missing host"))
        #expect(AppLink.parse("https://example.com/ask?text=hello") == .ignored("unsupported scheme"))
    }

    @Test func schemeAndHostAreCaseInsensitiveAndRootPathWorks() {
        #expect(AppLink.parse("FREEFALL://ASK?text=hello") == .ask(AppLink.Ask(text: "hello")))
        #expect(AppLink.parse("freefall://ask/?text=hello") == .ask(AppLink.Ask(text: "hello")))
    }

    @Test func unknownParametersAreIgnoredAndReported() {
        let outcome = AppLink.parse("freefall://ask?text=open%20calendar&mode=drive&run=1")
        #expect(outcome == .ask(AppLink.Ask(text: "open calendar", ignoredParameters: ["mode", "run"])))
        guard case .ask(let ask) = outcome else {
            Issue.record("expected an ask request")
            return
        }
        #expect(ask.notes == ["ignored link parameters: mode, run"])
    }

    @Test func unknownParametersAloneDoNotFillTheField() {
        #expect(isIgnored(AppLink.parse("freefall://ask?mode=drive&run=1")))
    }

    @Test func longTextIsCappedSafely() {
        let long = String(repeating: "é", count: AppLink.maxTextLength + 25)
        let encoded = long.addingPercentEncoding(withAllowedCharacters: .alphanumerics)!
        let outcome = AppLink.parse("freefall://ask?text=\(encoded)")
        guard case .ask(let ask) = outcome else {
            Issue.record("expected a capped ask request")
            return
        }
        #expect(ask.text.count == AppLink.maxTextLength)
        #expect(ask.text == String(long.prefix(AppLink.maxTextLength)))
        #expect(ask.truncated)
        #expect(ask.notes == ["link text truncated to 500 characters"])
    }

    @Test func controlAndFormatCharactersCollapseToOneVisibleLine() {
        // Newlines, tabs and other controls become spaces; line and paragraph
        // separators too; format characters (bidi overrides, zero-width, BOM)
        // are dropped; space runs collapse. Nothing hidden can ride along.
        let link = "freefall://ask?text=open%0Amy%0D%09calendar%E2%80%A8then%E2%80%A9email%E2%80%AE%20%20%E2%81%A6%E2%80%8B%EF%BB%BFnow"
        let outcome = AppLink.parse(link)
        guard case .ask(let ask) = outcome else {
            Issue.record("expected an ask request, got \(outcome)")
            return
        }
        #expect(ask.text == "open my calendar then email now")
        for scalar in ask.text.unicodeScalars {
            #expect(scalar.properties.generalCategory != .control)
            #expect(scalar.properties.generalCategory != .format)
            #expect(scalar.value != 0x2028 && scalar.value != 0x2029)
        }
        #expect(!ask.text.contains("  "))
    }

    @Test func hugeLinkIsCutToTheCapAndFlagged() {
        let huge = String(repeating: "a", count: 100_000)
        let encoded = huge.addingPercentEncoding(withAllowedCharacters: .alphanumerics)!
        let outcome = AppLink.parse("freefall://ask?text=\(encoded)")
        guard case .ask(let ask) = outcome else {
            Issue.record("expected a capped ask request")
            return
        }
        #expect(ask.text.count == AppLink.maxTextLength)
        #expect(ask.truncated)
    }

    @Test func plusDecodesAsSpaceButEscapedPlusStays() {
        #expect(AppLink.parse("freefall://ask?text=open+calendar") == .ask(AppLink.Ask(text: "open calendar")))
        #expect(AppLink.parse("freefall://ask?text=a%2Bb") == .ask(AppLink.Ask(text: "a+b")))
        #expect(AppLink.parse("freefall://ask?text=a%20b+c") == .ask(AppLink.Ask(text: "a b c")))
    }

    @Test func parsingOnlyReturnsDataAndNeverExecutesTheRequest() {
        // AppLink is pure Foundation code with no access to AppState, sessions or
        // executors. A link that reads like a command comes back as plain text
        // for the field; an ignored link does not even return its text.
        let outcome = AppLink.parse("freefall://ask?text=click%20100%20100&run=1")
        #expect(outcome == .ask(AppLink.Ask(text: "click 100 100", ignoredParameters: ["run"])))
        #expect(AppLink.parse("freefall://run?text=click%20100%20100") == .ignored("unknown host"))
    }
}
