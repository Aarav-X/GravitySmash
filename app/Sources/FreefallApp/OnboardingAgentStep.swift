import FreefallClient
import FreefallCore
import SwiftUI

/// Where a pasted key is: not checked yet, being checked, or the answer.
enum KeyCheckPhase: Equatable {
    case idle, checking
    case done(KeyCheck.Verdict)
}

/// Step 1, Agent: accounts already signed in on this Mac first ("Use
/// ChatGPT"), then Configure manually (a key into the login Keychain,
/// checked before it is saved, or Ollama on this Mac), then the Demo model.
extension OnboardingView {
    static let manualProviders: [(value: String, title: String)] = [
        ("OpenAI", "OpenAI"), ("Anthropic", "Anthropic"), ("Gemini", "Gemini"),
        ("OpenRouter", "OpenRouter"), ("DeepSeek", "DeepSeek"), ("Local", "Ollama"),
    ]

    var chosen: BrainLaunch.Provider { BrainLaunch.provider(named: state.provider) }
    var hasKey: Bool { chosen.keyAccount.map { state.keyIsSaved($0) } ?? true }

    var checkingAccounts: Bool { state.agentAccounts.isEmpty || state.agentAccounts.values.contains(.checking) }
    var signedInCLIs: [AgentCLI] { AgentAccounts.signedIn(state.agentAccounts) }

    /// Open when nothing is signed in, or when a manual provider is already
    /// set up (its key saved, or Ollama). A first run on the default provider
    /// with no key and a signed-in account keeps it folded: the account comes first.
    var showManual: Bool {
        let manual = Self.manualProviders.contains { $0.value == state.provider }
        return manualOpen ?? (signedInCLIs.isEmpty && !checkingAccounts || manual && hasKey)
    }

    /// Who receives data with this provider, from the same rule as the
    /// disclosure (Live off, as it is during setup).
    func dataLine(_ provider: String) -> String {
        let model = provider == state.provider ? state.model : BrainLaunch.provider(named: provider).defaultModel
        let r = Disclosure.recipients(provider: provider, model: model, liveProvider: nil,
                                      openAIKey: state.keyIsSaved("OPENAI_API_KEY"),
                                      localBaseURL: state.localBaseURL, voiceLocal: state.voiceStaysLocal)
        return r.isEmpty
            ? state.t("onboarding.agent.dataStays")
            : state.t("onboarding.agent.dataGoes", ["recipients": Disclosure.list(r, locale: state.locale)])
    }

    func pick(_ name: String) {
        let before = state.provider
        state.chooseModel(name)  // restarts a running brain (Run onboarding again)
        if state.provider != before {
            keyDraft = KeychainDraft()
            keyCheck = .idle
        }
    }

    /// Under the Demo model. Not "nothing leaves this Mac": with a saved key,
    /// speech to text and the safety check still go to that company.
    static let demoLine = "Demo runs on this Mac and never acts. It shows a plan and where it would act. Pick a real model to get work done."

    @ViewBuilder var agentStep: some View {
        VStack(alignment: .leading, spacing: 16) {
            signedInSection
            manualSection
            if state.provider == "Demo" {
                HStack(spacing: 10) {
                    OBStatusTag(on: true, onText: state.t("onboarding.agent.demoTag"))
                    Text(state.t("onboarding.agent.demoLine")).font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
                }
            } else {
                Button(state.t("onboarding.agent.useDemo")) { pick("Demo") }
                    .buttonStyle(OBTextButton(accent: true))
                    .obControl(state.t("onboarding.agent.useDemo"), hint: state.t("onboarding.agent.useDemoHint"))
            }
        }
        // Ask each agent CLI whether it is signed in, once, when this page shows.
        .onAppear { if state.agentAccounts.isEmpty && !isStatic { state.checkAgentAccounts() } }
    }

    // MARK: Signed in on this Mac

    @ViewBuilder var signedInSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(state.t("onboarding.agent.signedInHeader")).font(.system(.headline)).foregroundStyle(OB.ink)
                    .obLabel(state.t("onboarding.agent.signedInHeader")).accessibilityAddTraits(.isHeader)
                Spacer()
                Button(state.t("onboarding.agent.checkAgain")) { state.checkAgentAccounts() }
                    .buttonStyle(OBTextButton(accent: true))
                    .disabled(checkingAccounts && !state.agentAccounts.isEmpty)
                    .obControl(state.t("onboarding.agent.checkAgain"), hint: state.t("onboarding.agent.checkAgainHint"))
            }
            if checkingAccounts {
                HStack(spacing: 8) {
                    if isStatic { Image(systemName: "hourglass").foregroundStyle(OB.ink2) } else { ProgressView().controlSize(.small) }
                    Text(state.t("onboarding.agent.looking")).font(.callout).foregroundStyle(OB.ink2)
                }
                .obLabel(state.t("onboarding.agent.looking"))
            } else if signedInCLIs.isEmpty {
                Text(state.t("onboarding.agent.noneFound"))
                    .font(.callout).foregroundStyle(OB.ink2)
                    .obLabel(state.t("onboarding.agent.noneFound"))
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(signedInCLIs.enumerated()), id: \.element) { i, cli in
                        if i > 0 { Rectangle().fill(OB.line).frame(height: 1).padding(.leading, 58) }
                        accountRow(cli)
                    }
                }
                .background(RoundedRectangle(cornerRadius: 14).fill(OB.card))
                .overlay(RoundedRectangle(cornerRadius: 14).stroke(OB.line, lineWidth: 1))
            }
            Text(state.t("onboarding.agent.privacyNote"))
                .font(.caption).foregroundStyle(OB.ink2)
        }
    }

    func accountIcon(_ cli: AgentCLI) -> String {
        switch cli {
        case .codex: return "bubble.left.and.text.bubble.right.fill"
        case .claude: return "asterisk"
        case .antigravity: return "triangle.fill"
        }
    }

    func accountRow(_ cli: AgentCLI) -> some View {
        let selected: Bool = {
            switch cli.route {
            case .provider(let name): return state.provider == name
            case .manual: return false
            }
        }()
        let line = cli.cardLine(in: state.locale)
        let btnTitle = cli.buttonTitle(in: state.locale)
        return HStack(spacing: 12) {
            Image(systemName: accountIcon(cli)).font(.system(size: 16, weight: .semibold))
                .foregroundStyle(selected ? OB.actionText : OB.ink)
                .frame(width: 34, height: 34)
                .background(RoundedRectangle(cornerRadius: 9).fill(selected ? OB.action : OB.surface))
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(cli.accountName).font(.system(.body, weight: .semibold)).foregroundStyle(OB.ink)
                    Text(state.t("onboarding.agent.signedInHeader")).font(.callout).foregroundStyle(OB.ink2)
                }
                Text(line).font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
                if case .provider(let name) = cli.route {
                    Text(dataLine(name)).font(.system(.callout, weight: .semibold)).foregroundStyle(OB.ink)
                }
            }
            .accessibilityElement(children: .combine)
            Spacer(minLength: 8)
            if selected {
                Label(state.t("onboarding.style.selected"), systemImage: "checkmark.circle.fill")
                    .font(.system(.callout, weight: .semibold)).foregroundStyle(OB.accentText).labelStyle(.titleAndIcon)
                    .obLabel(state.t("onboarding.agent.selectedAccessibility", ["account": cli.accountName]))
            } else {
                Button(btnTitle) { use(cli) }
                    .buttonStyle(OBSecondaryButton())
                    .obControl(btnTitle, hint: line)
            }
        }
        .padding(.horizontal, 12).padding(.vertical, 10)
    }

    func use(_ cli: AgentCLI) {
        switch cli.route {
        case .provider(let name): pick(name)
        case .manual(let name):
            pick(name)
            withAnimation(pageAnimation) { manualOpen = true }
        }
    }

    // MARK: Configure manually

    @ViewBuilder var manualSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Button { withAnimation(pageAnimation) { manualOpen = !showManual } } label: {
                Label(state.t("onboarding.agent.configureManually"), systemImage: showManual ? "chevron.down" : "chevron.right")
                    .labelStyle(.titleAndIcon)
            }
            .buttonStyle(OBTextButton())
            .obControl(state.t("onboarding.agent.configureManually"),
                       hint: state.t("onboarding.agent.configureManuallyHint"),
                       value: showManual ? state.t("onboarding.agent.open") : state.t("onboarding.agent.closed"))
            if showManual {
                VStack(alignment: .leading, spacing: 10) {
                    OBSegments(label: state.t("onboarding.agent.provider"), options: Self.manualProviders,
                               selection: Binding(get: { state.provider }, set: { pick($0) }), locale: state.locale)
                    if Self.manualProviders.contains(where: { $0.value == state.provider }) {
                        if state.provider == "Local" {
                            Text(state.t("onboarding.agent.ollamaNote"))
                                .font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
                        } else {
                            keyRow
                        }
                        modelRow
                        Text(dataLine(state.provider)).font(.system(.callout, weight: .semibold)).foregroundStyle(OB.ink)
                    }
                    if !state.chatgptSignIn.usable, state.chatgptSignIn != .unchecked, state.chatgptSignIn != .missing {
                        Label(state.t("onboarding.agent.chatgptPlanStatus", ["summary": state.chatgptSignIn.summary(in: state.locale)]),
                              systemImage: "info.circle")
                            .font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(14)
                .background(RoundedRectangle(cornerRadius: 14).fill(OB.card))
            }
        }
    }

    @ViewBuilder var keyRow: some View {
        if let account = chosen.keyAccount {
            HStack(spacing: 10) {
                if hasKey && !keyDraft.replacing {
                    OBStatusTag(on: true,
                                onText: keyCheck == .done(.notVerified)
                                    ? state.t("onboarding.agent.keySavedUnverified")
                                    : state.t("onboarding.agent.keySaved"))
                    Button(state.t("settings.apiKeys.replace")) { keyDraft.beginReplacement(); keyCheck = .idle }
                        .buttonStyle(OBTextButton(accent: true))
                        .obControl(state.t("onboarding.agent.replaceKey"),
                                   hint: state.t("onboarding.agent.replaceKeyHint", ["provider": chosen.name]))
                } else {
                    Group {
                        if isStatic {
                            OBFieldLook(text: state.t("onboarding.agent.pasteKey", ["provider": chosen.name]), placeholder: true)
                        } else {
                            SecureField(state.t("onboarding.agent.pasteKey", ["provider": chosen.name]), text: $keyDraft.value)
                                .textFieldStyle(.roundedBorder).font(.body)
                                .onSubmit(checkAndSaveKey)
                        }
                    }
                    .obControl(state.t("onboarding.agent.apiKeyControl", ["provider": chosen.name]),
                               hint: state.t("onboarding.agent.apiKeyHint", ["provider": chosen.name]))
                    Button(keyCheck == .checking ? state.t("onboarding.agent.checking") : state.t("onboarding.agent.checkAndSave"),
                           action: checkAndSaveKey)
                        .buttonStyle(OBSecondaryButton())
                        .disabled(!keyDraft.canSave || keyCheck == .checking)
                        .obControl(state.t("onboarding.agent.checkAndSaveControl"),
                                   hint: state.t("onboarding.agent.checkAndSaveHint", ["provider": chosen.name]))
                }
            }
            if case .done(let verdict) = keyCheck {
                let message = verdict.localizedMessage(in: state.locale)
                HStack(spacing: 10) {
                    Label(message, systemImage: verdict.saves ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                        .font(.callout).foregroundStyle(verdict.saves ? OB.ok : OB.ink)
                        .fixedSize(horizontal: false, vertical: true)
                        .obLabel(message)
                    if (verdict == .unreachable || verdict == .refused) && keyDraft.canSave {
                        Button(state.t("onboarding.agent.saveWithoutChecking")) {
                            saveKey()
                            if hasKey { keyCheck = .done(.notVerified) }
                        }
                        .buttonStyle(OBTextButton(accent: true))
                        .obControl(state.t("onboarding.agent.saveWithoutChecking"),
                                   hint: state.t("onboarding.agent.saveWithoutCheckingHint", ["provider": chosen.name]))
                    }
                }
            }
            if keyDraft.saveFailed {
                Label(state.t("settings.apiKeys.saveFailed"), systemImage: "exclamationmark.triangle.fill")
                    .font(.callout).foregroundStyle(OB.ink)
            }
            Text(state.t("onboarding.agent.getKeyHint", [
                "hint": chosen.localizedKeyHint(in: state.locale),
                "account": account,
            ]))
                .font(.callout).foregroundStyle(OB.ink2)
        }
    }

    var modelRow: some View {
        HStack(spacing: 10) {
            Text(state.t("onboarding.agent.model")).font(.system(.callout, weight: .semibold)).foregroundStyle(OB.ink2)
            Group {
                if isStatic {
                    OBFieldLook(text: state.model, mono: true).frame(width: 220)
                } else {
                    TextField(state.t("onboarding.agent.model"), text: $state.model).font(.system(.body, design: .monospaced))
                        .textFieldStyle(.roundedBorder).frame(width: 220)
                        .onSubmit { state.applyBrainSettings() }  // as in Settings: a running brain picks it up
                }
            }
            .obControl(state.t("onboarding.agent.modelName"),
                       hint: state.t("onboarding.agent.modelHint", ["provider": chosen.name]))
        }
    }

    /// Asks the provider whether the key works (one free request, no
    /// screenshot), then saves it. A refused key is not saved; with no answer
    /// the user may save it anyway.
    func checkAndSaveKey() {
        guard chosen.keyAccount != nil, keyDraft.canSave, keyCheck != .checking else { return }
        let provider = chosen.name, key = keyDraft.value
        keyCheck = .checking
        Task { @MainActor in
            // Where the brain will send this key: a custom base URL (a gateway) when one is set.
            let base = KeyCheck.vendor(provider: provider).flatMap { state.brainBaseURL(vendor: $0) }
            let cleartext = ProcessInfo.processInfo.environment["FREEFALL_ALLOW_CLEARTEXT_BASE_URL"] == "1"
            let verdict = await KeyCheck.check(provider: provider, key: key, baseURL: base, allowCleartext: cleartext,
                                               send: Self.send)
            guard state.provider == provider, keyDraft.value == key else { return }  // changed meanwhile
            keyCheck = .done(verdict)
            if verdict.saves { saveKey() }
        }
    }

    func saveKey() {
        guard let account = chosen.keyAccount else { return }
        if keyDraft.save(using: { KeychainStore.save($0, account: account) }) {
            state.keySaved(account: account)
        }
    }

    /// The key check's network: an ephemeral session (no cookies, no cache).
    static func send(_ request: URLRequest) async -> Int? {
        let session = URLSession(configuration: .ephemeral)
        defer { session.finishTasksAndInvalidate() }
        guard let (_, response) = try? await session.data(for: request) else { return nil }
        return (response as? HTTPURLResponse)?.statusCode
    }
}
