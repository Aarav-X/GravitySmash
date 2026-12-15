import SwiftUI

/// Stand-in for SwiftUI's `@State` on toolchains without the SwiftUIMacros plugin
/// (Command Line Tools only, no Xcode). Wraps a plain `State` value.
@propertyWrapper
struct FFState<Value>: DynamicProperty {
    private var storage: State<Value>
    init(wrappedValue: Value) { storage = State(initialValue: wrappedValue) }
    init(initialValue: Value) { storage = State(initialValue: initialValue) }
    var wrappedValue: Value {
        get { storage.wrappedValue }
        nonmutating set { storage.wrappedValue = newValue }
    }
    var projectedValue: Binding<Value> { storage.projectedValue }
}
