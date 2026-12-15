import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

@Suite struct ApplicationNamesTests {
    /// Metadata only. The test bundles contain no executable.
    private func writeApp(in directory: URL, alias: String) throws -> URL {
        let url = directory.appendingPathComponent("\(UUID()).app")
        let tag = try #require(Locale.availableIdentifiers.first { $0.count == 2 && !Locale.preferredLanguages.contains($0) })
        let resources = url.appendingPathComponent("Contents/Resources/\(tag).lproj")
        try FileManager.default.createDirectory(at: resources, withIntermediateDirectories: true)
        let info = ["CFBundleIdentifier": "example.\(url.deletingPathExtension().lastPathComponent)",
                    "CFBundleName": UUID().uuidString, "CFBundlePackageType": "APPL"]
        try PropertyListSerialization.data(fromPropertyList: info, format: .xml, options: 0)
            .write(to: url.appendingPathComponent("Contents/Info.plist"))
        try PropertyListSerialization.data(fromPropertyList: ["CFBundleDisplayName": alias], format: .xml, options: 0)
            .write(to: resources.appendingPathComponent("InfoPlist.strings"))
        return url
    }

    @Test func exactLocalizedNameResolvesOnlyOneBundle() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        let name = "Δ42 Tools"
        let first = try writeApp(in: dir, alias: name)
        let id = try #require(Bundle(url: first)?.bundleIdentifier)
        func resolve(_ query: String) -> OpenTarget? {
            ApplicationNames.installed(query, directories: [dir.path])
        }
        func path(_ query: String) -> String? {
            guard case .app(let path) = resolve(query) else { return nil }
            return URL(fileURLWithPath: path).resolvingSymlinksInPath().path
        }
        let expected = first.resolvingSymlinksInPath().path
        #expect(path("  " + name.lowercased()) == expected)
        #expect(resolve("Tools") == nil)
        #expect(resolve("CFBundleDisplayName") == nil)
        #expect(resolve("../" + name) == nil)
        _ = try writeApp(in: dir, alias: name)
        #expect(resolve(name) == nil)
        #expect(path(id) == expected)
    }
}
