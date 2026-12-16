import FreefallCore
import SwiftUI

struct CustomProviderControls: View {
    @ObservedObject var state: AppState
    var pick: ((String) -> Void)?
    @ViewState private var editing: CustomProvider?

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack {
                if let pick, !state.customProviders.isEmpty {
                    Menu(state.customProvider?.name ?? "Custom providers") {
                        ForEach(state.customProviders) { profile in
                            Button(profile.name) { pick(profile.selection) }
                        }
                    }.frame(maxWidth: 180)
                }
                Button("Add custom provider…") { editing = CustomProvider() }
                if let current = state.customProvider {
                    Button("Edit…") { editing = current }.accessibilityLabel("Edit \(current.name)")
                }
            }
            if let current = state.customProvider {
                Text("\(current.model) · \(current.baseURL)").font(T.callout).foregroundStyle(P.ink2)
                    .lineLimit(2).textSelection(.enabled)
            }
        }
        .sheet(item: $editing) { CustomProviderEditor(state: state, draft: $0) }
    }
}

struct CustomProviderEditor: View {
    @ObservedObject var state: AppState
    @ViewState var draft: CustomProvider
    @ViewState private var key = ""
    @ViewState private var removeKey = false
    @ViewState private var error: String?
    @ViewState private var deleting = false
    @Environment(\.dismiss) private var dismiss

    private var saved: CustomProvider? { state.customProviders.first { $0.id == draft.id } }
    private var addressChanged: Bool { saved?.baseURL != CustomProvider.normalizeURL(draft.baseURL) }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(saved == nil ? "Add custom provider" : "Edit custom provider").font(.title2.bold())
            Text("Use a vision model that supports OpenAI Chat Completions and streaming. This changes the planner, not speech or Live.")
                .fixedSize(horizontal: false, vertical: true)
            Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 10) {
                GridRow {
                    Text("Name")
                    TextField("Work gateway", text: $draft.name).accessibilityLabel("Provider name")
                }
                GridRow {
                    Text("Base URL")
                    TextField("https://gateway.example.com/v1", text: $draft.baseURL)
                        .accessibilityLabel("Base URL").autocorrectionDisabled()
                        .onChange(of: draft.baseURL) { _, _ in key = ""; removeKey = false }
                }
                GridRow {
                    Text("Model ID")
                    TextField("org/vision-model", text: $draft.model).accessibilityLabel("Model ID").autocorrectionDisabled()
                }
                GridRow {
                    Text("API key")
                    SecureField(saved?.usesKey == true && !addressChanged ? "Leave blank to keep saved key" : "Optional",
                                text: $key).accessibilityLabel("API key").disabled(removeKey)
                }
            }.textFieldStyle(.roundedBorder)
            if saved?.usesKey == true {
                if addressChanged {
                    Text("Changing the address removes the saved key. Enter a new key if needed.")
                } else if key.isEmpty {
                    Toggle("Remove saved key", isOn: $removeKey)
                }
            }
            Text("The server receives your requests, screen and app text. Use HTTPS, or HTTP on this Mac. Keys stay in the login Keychain until needed by the brain Freefall starts.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            if let error { Text(error).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true) }
            HStack {
                if saved != nil {
                    Button("Delete…", role: .destructive) { deleting = true }
                        .alert("Delete this provider and its saved key?", isPresented: $deleting) {
                            Button("Delete", role: .destructive) {
                                error = state.deleteCustomProvider(draft.id)
                                if error == nil { dismiss() }
                            }
                            Button("Cancel", role: .cancel) {}
                        } message: { Text("Freefall will switch to Demo.") }
                }
                Spacer()
                Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("Save and use") {
                    error = state.saveCustomProvider(draft, key: key, removeKey: removeKey)
                    if error == nil { key = ""; dismiss() }
                }.keyboardShortcut(.defaultAction)
            }
        }.padding(22).frame(width: 460)
    }
}
