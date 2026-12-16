import Foundation

/// Looks up English UI copy in the app bundle's Localizable.strings.
/// SwiftUI's own `Text("...")`, `Button("...")` and `.help("...")` take a
/// LocalizedStringKey and localize from the main bundle by themselves; this is
/// for titles the app builds as plain String values or hands to AppKit.
public enum L10n {
    public static func string(_ key: String) -> String {
        Bundle.main.localizedString(forKey: key, value: key, table: nil)
    }
}
