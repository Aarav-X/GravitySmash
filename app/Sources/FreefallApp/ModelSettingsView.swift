import FreefallClient
import FreefallCore
import SwiftUI

/// Settings > Models, laid out like the design prototype: a data-flow chain on
/// top, then the model source (an API key or your ChatGPT plan), the provider
/// and its key, the voice key, and the brain connection under Advanced. Edits
/// are staged here and applied together from the bottom bar, so one restart
/// picks them all up. English labels, matching the rest of the app.
struct ModelSettingsView: View {
    @ObservedObject var state: AppState

    /// Everything the bottom bar stages until Apply. The provider is only the
    /// manual (API-key) provider; the ChatGPT plan is the `chatgpt` source.
    private struct Draft: Equatable {
        var chatgpt = false
        var provider = "OpenAI"
        var model = ""
        var baseURL = CustomProvider.defaultBaseURL
        var brainURL = Freefall.defaultBrainURL
        var autoStart = true
    }

    /// The providers offered as buttons: every real model except the ChatGPT
    /// plan (that is the source toggle) and the Demo model (a link below).
    static let providers = ["OpenAI", "Anthropic", "Gemini", "OpenRouter", "DeepSeek", CustomProvider.name, "Local"]

    /// A few known model ids for the suggestions menu (the default comes first).
    static let suggestions: [String: [String]] = [
        "OpenAI": ["gpt-6-luna", "gpt-5", "gpt-realtime"],
        "Anthropic": ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"],
        "Gemini": ["gemini-3.1-flash-lite", "gemini-4-live", "gemini-4-carbon"],
        "OpenRouter": ["google/gemini-3.1-flash-lite", "anthropic/claude-haiku-5.5", "openai/gpt-6-luna"],
        "DeepSeek": ["deepseek-flash", "deepseek-v4-pro"],
        "Local": ["qwen2.5vl:7b", "qwen3-vl:8b"],
        CustomProvider.name: [],
    ]

    @ViewState private var draft = Draft()
    /// A key was saved this edit (the Keychain is not part of Revert, but the
    /// brain still needs one restart to pick the new key up on Apply).
    @ViewState private var keyChanged = false
    @ViewState private var modelKeyPhase: KeyCheckPhase = .idle
    @ViewState private var voiceKeyPhase: KeyCheckPhase = .idle
    @ViewState private var testNote: String?
    @ViewState private var testGood = false

    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    chain
                    source
                    if draft.chatgpt { codexSection } else { modelFields }
                    voiceKeySection
                    advancedSection
                    footnote
                }
                .padding(20)
            }
            if isDirty { bar }
        }
        .onAppear(perform: sync)
    }

    // MARK: Chain

    private var chain: some View {
        HStack(alignment: .center, spacing: 8) {
            ChainNode(caption: "App", value: "Freefall")
            chainArrow
            ChainNode(caption: statusText, value: appliedLocalBrain ? "Local brain" : "Remote brain", dot: statusColor)
            chainArrow
            ChainNode(caption: state.useChatGPTPlan ? "ChatGPT subscription" : state.provider,
                      value: state.model)
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Freefall uses \(state.useChatGPTPlan ? "your ChatGPT plan" : state.provider), model \(state.model), \(statusText.lowercased()), \(appliedLocalBrain ? "local" : "remote") brain")
    }

    private var chainArrow: some View {
        Image(systemName: "arrow.right").font(.system(size: 11, weight: .semibold)).foregroundStyle(P.ink3)
            .accessibilityHidden(true)
    }

    private var statusText: String {
        switch state.status {
        case .connected: return "Connected"
        case .connecting: return "Connecting"
        case .unreachable: return "Not reachable"
        case .off: return "Not connected"
        }
    }

    private var statusColor: Color {
        switch state.status {
        case .connected: return P.landed
        case .connecting: return P.hold
        case .unreachable: return P.cutaway
        case .off: return P.ink3
        }
    }

    private var appliedLocalBrain: Bool { BrainLaunch.localEndpoint(state.brainURL) != nil }
    private var isLocalBrain: Bool { BrainLaunch.localEndpoint(draft.brainURL) != nil }

    // MARK: Source

    private var source: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Model source").font(T.caption).foregroundStyle(P.ink3)
            HStack(spacing: 8) {
                ToggleChip(title: "API key", on: !draft.chatgpt) { draft.chatgpt = false }
                ToggleChip(title: "ChatGPT subscription (Codex CLI)", on: draft.chatgpt) { draft.chatgpt = true }
            }
        }
    }

    private var codexSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: state.chatgptSignIn.usable ? "checkmark.circle.fill" : "info.circle")
                    .foregroundStyle(state.chatgptSignIn.usable ? P.landed : P.ink3).font(.system(size: 11))
                Text(state.chatgptSignIn.summary).font(T.callout).foregroundStyle(P.ink2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 8) {
                Button("Copy codex login") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString("codex login", forType: .string)
                }
                Button("Re-detect") { state.checkChatGPTPlan() }
            }
            Text(ChatGPTPlan.explainer).font(T.callout).foregroundStyle(P.ink2)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Theme.Radius.card).fill(P.surface))
        .overlay(RoundedRectangle(cornerRadius: Theme.Radius.card).stroke(P.hairline, lineWidth: 0.5))
        .onAppear { if state.chatgptSignIn == .unchecked { state.checkChatGPTPlan() } }
    }

    // MARK: Model fields (API-key source)

    @ViewBuilder private var modelFields: some View {
        VStack(alignment: .leading, spacing: 12) {
            providerRow
            if isDemo {
                Text(ModelChoice.demoNotice).font(T.callout).foregroundStyle(P.ink2)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                modelRow
                if draft.provider == CustomProvider.name { baseURLRow }
                if let account = providerAccount {
                    keyRow(account: account, optional: draft.provider == CustomProvider.name)
                } else {
                    Text("No key needed — \(draft.provider) runs without one.").font(T.callout).foregroundStyle(P.ink2)
                }
                testRow
            }
            if !isDemo {
                Button("Just looking? Use the Demo model") { setProvider("Demo") }.buttonStyle(LinkButton())
            }
        }
    }

    private var providerRow: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Provider").font(T.caption).foregroundStyle(P.ink3)
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 96), alignment: .leading)], alignment: .leading, spacing: 6) {
                ForEach(Self.providers, id: \.self) { name in
                    ToggleChip(title: name, on: draft.provider == name) { setProvider(name) }
                }
            }
        }
    }

    private var modelRow: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Model").font(T.caption).foregroundStyle(P.ink3)
            HStack(spacing: 6) {
                TextField("Model name", text: $draft.model).font(T.mono).textFieldStyle(.roundedBorder)
                let list = Self.suggestions[draft.provider] ?? []
                if !list.isEmpty {
                    Menu {
                        ForEach(list, id: \.self) { s in Button(s) { draft.model = s } }
                    } label: {
                        Image(systemName: "chevron.up.chevron.down").font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(P.ink2).frame(width: 22, height: 22)
                    }
                    .menuStyle(.borderlessButton).fixedSize()
                    .accessibilityLabel("Model suggestions")
                }
            }
        }
    }

    private var baseURLRow: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Base URL").font(T.caption).foregroundStyle(P.ink3)
            TextField("https://your-server.example/v1", text: $draft.baseURL)
                .font(T.mono).textFieldStyle(.roundedBorder)
            if let issue = CustomProvider.issue(baseURL: draft.baseURL, model: draft.model, allowCleartext: cleartextAllowed) {
                Text(issue).font(T.callout).foregroundStyle(P.cutaway)
            } else {
                Text("OpenAI-compatible Chat Completions. The key is optional; remote servers must use HTTPS.")
                    .font(T.callout).foregroundStyle(P.ink2)
            }
        }
    }

    private var testRow: some View {
        HStack(spacing: 8) {
            Button("Test connection") { testConnection() }
            if let testNote {
                Text(testNote).font(T.callout).foregroundStyle(testGood ? P.landed : P.ink2)
            }
        }
    }

    // MARK: Voice key

    private var voiceKeySection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Voice").font(T.caption).foregroundStyle(P.ink3)
            KeyField(account: "OPENAI_API_KEY", optional: false, check: nil, onSaved: { keyChanged = true },
                     phase: $voiceKeyPhase)
            Text("The OpenAI key also runs speech-to-text and the safety check when it is saved.")
                .font(T.callout).foregroundStyle(P.ink2)
        }
    }

    // MARK: Advanced

    private var advancedSection: some View {
        DisclosureGroup {
            VStack(alignment: .leading, spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Address").font(T.caption).foregroundStyle(P.ink3)
                    HStack(spacing: 8) {
                        TextField("ws://127.0.0.1:8765/v1/session", text: $draft.brainURL)
                            .font(T.mono).textFieldStyle(.roundedBorder)
                        statusDot
                    }
                    if let note = state.brainNote { Text(note).font(T.callout).foregroundStyle(P.ink2) }
                }
                Toggle(isOn: $draft.autoStart) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Start the brain automatically")
                        Text("When nothing answers at a local brain address, Freefall starts one with your model and keys.")
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
            }
            .padding(.top, 8)
        } label: {
            Text("Advanced: brain connection").font(T.caption).foregroundStyle(P.ink3)
        }
    }

    private var statusDot: some View {
        HStack(spacing: 5) {
            Circle().fill(statusColor).frame(width: 6, height: 6)
            Text(statusText).font(T.caption).foregroundStyle(P.ink2)
        }
    }

    private var footnote: some View {
        Text("Keys stay in your login Keychain, and are handed only to the brain Freefall starts on this Mac as that process's environment — never over the network, never to files or logs.")
            .font(T.callout).foregroundStyle(P.ink3)
            .fixedSize(horizontal: false, vertical: true)
    }

    // MARK: Bottom bar

    private var bar: some View {
        HStack(spacing: 10) {
            Text(hint).font(T.callout).foregroundStyle(P.ink2).lineLimit(2)
            Spacer()
            Button("Revert") { sync() }.disabled(!isDirty)
            Button(applyTitle) { apply() }
                .buttonStyle(PrimaryButton())
                .disabled(!isDirty || blocker != nil)
        }
        .padding(.horizontal, 20).padding(.vertical, 12)
        .background(P.surfaceSunken)
        .overlay(Rectangle().frame(height: 0.5).foregroundStyle(P.hairline), alignment: .top)
    }

    private var hint: String {
        if let blocker { return blocker }
        if isDirty { return "You have unapplied changes." }
        return isLocalBrain ? "Connected through a brain on this Mac." : "Remote brain: its keys are configured there."
    }

    private var applyTitle: String {
        isLocalBrain ? "Apply & restart" : "Apply & reconnect"
    }

    /// What stops Apply: a wrong brain address, a blank model, or a bad custom URL.
    private var blocker: String? {
        guard BrainLaunch.sessionURL(draft.brainURL) != nil else {
            return "Enter a valid ws:// or wss:// address."
        }
        if draft.chatgpt {
            return state.chatgptSignIn.usable ? nil : "Codex CLI not found or not signed in."
        }
        if BrainLaunch.provider(named: draft.provider).scripted { return nil }
        if draft.model.trimmingCharacters(in: .whitespaces).isEmpty { return "Enter a model name." }
        if draft.provider == CustomProvider.name {
            return CustomProvider.issue(baseURL: draft.baseURL, model: draft.model, allowCleartext: cleartextAllowed)
        }
        return nil
    }

    // MARK: State

    private var providerAccount: String? { BrainLaunch.provider(named: draft.provider).keyAccount }
    private var isDemo: Bool { BrainLaunch.provider(named: draft.provider).scripted }
    private var cleartextAllowed: Bool { ProcessInfo.processInfo.environment["FREEFALL_ALLOW_CLEARTEXT_BASE_URL"] == "1" }

    private var isDirty: Bool {
        if keyChanged { return true }
        let onChatGPT = state.useChatGPTPlan
        if draft.chatgpt != onChatGPT { return true }
        if !draft.chatgpt {
            if draft.provider != state.provider || draft.model != state.model { return true }
            if draft.provider == CustomProvider.name && draft.baseURL != state.customBaseURL { return true }
        }
        if draft.brainURL != state.brainURL || draft.autoStart != state.autoStartBrain { return true }
        return false
    }

    /// Re-reads the applied settings into the draft (on appear and Revert).
    private func sync() {
        draft.chatgpt = state.useChatGPTPlan
        if state.useChatGPTPlan {
            draft.provider = ModelChoice.providerAfterChatGPTOff(previous: state.defaults.string(forKey: "providerBeforeChatGPT"))
            draft.model = state.defaults.string(forKey: "modelBeforeChatGPT")
                ?? BrainLaunch.provider(named: draft.provider).defaultModel
        } else {
            draft.provider = state.provider
            draft.model = state.model
        }
        draft.baseURL = state.customBaseURL
        draft.brainURL = state.brainURL
        draft.autoStart = state.autoStartBrain
        keyChanged = false
        testNote = nil
    }

    private func setProvider(_ name: String) {
        draft.provider = name
        draft.model = name == CustomProvider.name
            ? (state.defaults.string(forKey: "customModel") ?? "")
            : BrainLaunch.provider(named: name).defaultModel
        if name == CustomProvider.name {
            draft.baseURL = state.defaults.string(forKey: "customBaseURL") ?? CustomProvider.defaultBaseURL
        }
        modelKeyPhase = .idle
        testNote = nil
    }

    private func apply() {
        if draft.chatgpt {
            state.defaults.set(draft.provider, forKey: "providerBeforeChatGPT")
            state.defaults.set(draft.model, forKey: "modelBeforeChatGPT")
            state.provider = ChatGPTPlan.providerName
            state.model = BrainLaunch.provider(named: ChatGPTPlan.providerName).defaultModel
        } else {
            state.provider = draft.provider
            state.model = draft.model
            if draft.provider == CustomProvider.name { state.customBaseURL = draft.baseURL }
        }
        state.brainURL = draft.brainURL
        state.autoStartBrain = draft.autoStart
        state.brainSettingsChanged()
        keyChanged = false
        testNote = nil
    }

    private func keyRow(account: String, optional: Bool) -> some View {
        KeyField(account: account, optional: optional,
                 check: account == CustomProvider.keyAccount ? checkCustomKey : nil,
                 onSaved: { keyChanged = true }, phase: $modelKeyPhase)
    }

    /// The Custom provider's key is checked against its base URL before saving.
    private func checkCustomKey(_ key: String) async -> KeyCheck.Verdict {
        await KeyCheck.check(provider: CustomProvider.name, key: key, baseURL: draft.baseURL,
                             allowCleartext: cleartextAllowed, send: OnboardingView.send)
    }

    private func testConnection() {
        guard let account = providerAccount else {
            testNote = "Runs on this Mac — no key to check."; testGood = true; return
        }
        guard let key = KeychainStore.read(account: account), !key.isEmpty else {
            testNote = "Save a key first, then test it."; testGood = false; return
        }
        let base = draft.provider == CustomProvider.name
            ? draft.baseURL
            : KeyCheck.vendor(provider: draft.provider).flatMap { state.brainBaseURL(vendor: $0) }
        testNote = "Checking…"; testGood = false
        Task { @MainActor in
            let v = await KeyCheck.check(provider: draft.provider, key: key, baseURL: base,
                                         allowCleartext: cleartextAllowed, send: OnboardingView.send)
            switch v {
            case .valid: testNote = "Connected — the key works."; testGood = true
            case .limited: testNote = "Connected, but the account is limited."; testGood = true
            case .refused: testNote = "The provider refused this key."; testGood = false
            case .unreachable: testNote = "No answer (offline, or a server error)."; testGood = false
            case .notVerified: testNote = "Saved, but your server did not confirm the key."; testGood = true
            }
        }
    }
}

// MARK: - Pieces

/// One node in the App → Brain → Model chain.
private struct ChainNode: View {
    let caption: String
    let value: String
    var dot: Color? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 5) {
                if let dot { Circle().fill(dot).frame(width: 6, height: 6) }
                Text(caption).font(T.caption).foregroundStyle(P.ink3)
            }
            Text(value).font(.system(size: 13, weight: .semibold)).foregroundStyle(P.ink).lineLimit(1)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(RoundedRectangle(cornerRadius: Theme.Radius.card).fill(P.surface))
        .overlay(RoundedRectangle(cornerRadius: Theme.Radius.card).stroke(P.hairline, lineWidth: 0.5))
    }
}

/// A selectable chip: a button with an accent border when it is on.
private struct ToggleChip: View {
    let title: String
    let on: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 12, weight: on ? .semibold : .regular))
                .foregroundStyle(on ? P.canopy : P.ink)
                .padding(.horizontal, 12).frame(height: 26)
                .background(RoundedRectangle(cornerRadius: Theme.Radius.button).fill(on ? P.canopySoft : P.surface))
                .overlay(RoundedRectangle(cornerRadius: Theme.Radius.button)
                    .stroke(on ? P.canopy : P.hairlineStrong, lineWidth: on ? 1.2 : 0.5))
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(on ? .isSelected : [])
    }
}

/// An inline key field: shows "Saved in Keychain" + Replace, or a paste box
/// with Save. `check` runs before saving (nil saves straight away).
private struct KeyField: View {
    let account: String
    let optional: Bool
    let check: ((String) async -> KeyCheck.Verdict)?
    let onSaved: () -> Void
    @Binding var phase: KeyCheckPhase

    @ViewState private var draft = KeychainDraft()

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            if KeychainStore.has(account: account) && !draft.replacing {
                HStack(spacing: 8) {
                    Text("Saved in Keychain").font(T.callout).foregroundStyle(P.landed)
                    Button("Replace") { draft.beginReplacement(); phase = .idle }
                }
            } else {
                HStack(spacing: 8) {
                    SecureField("Paste the key", text: $draft.value).textFieldStyle(.roundedBorder)
                    Button(phase == .checking ? "Checking" : "Save") { save() }
                        .disabled(!draft.canSave || phase == .checking)
                }
            }
            if case .done(let v) = phase {
                Text(v.message).font(T.callout).foregroundStyle(v.saves ? P.landed : P.cutaway)
            }
            if draft.saveFailed { Text("Could not save to Keychain. Try again.").font(T.callout).foregroundStyle(.red) }
            if optional {
                Text("Optional: leave empty when the server needs no key.").font(T.callout).foregroundStyle(P.ink3)
            }
        }
    }

    private func save() {
        guard draft.canSave, phase != .checking else { return }
        let key = draft.value
        if let check {
            phase = .checking
            Task { @MainActor in
                let v = await check(key)
                guard draft.value == key else { return }  // changed meanwhile
                phase = .done(v)
                if v.saves { commit() }
            }
        } else {
            commit()
        }
    }

    private func commit() {
        if draft.save(using: { KeychainStore.save($0, account: account) }) {
            AppState.keyPresence.clear()
            onSaved()
        }
    }
}
