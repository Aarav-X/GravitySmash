import Foundation

/// Simplified Chinese localization shared by the app, overlay and core models.
///
/// English source text is the lookup key. There is one Chinese resource, so
/// other system languages fall back to English without extra tables.
public enum L10n {
    public static let currentLanguage: String = {
        if let requested = ProcessInfo.processInfo.environment["FREEFALL_LANGUAGE"], !requested.isEmpty {
            return normalized(requested)
        }
        if isRunningTests { return "en" }
        if let preferred = Locale.preferredLanguages.first, normalized(preferred) == "zh-Hans" { return "zh-Hans" }
        return "en"
    }()

    private static let isRunningTests: Bool = {
        if ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil { return true }
        let name = ProcessInfo.processInfo.processName.lowercased()
        if name.contains("swiftpm-testing-helper") || name.contains("packagetests") || name.contains("xctest") {
            return true
        }
        return Bundle.main.bundleURL.path.contains("swiftpm-testing-helper")
    }()

    private static let resourceBundle: Bundle = {
        let name = "Freefall_FreefallCore.bundle"
        if let resources = Bundle.main.resourceURL?.appendingPathComponent(name), let bundle = Bundle(url: resources) {
            return bundle
        }
        return Bundle.module
    }()

    private static let translations: [String: String] = {
        guard let lproj = resourceBundle.url(forResource: "zh-Hans", withExtension: "lproj"),
              let table = NSDictionary(contentsOfFile: lproj.appendingPathComponent("Localizable.strings").path)
                as? [String: String]
        else { return [:] }
        return table
    }()

    private static func normalized(_ language: String) -> String {
        let id = language.lowercased().replacingOccurrences(of: "_", with: "-")
        if id == "zh" || id == "zh-hans" || id.hasPrefix("zh-hans-")
            || id == "zh-cn" || id == "zh-sg" || id.hasPrefix("zh-chs") {
            return "zh-Hans"
        }
        return "en"
    }

    public static func text(_ key: String, language: String? = nil) -> String {
        let selected = normalized(language ?? currentLanguage)
        guard selected == "zh-Hans" else { return key }
        return translations[key] ?? key
    }

    public static func formatted(_ key: String, language: String? = nil, arguments: [CVarArg]) -> String {
        let selected = normalized(language ?? currentLanguage)
        let format = text(key, language: selected)
        return String(format: format, arguments: arguments)
    }

    public static func format(_ key: String, language: String? = nil, _ arguments: CVarArg...) -> String {
        formatted(key, language: language, arguments: arguments)
    }
}

/// Localize a user-visible English source string.
public func L(_ key: String) -> String {
    L10n.text(key)
}

/// Localize a format string and substitute its arguments.
public func Lf(_ key: String, _ arguments: CVarArg...) -> String {
    L10n.formatted(key, arguments: arguments)
}
