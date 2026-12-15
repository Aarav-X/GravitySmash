import FreefallCore
import SwiftUI

/// Each editor owns its draft. Editing one service never saves or clears the other.
struct CustomModelFields: View {
    @ObservedObject var state: AppState
    let service: CustomServer.Service
    @ViewState private var endpoint: String
    @ViewState private var model: String
    @ViewState private var key = ""
    @ViewState private var remove = false
    @ViewState private var failed = false
    @ViewState private var confirmHTTP = false

    init(state: AppState, service: CustomServer.Service) {
        self.state = state
        self.service = service
        let saved = service == .llm ? state.customLLM : state.customSTT
        _endpoint = ViewState(initialValue: saved?.baseURL ?? (service == .stt ? BrainLaunch.Voice.localURL : ""))
        _model = ViewState(initialValue: saved?.model ?? "")
    }

    private var server: CustomServer? { CustomServer(service: service, endpoint: endpoint, model: model) }
    private var stored: CustomServer? { service == .llm ? state.customLLM : state.customSTT }
    private var savedKey: Bool {
        guard let server else { return false }
        return state.keyIsSaved(server.account)
    }
    private var dirty: Bool { server != stored || !key.isEmpty || remove }
    private var title: String { service == .llm ? "LLM · Screen and text" : "STT · Speech to text" }

    var body: some View {
        Section {
            row("Endpoint") {
                TextField("", text: $endpoint, prompt: Text(verbatim: "https://server.example/v1"))
                    .accessibilityLabel("\(service.rawValue) endpoint")
                    .help("OpenAI-compatible HTTP or HTTPS base URL, or the full URL ending in \(service.route)")
                    .onChange(of: endpoint) { previous, _ in
                        if CustomServer.address(previous, for: service) != nil { key = "" }
                        remove = false
                        failed = false
                    }
            }
            row("Model") {
                TextField("", text: $model, prompt: Text("Model ID")).accessibilityLabel("\(service.rawValue) model")
            }
            row("API key") {
                if remove {
                    Text("Remove on save").foregroundStyle(.secondary)
                    Spacer()
                    Button("Undo") { remove = false }
                } else {
                    SecureField("", text: $key, prompt: Text(savedKey ? "Saved in Keychain · type to replace" : "Optional"))
                        .accessibilityLabel("\(service.rawValue) API key")
                    if savedKey && key.isEmpty {
                        Button { remove = true } label: { Image(systemName: "trash") }
                            .accessibilityLabel("Remove \(service.rawValue) key")
                            .help("Remove this key when you save")
                    }
                }
            }
            Button("Save \(service.rawValue)") {
                if server?.insecure == true { confirmHTTP = true } else { save() }
            }
            .disabled(server == nil || !dirty)
            if !endpoint.isEmpty && CustomServer.address(endpoint, for: service) == nil {
                Text("Enter an HTTP or HTTPS URL without login details, a query or a fragment.")
                    .font(T.callout).foregroundStyle(.red)
            } else if server?.insecure == true {
                Text("HTTP sends data and any key without encryption. Use HTTPS when available.")
                    .font(T.callout).foregroundStyle(.orange)
            }
            if failed { Text("Could not update Keychain. Try again.").foregroundStyle(.red) }
        } header: {
            FormHeader(title)
        }
        .alert("Use unencrypted HTTP?", isPresented: $confirmHTTP) {
            Button("Cancel", role: .cancel) {}
            Button("Use HTTP") { save() }
        } message: {
            Text("Traffic to \(server?.recipient ?? "") can be read in transit, including your API key.")
        }
    }

    private func row<Content: View>(_ label: String, @ViewBuilder fields: () -> Content) -> some View {
        HStack(spacing: 8) {
            Text(label).frame(width: 76, alignment: .leading)
            fields()
        }
        .labelsHidden()
        .multilineTextAlignment(.leading)
        .textFieldStyle(.roundedBorder)
    }

    private func save() {
        guard let server else { return }
        let token = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard state.saveServer(server, key: token, remove: remove) else { failed = true; return }
        endpoint = server.baseURL
        model = server.model
        key = ""
        remove = false
        failed = false
    }
}

struct CustomLiveSettings: View {
    @ObservedObject var state: AppState
    @ViewState private var phrase = ""

    var body: some View {
        Section {
            LabeledContent("Live wake phrase") {
                TextField("", text: $phrase).textFieldStyle(.roundedBorder).frame(width: 165)
                Button("Apply") {
                    state.wakeWord = phrase.trimmingCharacters(in: .whitespacesAndNewlines)
                    phrase = state.wakeWord
                    state.brainSettingsChanged()
                }
                .disabled(phrase == state.wakeWord || !phrase.contains(where: { $0.isLetter || $0.isNumber }))
            }
            .onAppear { phrase = state.wakeWord }
            Text(state.voiceKeptLocal
                 ? "Voice stays on this Mac is enabled. Custom STT and Live are inactive."
                 : "Live transcribes background speech. Say the wake phrase and a complete request together. Press Esc twice to stop.")
                .font(T.callout).foregroundStyle(P.ink2)
        }
    }
}
