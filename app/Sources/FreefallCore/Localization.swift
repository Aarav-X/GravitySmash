import Foundation

/// Supported UI locales for the macOS app and shared Swift core.
///
/// Catalogs live under `Sources/FreefallCore/Locales/` as static dictionaries so
/// localization works identically across `swift build`, `swift test`,
/// `app/scripts/bundle.sh`, and signed `.dmg` bundles without relying on an
/// external SwiftPM resource bundle, and supports live language switching
/// without restarting the app.
public enum AppLocale: String, CaseIterable, Codable, Equatable, Sendable {
    case en = "en"
    case zhHans = "zh-CN"

    /// Endonym shown in language pickers so users can always recognise their own language.
    public var nativeName: String {
        switch self {
        case .en: return "English"
        case .zhHans: return "简体中文"
        }
    }

    /// Normalize a locale tag (BCP-47 or POSIX, e.g. `zh_CN.UTF-8`, `zh-Hans-CN`, `en_US`)
    /// into a supported `AppLocale`, or `nil` when unrecognized.
    public static func parse(_ raw: String?) -> AppLocale? {
        guard let raw else { return nil }
        var tag = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !tag.isEmpty else { return nil }
        if let dot = tag.firstIndex(of: ".") { tag = String(tag[..<dot]) }
        if let at = tag.firstIndex(of: "@") { tag = String(tag[..<at]) }
        tag = tag.replacingOccurrences(of: "_", with: "-").lowercased()
        if tag == "c" || tag == "posix" { return .en }
        if tag == "en" || tag.hasPrefix("en-") { return .en }
        if tag == "zh" || tag.hasPrefix("zh-") { return .zhHans }
        return nil
    }

    /// Resolve the active locale using the same precedence as the Python and Rust layers:
    /// explicit stored choice (`en` / `zh-CN`) > `FREEFALL_UI_LANGUAGE` > `FREEFALL_LANG`
    /// > macOS `preferredLanguages` > `en`.
    public static func resolve(
        stored: String?,
        preferredLanguages: [String] = Locale.preferredLanguages,
        env: [String: String] = ProcessInfo.processInfo.environment
    ) -> AppLocale {
        if let stored {
            let trimmed = stored.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty, trimmed.lowercased() != AppLanguageChoice.auto.rawValue,
               let explicit = parse(trimmed) {
                return explicit
            }
        }
        for key in ["FREEFALL_UI_LANGUAGE", "FREEFALL_LANG"] {
            if let value = env[key], let matched = parse(value) {
                return matched
            }
        }
        for lang in preferredLanguages {
            if let matched = parse(lang) {
                return matched
            }
        }
        return .en
    }
}

/// User-selectable language setting persisted in `UserDefaults` (`"uiLanguage"`).
public enum AppLanguageChoice: String, CaseIterable, Equatable, Sendable, Identifiable {
    case auto = "auto"
    case en = "en"
    case zhHans = "zh-CN"

    public var id: String { rawValue }

    /// Normalize any stored string into a valid persisted option (`"auto"`, `"en"`, `"zh-CN"`).
    public static func normalizeStored(_ raw: String?) -> String {
        guard let raw else { return auto.rawValue }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty || trimmed.lowercased() == auto.rawValue {
            return auto.rawValue
        }
        return AppLocale.parse(trimmed)?.rawValue ?? auto.rawValue
    }

    public func title(in locale: AppLocale) -> String {
        switch self {
        case .auto: return L10n.string("settings.language.auto", locale: locale)
        case .en: return AppLocale.en.nativeName
        case .zhHans: return AppLocale.zhHans.nativeName
        }
    }
}

/// Lightweight lookup and `{placeholder}` formatter for `AppLocale` catalogs.
public enum L10n {
    public static func table(for locale: AppLocale) -> [String: String] {
        switch locale {
        case .en: return LocaleEn.strings
        case .zhHans: return LocaleZhHans.strings
        }
    }

    /// Look up `key` in `locale`, falling back to English and finally the key itself.
    public static func string(_ key: String, locale: AppLocale = .en) -> String {
        table(for: locale)[key] ?? LocaleEn.strings[key] ?? key
    }

    /// Look up `key` and perform single-pass `{name}` placeholder substitution.
    public static func format(_ key: String, _ args: [String: String], locale: AppLocale = .en) -> String {
        interpolate(string(key, locale: locale), args: args)
    }

    /// Single-pass `{name}` substitution so replacement values containing braces are never re-expanded.
    static func interpolate(_ template: String, args: [String: String]) -> String {
        guard !args.isEmpty, template.contains("{") else { return template }
        var out = ""
        out.reserveCapacity(template.count)
        var i = template.startIndex
        while i < template.endIndex {
            if template[i] == "{",
               let close = template[template.index(after: i)...].firstIndex(of: "}") {
                let name = String(template[template.index(after: i)..<close])
                if let value = args[name] {
                    out.append(value)
                    i = template.index(after: close)
                    continue
                }
            }
            out.append(template[i])
            i = template.index(after: i)
        }
        return out
    }
}
