import Foundation

/// Looks up user-facing copy in this module's string table.
/// The key is the English source, so a missing entry still shows that wording.
enum L10n {
    static func tr(_ key: String) -> String {
        Bundle.module.localizedString(forKey: key, value: key, table: nil)
    }

    static func format(_ key: String, _ args: CVarArg...) -> String {
        // No locale: keep the same digits and decimal point as String(format:)
        // and string interpolation already used (no thousands separators).
        String(format: tr(key), arguments: args)
    }
}
