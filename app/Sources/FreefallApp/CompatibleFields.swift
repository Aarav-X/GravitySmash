import FreefallClient
import FreefallCore
import SwiftUI

struct CompatibleFields: View {
    @ObservedObject var state: AppState
    @ViewState private var address = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("OpenAI Compatible · Chat Completions")
            TextField("Base URL", text: $address, prompt: Text("https://example.com/v1"))
                .textFieldStyle(.roundedBorder)
            if let target = CompatibleEndpoint(address) {
                EndpointKey(state: state, target: target).id(target.base)
            } else {
                Text("Use HTTPS or local HTTP. Leave out credentials, query and /chat/completions.")
                    .font(.caption)
            }
        }
        .onAppear { address = state.compatibleBase }
    }
}

private struct EndpointKey: View {
    @ObservedObject var state: AppState
    let target: CompatibleEndpoint
    @ViewState private var draft = KeychainDraft()
    @ViewState private var saved = false

    var body: some View {
        HStack {
            if saved && !draft.replacing {
                Text("Key saved in Keychain")
                Button("Replace") { draft.beginReplacement() }
            } else {
                SecureField("API key", text: $draft.value).textFieldStyle(.roundedBorder)
            }
            Button("Save endpoint") {
                if draft.canSave {
                    guard draft.save(using: { KeychainStore.save($0, account: target.account) }) else { return }
                    saved = true
                }
                state.compatibleBase = target.base
                state.applyBrainSettings()
            }
            .disabled(!draft.canSave && (!saved || draft.replacing || state.compatibleBase == target.base))
        }
        .onAppear { saved = KeychainStore.has(account: target.account) }
        if draft.saveFailed { Text("Could not save to Keychain.") }
    }
}
