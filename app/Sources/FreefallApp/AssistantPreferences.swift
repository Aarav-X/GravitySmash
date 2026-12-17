import Foundation

/// The microphone switch itself deliberately never persists.
struct AssistantPreferences: Codable, Equatable {
    var phrase = "Yo Chat"
    var seconds = 15
    var edge = 1280
    var excluded: [String] = []

    static var file: URL {
        Bundle.main.bundleURL.resolvingSymlinksInPath().deletingLastPathComponent()
            .appendingPathComponent("config/voice.json")
    }

    static func load(from file: URL) throws -> Self {
        guard FileManager.default.fileExists(atPath: file.path) else { return Self() }
        let p = try JSONDecoder().decode(Self.self, from: Data(contentsOf: file))
        guard ["Yo Chat", "Hey Chat"].contains(p.phrase), [5, 15, 30].contains(p.seconds),
              [1024, 1280].contains(p.edge) else { throw CocoaError(.fileReadCorruptFile) }
        return p
    }

    func save(to file: URL) throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        try encoder.encode(self).write(to: file, options: .atomic)
    }

    func excludes(_ name: String?) -> Bool {
        guard let name else { return false }
        return excluded.contains { $0.caseInsensitiveCompare(name) == .orderedSame }
    }
}
