import Foundation
import Testing
@testable import FreefallClient

private struct Catalog: Decodable {
    struct Unit: Decodable {
        let state: String
        let value: String
    }
    struct Translation: Decodable { let stringUnit: Unit }
    struct Entry: Decodable { let localizations: [String: Translation] }
    let sourceLanguage: String
    let strings: [String: Entry]

    static func load(_ name: String) throws -> Catalog {
        let app = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
        let data = try Data(contentsOf: app.appendingPathComponent("Resources/\(name).xcstrings"))
        return try JSONDecoder().decode(Catalog.self, from: data)
    }
}

@Test(arguments: ["Localizable", "InfoPlist"])
func everyShippedLanguageHasEveryString(table: String) throws {
    let catalog = try Catalog.load(table)
    #expect(catalog.sourceLanguage == "en")
    #expect(!catalog.strings.isEmpty)
    for (key, entry) in catalog.strings {
        for language in ["zh-Hans", "zh-Hant"] {
            let unit = try #require(entry.localizations[language]?.stringUnit, "\(table) / \(language) / \(key)")
            #expect(unit.state == "translated", "\(language) / \(key)")
            #expect(!unit.value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, "\(language) / \(key)")
        }
    }
}

// Exercise Foundation lookup and argument reordering without changing the
// test runner's language, opening the app or asking for any permissions.
@Test(arguments: ["zh-Hans", "zh-Hant"])
func confirmationKeepsItsActionAndCountdown(language: String) throws {
    let catalog = try Catalog.load("Localizable")
    let table = catalog.strings.compactMapValues { $0.localizations[language]?.stringUnit.value }
    let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    let folder = directory.appendingPathComponent("\(language).lproj")
    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: directory) }
    let data = try PropertyListSerialization.data(fromPropertyList: table, format: .binary, options: 0)
    try data.write(to: folder.appendingPathComponent("Localizable.strings"))
    let bundle = try #require(Bundle(url: folder))
    let action = "Save CaseSensitive.PDF 100% %@"
    let seconds = 7
    let spoken = BuddyModel.Confirm.prompt(summary: action, seconds: seconds, bundle: bundle)
    #expect(spoken.contains(language == "zh-Hans" ? "7 秒内确认" : "7 秒內確認"))
    #expect(spoken.hasSuffix(action))
    let timer = String(localized: "\(seconds) s left", bundle: bundle)
    #expect(timer == (language == "zh-Hans" ? "剩余 7 秒" : "剩餘 7 秒"))
    let approve = String(localized: "confirmation.now", defaultValue: "Now", bundle: bundle)
    #expect(approve == (language == "zh-Hans" ? "立即执行" : "立即執行"))
    #expect(approve != String(localized: "Now", bundle: bundle))

    let appName = "Safari"
    let recipient = "OpenAI"
    let suffix = ""
    let disclosure = String(localized: "Private: sending only \(appName) to \(recipient)\(suffix)", bundle: bundle)
    #expect(disclosure.contains(recipient))
    #expect(disclosure.hasSuffix(appName))
    let voice = String(localized: "; your voice stays on this Mac", bundle: bundle)
    let local = String(localized: "Private: sending only \(appName) to \(recipient)\(voice)", bundle: bundle)
    #expect(local == disclosure + voice)
    #expect(String(localized: "Untranslated example", bundle: bundle) == "Untranslated example")
}
