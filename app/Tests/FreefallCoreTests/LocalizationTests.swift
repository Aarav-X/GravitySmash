import Foundation
import Testing
@testable import FreefallCore

@Suite struct LocalizationTests {
    private static func placeholders(in template: String) -> Set<String> {
        var found: Set<String> = []
        var i = template.startIndex
        while i < template.endIndex {
            if template[i] == "{",
               let close = template[template.index(after: i)...].firstIndex(of: "}") {
                let name = String(template[template.index(after: i)..<close])
                if !name.isEmpty, name.allSatisfy({ $0.isLetter || $0.isNumber || $0 == "_" }) {
                    found.insert(name)
                }
                i = template.index(after: close)
                continue
            }
            i = template.index(after: i)
        }
        return found
    }

    @Test func everyLocaleMatchesEnglishKeysAndPlaceholders() {
        let en = L10n.table(for: .en)
        #expect(!en.isEmpty)
        for locale in AppLocale.allCases where locale != .en {
            let table = L10n.table(for: locale)
            let missing = Set(en.keys).subtracting(table.keys)
            let extra = Set(table.keys).subtracting(en.keys)
            #expect(missing.isEmpty, "\(locale.rawValue) missing keys: \(missing.sorted())")
            #expect(extra.isEmpty, "\(locale.rawValue) extra keys: \(extra.sorted())")
            for (key, enValue) in en {
                let value = table[key] ?? ""
                #expect(!value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                        "\(locale.rawValue) empty translation for \(key)")
                #expect(Self.placeholders(in: value) == Self.placeholders(in: enValue),
                        "\(locale.rawValue) placeholder mismatch for \(key)")
            }
        }
    }

    @Test func localeParsingAndPrecedence() {
        #expect(AppLocale.parse("en") == .en)
        #expect(AppLocale.parse("en_US.UTF-8") == .en)
        #expect(AppLocale.parse("C") == .en)
        #expect(AppLocale.parse("zh") == .zhHans)
        #expect(AppLocale.parse("zh-CN") == .zhHans)
        #expect(AppLocale.parse("zh_CN.UTF-8") == .zhHans)
        #expect(AppLocale.parse("zh-Hans-CN") == .zhHans)
        #expect(AppLocale.parse("zh-TW") == .zhHans)
        #expect(AppLocale.parse("fr-FR") == nil)

        // Explicit stored value overrides env and OS languages.
        #expect(AppLocale.resolve(stored: "en", preferredLanguages: ["zh-Hans-CN"], env: ["FREEFALL_UI_LANGUAGE": "zh-CN"]) == .en)
        #expect(AppLocale.resolve(stored: "zh-CN", preferredLanguages: ["en-US"], env: ["FREEFALL_UI_LANGUAGE": "en"]) == .zhHans)

        // Auto falls back: FREEFALL_UI_LANGUAGE > FREEFALL_LANG > preferredLanguages > en.
        #expect(AppLocale.resolve(stored: "auto", preferredLanguages: ["en-US"],
                                  env: ["FREEFALL_UI_LANGUAGE": "zh-CN", "FREEFALL_LANG": "en"]) == .zhHans)
        #expect(AppLocale.resolve(stored: "auto", preferredLanguages: ["en-US"],
                                  env: ["FREEFALL_LANG": "zh_CN.UTF-8"]) == .zhHans)
        #expect(AppLocale.resolve(stored: "auto", preferredLanguages: ["zh-Hans-CN", "en-US"], env: [:]) == .zhHans)
        #expect(AppLocale.resolve(stored: "auto", preferredLanguages: ["fr-FR", "de-DE"], env: [:]) == .en)
    }

    @Test func singlePassInterpolationDoesNotReExpandValues() {
        let out = L10n.interpolate("Hello {a} and {b}", args: ["a": "{b}", "b": "world"])
        #expect(out == "Hello {b} and world")
    }

    @Test func chineseDisclosureAndNoticesRenderCleanly() {
        let firstRun = Disclosure.firstRun(recipients: ["OpenAI", "Google"], voiceLocal: false, memoryOn: true, locale: .zhHans)
        #expect(firstRun.contains("OpenAI和Google"))
        #expect(firstRun.contains("~/.freefall"))

        let title = Disclosure.menuBarTitle(capture: .screen, targetApp: nil, recipients: ["OpenAI"], active: true, locale: .zhHans)
        #expect(title == "屏幕 → OpenAI")

        let notice = CompanionNotice.reconnecting(reason: "timeout", attempt: 1, of: 5, locale: .zhHans)
        #expect(notice.short.count <= CompanionNotice.limit)
        #expect(notice.full.contains("1 / 5"))

        let offer = ModelChoice.offer(provider: "Demo", chatgpt: .missing, keySaved: { _ in false }, locale: .zhHans)
        #expect(offer?.title == "选择真实模型")
        #expect(Freefall.instantExamples(in: .zhHans).contains("向下滚动"))
    }
}
