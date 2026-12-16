import Foundation

/// Look `text` up in the app's string table (the keys are the English source
/// strings) and return the translation, or `text` itself when it has none.
///
/// The string table translates `Text("...")` literals and `String(localized:)`
/// by itself. Text built at runtime, or handed to a view as a plain `String`,
/// reaches SwiftUI verbatim, so those places pass through `L`.
public func L(_ text: String) -> String {
    guard !text.isEmpty else { return text }
    return Bundle.main.localizedString(forKey: text, value: text, table: nil)
}
