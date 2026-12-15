import Foundation
import Testing

@Suite struct LocalizationTests {
    private var resourcesDir: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()  // FreefallAppTests
            .deletingLastPathComponent()  // Tests
            .deletingLastPathComponent()  // app
            .appendingPathComponent("Resources", isDirectory: true)
    }

    @Test func zhHansStringsTablesParseAndCoverCoreUI() throws {
        let zhDir = resourcesDir.appendingPathComponent("zh-Hans.lproj", isDirectory: true)
        let localizable = try #require(
            NSDictionary(contentsOf: zhDir.appendingPathComponent("Localizable.strings")) as? [String: String]
        )
        for key in ["Settings", "Models", "Voice", "Shortcuts", "Privacy", "Dry-run", "Background", "Drive", "Guide", "Quit"] {
            let value = try #require(localizable[key], "missing zh-Hans translation for \(key)")
            #expect(!value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }

        let infoPlist = try #require(
            NSDictionary(contentsOf: zhDir.appendingPathComponent("InfoPlist.strings")) as? [String: String]
        )
        for key in ["NSScreenCaptureUsageDescription", "NSMicrophoneUsageDescription", "NSAccessibilityUsageDescription"] {
            let value = try #require(infoPlist[key], "missing zh-Hans InfoPlist translation for \(key)")
            #expect(!value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
    }
}
