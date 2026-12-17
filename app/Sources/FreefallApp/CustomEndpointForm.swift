import FreefallClient
import FreefallCore
import SwiftUI

/// The Custom server's model list: asked for once the address (and the key,
/// if any) is typed, shared by onboarding and Settings > Models.
final class CustomModelList: ObservableObject {
    enum Phase: Equatable {
        case idle, loading
        case done(CustomEndpoint.ListResult)
    }

    @Published private(set) var phase: Phase = .idle
    private var generation = 0

    var models: [String] {
        if case .done(.models(let m, _)) = phase { return m }
        return []
    }

    /// Listed models that cannot read images.
    var textOnly: Set<String> {
        if case .done(.models(_, let t)) = phase { return t }
        return []
    }

    @MainActor func reset() {
        generation += 1
        phase = .idle
    }

    /// The address, key or opt-in changed: an answer still on its way for the
    /// old one is dropped, and the old list stops showing.
    @MainActor func invalidate() {
        generation += 1
        if phase != .idle { phase = .loading }
    }

    /// Asks `<baseURL>/models`. A newer call wins: an older answer is dropped.
    @MainActor func load(baseURL: String, key: String?, allowCleartext: Bool) async -> CustomEndpoint.ListResult? {
        generation += 1
        let mine = generation
        phase = .loading
        let result = await CustomEndpoint.listModels(baseURL: baseURL, key: key, allowCleartext: allowCleartext,
                                                     send: Self.send)
        guard mine == generation else { return nil }
        phase = .done(result)
        return result
    }

    /// An ephemeral session (no cookies, no cache, nothing kept), or curl for
    /// http:// to another computer, which App Transport Security refuses.
    static func send(_ request: URLRequest) async -> CustomEndpoint.Reply {
        if CustomEndpoint.needsCurl(request) { return await curl(request) }
        let session = URLSession(configuration: .ephemeral)
        defer { session.invalidateAndCancel() }
        do {
            let (bytes, response) = try await session.bytes(for: request)
            guard let http = response as? HTTPURLResponse else { return .failed(nil) }
            var data = Data()
            for try await byte in bytes {  // read no more than a model list needs
                data.append(byte)
                if data.count > CustomEndpoint.maxListBytes { return .failed("The model list is too large.") }
            }
            return .http(status: http.statusCode, body: data)
        } catch {
            return .failed(error.localizedDescription)
        }
    }

    /// The system curl with the URL and key on stdin (never in its arguments)
    /// and an empty environment (no proxy or config variables).
    static func curl(_ request: URLRequest) async -> CustomEndpoint.Reply {
        let host = request.url?.host ?? "the server"
        guard let config = CustomEndpoint.curlConfig(request) else { return .failed("The address or key has a line break in it.") }
        return await withCheckedContinuation { done in
            DispatchQueue.global(qos: .userInitiated).async {
                let p = Process()
                p.executableURL = URL(fileURLWithPath: CustomEndpoint.curlPath)
                p.arguments = CustomEndpoint.curlArguments
                p.environment = [:]
                let input = Pipe(), output = Pipe()
                p.standardInput = input
                p.standardOutput = output
                p.standardError = FileHandle.nullDevice
                do { try p.run() } catch {
                    done.resume(returning: .failed("Could not run \(CustomEndpoint.curlPath)."))
                    return
                }
                // A curl that exits before reading its config must not kill
                // the app with SIGPIPE: the write fails instead.
                let fd = input.fileHandleForWriting.fileDescriptor
                _ = fcntl(fd, F_SETNOSIGPIPE, 1)
                try? input.fileHandleForWriting.write(contentsOf: Data(config.utf8))
                try? input.fileHandleForWriting.close()
                let out = output.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                done.resume(returning: CustomEndpoint.curlReply(stdout: out, exitCode: p.terminationStatus, host: host))
            }
        }
    }
}

/// Server address, optional key and model for the Custom provider. The model
/// list fills itself from the server; "Enter model ID manually" gives a text
/// field for a server that cannot list its models.
struct CustomEndpointForm: View {
    @ObservedObject var state: AppState
    @ObservedObject var list: CustomModelList
    /// Drawn in onboarding's style (and as a still picture for its renderer).
    var onboarding = false

    @Environment(\.onboardingStatic) var isStatic
    @ViewState var keyDraft = KeychainDraft()
    /// Whether a key is saved, as this form last saw it: set on appear, then
    /// by Save and Remove themselves, so the row changes the moment they run.
    @ViewState var savedKey: Bool?
    @ViewState var removeFailed = false
    @ViewState var manual = false

    static let manualTag = "\u{0}manual"
    static let labelWidth: CGFloat = 70

    var account: String { CustomEndpoint.keyAccount }
    var keySaved: Bool { savedKey ?? state.keyIsSaved(account) }
    var secondary: Color { onboarding ? OB.ink2 : P.ink2 }
    var url: String { CustomEndpoint.normalize(state.customBaseURL) }
    var models: [String] { list.models }
    /// The Model ID text field shows: picked by hand, or no list to pick from.
    var typing: Bool { manual || models.isEmpty || !models.contains(state.model) }

    /// The saved key may be sent to this address (it was saved for it).
    var keyApplies: Bool { keySaved && state.customKeyApplies }

    /// Changes to any of these apply to the brain and ask the server again
    /// (after a short pause while typing the address). A key being typed is
    /// not one: it is used only once saved.
    struct Trigger: Equatable {
        var url: String
        var keyApplies: Bool
        var cleartext: Bool
    }

    var trigger: Trigger {
        Trigger(url: url, keyApplies: keyApplies, cleartext: state.customAllowCleartext)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Any server that speaks the OpenAI API: vLLM, llama.cpp, LM Studio, Ollama or a gateway. Use its address ending in /v1.")
                .font(.callout).foregroundStyle(secondary).fixedSize(horizontal: false, vertical: true)
            serverRow
            if CustomEndpoint.isCleartextRemote(url) { cleartextRow }
            keyRow
            modelRow
            thinkingRow
            statusLine
        }
        .onAppear { if savedKey == nil && !isStatic { savedKey = state.keyIsSaved(account) } }
        .task(id: trigger) {
            guard !isStatic else { return }
            list.invalidate()
            try? await Task.sleep(nanoseconds: 600_000_000)  // wait for typing to pause
            guard !Task.isCancelled else { return }
            // The brain follows the address whether or not it lists models:
            // what the app says about where data goes is where it goes.
            state.applyCustomSettings()
            await load()
        }
    }

    // MARK: Rows

    func label(_ text: String) -> some View {
        Text(text).font(.system(.callout, weight: .semibold)).foregroundStyle(secondary)
            .frame(width: Self.labelWidth, alignment: .leading)
    }

    var serverRow: some View {
        HStack(spacing: 10) {
            label("Server")
            Group {
                if isStatic {
                    OBFieldLook(text: state.customBaseURL.isEmpty ? CustomEndpoint.placeholder : state.customBaseURL,
                                placeholder: state.customBaseURL.isEmpty, mono: true)
                } else {
                    TextField(CustomEndpoint.placeholder, text: $state.customBaseURL)
                        .font(.system(.body, design: .monospaced)).textFieldStyle(.roundedBorder)
                        .autocorrectionDisabled()
                        .onSubmit {
                            state.applyCustomSettings()
                            Task { await load() }
                        }
                }
            }
            .obControl("Server address", hint: "The base URL of an OpenAI-compatible server, usually ending in /v1")
            Button { Task { await load() } } label: { Image(systemName: "arrow.clockwise") }
                .help("Load the server's models again")
                .disabled(url.isEmpty || list.phase == .loading)
                .obControl("Load models", hint: "Asks the server for its list of models")
        }
    }

    var cleartextRow: some View {
        VStack(alignment: .leading, spacing: 4) {
            if isStatic {  // ImageRenderer cannot draw a native checkbox
                Label("Allow http:// to this server (unencrypted)",
                      systemImage: state.customAllowCleartext ? "checkmark.square.fill" : "square")
                    .foregroundStyle(OB.ink)
            } else {
                Toggle("Allow http:// to this server (unencrypted)", isOn: Binding(
                    get: { state.customAllowCleartext },
                    set: { state.customAllowCleartext = $0 }))
            }
            Text("Your screenshots, and the key if you set one, cross your network unencrypted. Fine on a network you trust; https:// or an SSH tunnel to this Mac is safer.")
                .font(.caption).foregroundStyle(secondary).fixedSize(horizontal: false, vertical: true)
        }
        .padding(.leading, Self.labelWidth + 10)
    }

    @ViewBuilder var keyRow: some View {
        HStack(spacing: 10) {
            label("API key")
            if keySaved && keyApplies {
                Label("Saved in Keychain", systemImage: "checkmark.circle.fill")
                    .font(.callout).foregroundStyle(onboarding ? OB.ok : P.landed)
                Button("Remove") { removeKey() }
                    .obControl("Remove key", hint: "Deletes the key from the login Keychain. Paste a new one afterwards to change it.")
                Spacer(minLength: 0)
            } else if keySaved {
                // Saved for another server: never sent here without the user's OK.
                Text(otherServerNote).font(.callout).foregroundStyle(secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Use here") { useKeyHere() }
                    .disabled(!urlReady)
                    .obControl("Use the saved key with this server", hint: "Sends the saved key to this server from now on")
                Button("Remove") { removeKey() }
                    .obControl("Remove key", hint: "Deletes the key from the login Keychain")
                Spacer(minLength: 0)
            } else {
                Group {
                    if isStatic {
                        OBFieldLook(text: "Optional", placeholder: true)
                    } else {
                        SecureField("Optional", text: $keyDraft.value)
                            .textFieldStyle(.roundedBorder)
                            .onSubmit { saveKey() }
                    }
                }
                .obControl("API key, optional", hint: "Only if your server asks for one. Save or Return keeps it in the login Keychain.")
                Button("Save") { saveKey() }
                    .disabled(!keyDraft.canSave || !urlReady)
                    .help(urlReady ? "Saves the key for this server" : "Enter the server's address first")
                    .obControl("Save key", hint: "Saves the key to the login Keychain, for this server only")
            }
        }
        if keyDraft.saveFailed || removeFailed {
            Label(removeFailed ? "Could not remove the key from Keychain. Try again." : "Could not save to Keychain. Try again.",
                  systemImage: "exclamationmark.triangle.fill")
                .font(.callout).padding(.leading, Self.labelWidth + 10)
        }
    }

    @ViewBuilder var modelRow: some View {
        HStack(spacing: 10) {
            label("Model")
            if isStatic {
                OBFieldLook(text: state.model.isEmpty ? "Pick a model" : state.model, placeholder: state.model.isEmpty,
                            mono: true, menu: true)
            } else if list.phase == .loading && models.isEmpty {
                ProgressView().controlSize(.small)
                Text("Loading models").font(.callout).foregroundStyle(secondary)
            } else if !models.isEmpty {
                Picker("", selection: Binding(get: { typing ? Self.manualTag : state.model }, set: pickModel)) {
                    ForEach(models, id: \.self) { id in
                        Text(modelTitle(id))
                            .font(.system(.body, design: .monospaced)).tag(id)
                    }
                    Divider()
                    Text("Enter model ID manually").tag(Self.manualTag)
                }
                .labelsHidden()
                .obControl("Model", hint: "The models your server lists, or enter one by hand")
            }
            Spacer(minLength: 0)
        }
        if list.textOnly.contains(state.model) {
            Label("This model is text only, and Freefall plans from screenshots. Pick a model that reads images.",
                  systemImage: "exclamationmark.triangle.fill")
                .font(.callout).foregroundStyle(secondary).fixedSize(horizontal: false, vertical: true)
                .padding(.leading, Self.labelWidth + 10)
        }
        if typing && !isStatic {
            HStack(spacing: 10) {
                label("Model ID")
                TextField("e.g. qwen2.5-vl-7b-instruct", text: $state.model)
                    .font(.system(.body, design: .monospaced)).textFieldStyle(.roundedBorder)
                    .autocorrectionDisabled()
                    .onSubmit { state.applyCustomSettings() }
                    .obControl("Model ID", hint: "The model name exactly as your server knows it. Return applies it.")
            }
        }
    }

    var urlReady: Bool { CustomEndpoint.ready(baseURL: url, allowCleartext: state.customAllowCleartext) }

    var otherServerNote: String {
        let host = state.customKeyOrigin.flatMap { URLComponents(string: $0)?.host }
        return host.map { "Saved for \($0), not sent to this server." } ?? "Saved, not yet used with this server."
    }

    func modelTitle(_ id: String) -> String {
        list.textOnly.contains(id) ? "\(id)  (text only)" : id
    }

    @ViewBuilder var thinkingRow: some View {
        HStack(spacing: 10) {
            label("Thinking")
            let choice = Binding(get: { state.customThinking }, set: { value in
                guard value != state.customThinking else { return }
                state.customThinking = value
                state.applyCustomSettings()
            })
            if onboarding {
                OBSegments(label: "Thinking", options: CustomEndpoint.Thinking.allCases.map { ($0, $0.title) }, selection: choice)
            } else {
                Picker("", selection: choice) {
                    ForEach(CustomEndpoint.Thinking.allCases, id: \.self) { Text($0.title).tag($0) }
                }
                .pickerStyle(.segmented).labelsHidden().fixedSize()
            }
            Spacer(minLength: 0)
        }
        Text(state.customThinking.line)
            .font(.callout).foregroundStyle(secondary).fixedSize(horizontal: false, vertical: true)
            .padding(.leading, Self.labelWidth + 10)
    }

    @ViewBuilder var statusLine: some View {
        if case .done(let result) = list.phase {
            Label(result.message, systemImage: result.reached ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                .font(.callout)
                .foregroundStyle(result.reached ? (onboarding ? OB.ok : P.landed) : secondary)
                .fixedSize(horizontal: false, vertical: true)
                .obLabel(result.message)
        } else if !isStatic, state.customBaseURL.trimmingCharacters(in: .whitespaces).isEmpty {
            Text("The model list fills in once the server answers.").font(.callout).foregroundStyle(secondary)
        }
    }

    // MARK: Actions

    func pickModel(_ value: String) {
        if value == Self.manualTag {
            manual = true
            return
        }
        manual = false
        guard value != state.model else { return }
        state.model = value
        state.applyCustomSettings()
    }

    /// The saved key, only for the server it was saved for. A key being
    /// typed is never sent before Save.
    func currentKey() -> String? {
        keyApplies ? KeychainStore.read(account: account) : nil
    }

    @MainActor func load() async {
        guard !isStatic else { return }
        let asked = url
        guard !asked.isEmpty else {
            list.reset()
            return
        }
        guard let result = await list.load(baseURL: asked, key: currentKey(), allowCleartext: state.customAllowCleartext)
        else { return }
        // An answer for an address or provider no longer shown changes nothing.
        guard asked == url, state.provider == CustomEndpoint.providerName,
              case .models(let ids, let textOnly) = result else { return }
        if state.model.trimmingCharacters(in: .whitespaces).isEmpty,
           let first = CustomEndpoint.firstVisionModel(ids, textOnly: textOnly) {
            manual = false
            state.model = first
            state.applyCustomSettings()
        } else if !ids.contains(state.model) {
            manual = true  // keep what the user typed; the list is one click away
        }
    }

    /// Save or Return only, and only with a usable address: the key is
    /// saved for this server. Saving reloads the model list with it.
    func saveKey() {
        guard keyDraft.canSave, urlReady, let origin = CustomEndpoint.origin(url) else { return }
        removeFailed = false
        if keyDraft.save(using: { KeychainStore.save($0, account: account) }) {
            savedKey = true
            state.customKeyOrigin = origin
            state.keySaved(account: account)  // clears the cached presence and restarts our brain
            state.noteCustomApplied()
        }
    }

    /// The user's OK to send the saved key to the server now in the field.
    func useKeyHere() {
        guard urlReady, let origin = CustomEndpoint.origin(url) else { return }
        state.customKeyOrigin = origin
        state.applyCustomSettings()
    }

    func removeKey() {
        guard KeychainStore.delete(account: account) || !KeychainStore.has(account: account) else {
            removeFailed = true
            return
        }
        removeFailed = false
        keyDraft = KeychainDraft()
        savedKey = false
        state.customKeyOrigin = nil
        state.keySaved(account: account)
        state.noteCustomApplied()
    }
}
