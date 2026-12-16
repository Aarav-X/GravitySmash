import FreefallClient
import FreefallCore
import SwiftUI

/// Settings: 700 x 520, sidebar + grouped forms.
struct SettingsView: View {
    enum Pane: String, CaseIterable, Identifiable {
        case general = "General", voice = "Voice", models = "Models", safety = "Safety", shortcuts = "Shortcuts", privacy = "Privacy", about = "About"
        var id: String { rawValue }
        var icon: (String, Color) {
            switch self {
            case .general: return ("gearshape.fill", .gray)
            case .voice: return ("mic.fill", P.canopy)
            case .models: return ("cpu", P.sky)
            case .safety: return ("shield.fill", P.hold)
            case .shortcuts: return ("command", .gray)
            case .privacy: return ("lock.fill", P.landed)
            case .about: return ("info", .gray)
            }
        }
        func title(in locale: AppLocale) -> String {
            L10n.string("settings.pane.\(rawValue.lowercased())", locale: locale)
        }
    }

    @ObservedObject var state: AppState
    @ViewState var pane: Pane? = .general
    @StateObject var mic = MicrophonePermission()
    @StateObject var appNotes = AppNotesModel()
    @ViewState var noteApp = ""
    @ViewState var noteText = ""
    /// The app whose notes Remove is about to delete (asks first).
    @ViewState var removeNotesApp: String?

    var body: some View {
        NavigationSplitView {
            List(Pane.allCases, selection: $pane) { p in
                Label {
                    Text(p.title(in: state.locale)).font(T.body)
                } icon: {
                    Image(systemName: p.icon.0).font(.system(size: 10, weight: .semibold)).foregroundStyle(.white)
                        .frame(width: 20, height: 20)
                        .background(RoundedRectangle(cornerRadius: 5).fill(p.icon.1.opacity(0.85)))
                }
                .tag(p)
            }
            .navigationSplitViewColumnWidth(170)
        } detail: {
            Group {
                switch pane ?? .general {
                case .general: general
                case .models: models
                case .safety: safety
                case .privacy: privacy
                case .shortcuts: shortcuts
                case .voice: voice
                case .about: about
                }
            }
            .formStyle(.grouped)
            .toggleStyle(CanopySwitch())
            .safeAreaInset(edge: .top, spacing: 0) {
                Text((pane ?? .general).title(in: state.locale)).font(T.title).foregroundStyle(P.ink)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 20).padding(.top, 14)
            }
        }
        .tint(P.canopy)
        .frame(width: 700, height: 520)
    }

    var general: some View {
        Form {
            Section(header: FormHeader(state.t("settings.section.behaviour"))) {
                LabeledContent(state.t("settings.inputMode")) {
                    ModeSegments(mode: $state.mode, driveAllowed: state.driveConsent, locale: state.locale).frame(width: 320)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Picker(state.t("settings.language.label"), selection: $state.uiLanguage) {
                        ForEach(AppLanguageChoice.allCases) { choice in
                            Text(choice.title(in: state.locale)).tag(choice.rawValue)
                        }
                    }
                    Text(state.t("settings.language.hint")).font(T.callout).foregroundStyle(P.ink2)
                }
                VStack(alignment: .leading, spacing: 2) {
                    HStack {
                        Text(state.t("settings.speed")).accessibilityHidden(true)
                        Spacer()
                        Text(state.t("settings.speed.careful")).font(T.caption).foregroundStyle(P.ink3)
                        Slider(value: $state.speed, in: 0...1, step: 0.5).frame(width: 150)
                            .accessibilityLabel(state.t("settings.speed"))
                        Text(state.t("settings.speed.fast")).font(T.caption).foregroundStyle(P.ink3)
                    }
                    Text(state.t("settings.speed.hint")).font(T.callout).foregroundStyle(P.ink2)
                }
                Toggle(state.t("settings.showBuddy"), isOn: $state.showBuddy)
                Toggle(state.t("settings.followCursor"), isOn: $state.followCursor)
            }
            Section(header: FormHeader(state.t("settings.section.drawing"))) {
                Toggle(isOn: $state.drawingOn) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(state.t("settings.drawing.enable"))
                        Text(state.t("settings.drawing.enableHint"))
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
                Toggle(isOn: $state.drawingsVisible) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(state.t("settings.drawing.visible"))
                        Text(state.t("settings.drawing.visibleHint"))
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
                Picker(state.t("settings.drawing.pointerSpeed"), selection: $state.cursorSpeed) {
                    Text(state.t("settings.drawing.speed.slow")).tag(Theme.Buddy.Speed.slow)
                    Text(state.t("settings.drawing.speed.normal")).tag(Theme.Buddy.Speed.normal)
                    Text(state.t("settings.drawing.speed.fast")).tag(Theme.Buddy.Speed.fast)
                }
                .pickerStyle(.segmented)
            }
            startupSection
            safetySection
            brainSection
            Section(header: FormHeader(state.t("settings.section.setup"))) {
                LabeledContent(state.t("settings.onboarding")) {
                    Button(state.t("settings.runOnboardingAgain")) { state.runOnboarding() }
                        .accessibilityHint(state.t("settings.runOnboardingHint"))
                }
            }
        }
    }

    var safetySection: some View {
        Section(header: FormHeader(state.t("settings.section.safety"))) {
            Toggle(isOn: $state.confirmRisky) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(state.t("settings.safety.confirmRisky"))
                    Text(state.t("settings.safety.confirmRiskyHint")).font(T.callout).foregroundStyle(P.ink2)
                }
            }
            Stepper(value: $state.countdown, in: 1...10) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack {
                        Text(state.t("settings.safety.countdown"))
                        Spacer()
                        Text(state.t("settings.safety.countdownSeconds", ["seconds": "\(state.countdown)"]))
                            .font(T.mono.monospacedDigit()).foregroundStyle(P.ink2)
                    }
                    Text(state.t("settings.safety.countdownHint")).font(T.callout).foregroundStyle(P.ink2)
                }
            }
            Toggle(isOn: $state.driveConsent) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(state.t("settings.safety.allowDrive"))
                    Text(state.t("settings.safety.allowDriveHint")).font(T.callout).foregroundStyle(P.ink2)
                }
            }
            LabeledContent(state.t("settings.safety.stop")) { Text(state.t("settings.safety.stopValue")).foregroundStyle(P.ink2) }
            VStack(alignment: .leading, spacing: 4) {
                Picker(state.t("settings.safety.pointerTolerance"), selection: $state.pointerTolerance) {
                    ForEach(PointerTolerance.allCases, id: \.self) { Text($0.localizedTitle(in: state.locale)).tag($0) }
                }
                .pickerStyle(.segmented)
                Text(state.t("settings.safety.pointerToleranceSuffix", ["note": state.pointerTolerance.localizedNote(in: state.locale)]))
                    .font(T.callout).foregroundStyle(P.ink2)
            }
        }
    }

    var brainSection: some View {
        Section(header: FormHeader(state.t("settings.section.brain"))) {
            LabeledContent(state.t("settings.brain.label")) {
                HStack(spacing: 8) {
                    statusDot
                    TextField("", text: $state.brainURL).font(T.mono).textFieldStyle(.roundedBorder).frame(width: 230)
                    if case .unreachable = state.status { Button(state.t("popover.retry")) { state.connect() } }
                }
            }
            if let note = state.brainNote {
                Text(note).font(T.callout).foregroundStyle(P.ink2).textSelection(.enabled)
            }
            Toggle(isOn: $state.autoStartBrain) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(state.t("settings.brain.autoStart"))
                    Text(state.t("settings.brain.autoStartHint"))
                        .font(T.callout).foregroundStyle(P.ink2)
                }
            }
            LabeledContent(state.t("settings.brain.providerAndModel")) {
                HStack {
                    Picker("", selection: Binding(get: { state.provider }, set: { name in
                        state.provider = name
                        state.model = BrainLaunch.provider(named: name).defaultModel
                        state.brainSettingsChanged()
                    })) {
                        ForEach(BrainLaunch.providers, id: \.name) { Text($0.name).tag($0.name) }
                    }.labelsHidden().frame(width: 110)
                    TextField("", text: $state.model).font(T.mono).textFieldStyle(.roundedBorder).frame(width: 130)
                        .onSubmit { state.brainSettingsChanged() }
                }
            }
            ChatGPTPlanRow(state: state)
        }
    }

    var statusDot: some View {
        let (text, color): (String, Color) = {
            switch state.status {
            case .connected: return (state.t("settings.brain.connected"), P.landed)
            case .connecting: return (state.t("popover.status.connecting"), P.hold)
            case .unreachable: return (state.t("popover.status.unreachable"), P.cutaway)
            case .off: return (state.t("popover.status.off"), P.ink3)
            }
        }()
        return HStack(spacing: 5) {
            Circle().fill(color).frame(width: 6, height: 6)
            Text(text).font(T.caption).foregroundStyle(P.ink2)
        }
    }

    @ViewState var keyDraft = KeychainDraft()
    @ViewState var keyAccount = "OPENAI_API_KEY"

    var models: some View {
        Form {
            brainSection
            Section(header: FormHeader(state.t("settings.section.apiKeys"))) {
                Picker(state.t("settings.apiKeys.key"), selection: $keyAccount) {
                    ForEach(BrainLaunch.keyAccounts, id: \.self) { Text($0).font(T.mono) }
                }
                .onChange(of: keyAccount) { _, _ in
                    keyDraft = KeychainDraft()
                }
                if KeychainStore.has(account: keyAccount) && !keyDraft.replacing {
                    LabeledContent(state.t("settings.apiKeys.saved")) {
                        Button(state.t("settings.apiKeys.replace")) { keyDraft.beginReplacement() }
                    }
                } else {
                    HStack {
                        SecureField(state.t("settings.apiKeys.paste"), text: $keyDraft.value)
                        Button(state.t("settings.apiKeys.save")) {
                            if keyDraft.save(using: { KeychainStore.save($0, account: keyAccount) }) {
                                state.keySaved(account: keyAccount)
                            }
                        }.disabled(!keyDraft.canSave)
                    }
                }
                if keyDraft.saveFailed { Text(state.t("settings.apiKeys.saveFailed")).foregroundStyle(.red) }
                Text(state.t("settings.apiKeys.note"))
                    .font(T.callout).foregroundStyle(P.ink2)
            }
        }
    }

    var safety: some View { Form { safetySection } }

    var privacy: some View {
        Form {
            Section(header: FormHeader(state.t("settings.section.privacyLeaves"))) {
                Picker(state.t("settings.privacy.share"), selection: $state.captureMode) {
                    Text(state.t("settings.privacy.wholeScreen")).tag(CaptureMode.screen)
                    Text(state.t("settings.privacy.privateMode")).tag(CaptureMode.app)
                }
                if state.captureMode == .app {
                    Picker(state.t("settings.privacy.appToShare"), selection: $state.privateApp) {
                        Text(state.t("settings.privacy.pickApp")).tag("")
                        ForEach(Self.appChoices(state.privateApp), id: \.self) { Text($0).tag($0) }
                    }
                }
                Text(state.sendingText + (state.locale == .zhHans ? "。" : ".")).font(T.callout).foregroundStyle(P.ink2)
                Text(state.captureMode == .screen
                     ? state.t("settings.privacy.wholeScreenHint")
                     : state.t("settings.privacy.privateModeHint"))
                    .font(T.callout).foregroundStyle(P.ink2)
                if state.companion.memoryEnabled {
                    Text(state.shownRecipients.isEmpty ? Disclosure.memoryLocal(in: state.locale) : Disclosure.memorySent(in: state.locale))
                        .font(T.callout).foregroundStyle(P.ink2)
                }
                if appNotes.answer.enabled, !appNotes.answer.apps.isEmpty {
                    Text(Disclosure.appNotesLine(recipient: state.notesRecipient, locale: state.locale))
                        .font(T.callout).foregroundStyle(P.ink2)
                }
            }
            Section(header: FormHeader(state.t("settings.section.modelSees"))) {
                Toggle(state.t("settings.privacy.seeFreefall"), isOn: $state.letModelSeeFreefall)
                Text(state.t("settings.privacy.seeFreefallHint")).font(T.callout).foregroundStyle(P.ink2)
            }
            memorySection
            appNotesSection
            Section(header: FormHeader(state.t("settings.section.permissions"))) {
                permissionRow(state.t("settings.permission.screenRecording"), CGPreflightScreenCaptureAccess(),
                              button: state.t("settings.permission.open")) {
                    PermissionsModel.open("Privacy_ScreenCapture")
                }
                permissionRow(state.t("settings.permission.accessibility"), AXIsProcessTrusted(),
                              button: state.t("settings.permission.open")) {
                    PermissionsModel.open("Privacy_Accessibility")
                }
                permissionRow(state.t("settings.permission.microphone"), mic.status == .authorized,
                              button: mic.status == .notDetermined ? state.t("settings.permission.allow") : state.t("settings.permission.open")) {
                    Task { await mic.resolve { PermissionsModel.open("Privacy_Microphone") } }
                }
                .disabled(mic.requesting)
                .onAppear { mic.refresh() }
                .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                    mic.refresh()
                }
            }
        }
    }

    /// Running apps for the Private mode picker, keeping the saved one listed.
    static func appChoices(_ saved: String) -> [String] {
        var apps = AppState.shareableApps()
        if !saved.isEmpty, !apps.contains(saved) { apps.insert(saved, at: 0) }
        return apps
    }

    func permissionRow(_ name: String, _ ok: Bool, button: String = "Open", action: @escaping () -> Void) -> some View {
        LabeledContent(name) {
            HStack {
                Image(systemName: ok ? "checkmark.circle.fill" : "circle").foregroundStyle(ok ? P.landed : P.ink3)
                Button(button, action: action)
            }
        }
    }

    var shortcuts: some View {
        Form {
            Section(header: FormHeader(state.t("settings.section.keys"))) {
                LabeledContent(state.t("settings.shortcuts.pushToTalk")) {
                    ShortcutRecorder(current: state.companion.talk, others: [state.companion.stop, state.companion.open],
                                     clearable: false, locale: state.locale) { s in
                        if let s { state.companion.talk = s }
                    }
                }
                LabeledContent(state.t("settings.shortcuts.openCommandBox")) {
                    ShortcutRecorder(current: state.companion.open, others: [state.companion.talk, state.companion.stop],
                                     clearable: true, locale: state.locale) { s in
                        state.companion.open = s
                    }
                }
                if let note = state.openShortcutNote { Text(note).font(T.callout).foregroundStyle(P.cutaway) }
                LabeledContent(state.t("settings.shortcuts.stopEverything")) { Keycap(text: "Esc Esc") }
                LabeledContent(state.t("settings.shortcuts.alsoStopWith")) {
                    ShortcutRecorder(current: state.companion.stop, others: [state.companion.talk, state.companion.open],
                                     clearable: true, locale: state.locale) { s in
                        state.companion.stop = s
                    }
                }
                LabeledContent(state.t("settings.shortcuts.confirmCancel")) { HStack { Keycap(text: "Return"); Keycap(text: "Esc") } }
                if let note = state.shortcutNote { Text(note).font(T.callout).foregroundStyle(P.cutaway) }
                Text(state.t("settings.shortcuts.note"))
                    .font(T.callout).foregroundStyle(P.ink2)
                if state.companion.talk != .defaultTalk {
                    Button(state.t("settings.shortcuts.restore")) { state.companion.talk = .defaultTalk }.buttonStyle(LinkButton())
                }
            }
        }
    }

    @ViewState var microphoneList: [AudioInputDevice] = []

    var voice: some View {
        Form {
            Section(header: FormHeader(state.t("settings.section.voice"))) {
                Picker(state.t("settings.voice.microphone"), selection: Binding(get: { state.companion.microphoneUID ?? "" },
                                                        set: { state.companion.microphoneUID = $0.isEmpty ? nil : $0 })) {
                    Text(state.t("settings.voice.systemDefault")).tag("")
                    ForEach(microphoneList) { Text($0.name).tag($0.uid) }
                    if let uid = state.companion.microphoneUID, MicrophoneChoice.resolve(uid: uid, in: microphoneList) == nil {
                        Text(state.t("settings.voice.notConnected")).tag(uid)
                    }
                }
                LabeledContent(state.t("settings.voice.format")) { Text(state.t("settings.voice.formatValue")).font(T.mono).foregroundStyle(P.ink2) }
                Text(state.t("settings.voice.micHint"))
                    .font(T.callout).foregroundStyle(P.ink2)
            }
            Section(header: FormHeader(state.t("settings.section.stt"))) {
                Toggle(isOn: Binding(get: { state.voiceLocal }, set: { on in state.setVoiceLocal(on) })) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(state.t("settings.voice.staysLocal"))
                        Text(state.t("settings.voice.staysLocalHint", ["url": BrainLaunch.Voice.localURL]))
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
                Picker(state.t("settings.voice.language"), selection: Binding(get: { state.voiceLanguage }, set: { code in
                    state.voiceLanguage = code
                    state.brainSettingsChanged()
                })) {
                    ForEach(BrainLaunch.Voice.localizedLanguages(in: state.locale), id: \.code) { Text($0.name).tag($0.code) }
                }
                Text(state.t("settings.voice.languageHint"))
                    .font(T.callout).foregroundStyle(P.ink2)
            }
            SpeechRecognitionSection(state: state)
            Section(header: FormHeader(state.t("settings.section.spokenReplies"))) {
                Toggle(isOn: $state.voiceOn) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(state.t("settings.voice.speakReplies"))
                        Text(state.t("settings.voice.speakRepliesHint"))
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                }
                Picker(state.t("settings.voice.engine"), selection: $state.voiceEngine) {
                    Text(state.t("settings.voice.engineMac")).tag(SpeechSettings.Engine.system)
                    Text(state.t("settings.voice.engineOpenAI")).tag(SpeechSettings.Engine.openai)
                }
                .disabled(!state.voiceOn)
                .onChange(of: state.voiceEngine) { _, _ in state.voiceName = "" }
                Picker(state.t("settings.voice.voice"), selection: $state.voiceName) {
                    Text(state.t("settings.voice.default")).tag("")
                    if state.voiceEngine == .system {
                        ForEach(SystemSpeech.voices, id: \.id) { v in Text(v.name).tag(v.id) }
                    } else {
                        ForEach(SpeechSettings.cloudVoices, id: \.self) { Text($0.capitalized).tag($0) }
                    }
                }
                .disabled(!state.voiceOn)
                HStack {
                    Text(state.t("settings.voice.rate")).accessibilityHidden(true)
                    Spacer()
                    Text(state.t("settings.voice.rateSlow")).font(T.caption).foregroundStyle(P.ink3)
                    Slider(value: $state.voiceRate, in: 0...1).frame(width: 150)
                        .accessibilityLabel(state.t("settings.voice.rateAccessibility"))
                    Text(state.t("settings.voice.rateFast")).font(T.caption).foregroundStyle(P.ink3)
                }
                .disabled(!state.voiceOn)
                LabeledContent(state.t("settings.voice.test")) {
                    Button(state.t("settings.voice.playTest")) { state.playTestReply() }
                        .accessibilityHint(state.t("settings.voice.playTestHint"))
                }
                .disabled(!state.voiceOn)
                Text(state.voiceEngine == .system
                     ? state.t("settings.voice.noteSystem")
                     : (KeychainStore.has(account: "OPENAI_API_KEY")
                        ? state.t("settings.voice.noteOpenAI")
                        : state.t("settings.voice.noteOpenAINoKey")))
                    .font(T.callout).foregroundStyle(P.ink2)
            }
        }
        .onAppear { microphoneList = state.microphones.inputDevices() }
    }

    @ViewState var launchAtLogin = false
    @ViewState var launchNote: String?

    var startupSection: some View {
        Section(header: FormHeader(state.t("settings.section.startup"))) {
            Toggle(state.t("settings.startup.openAtLogin"), isOn: Binding(get: { launchAtLogin }, set: { on in
                state.loginItem.set(on)
                launchAtLogin = state.loginItem.isOn
                launchNote = state.loginItem.note
            }))
            if let launchNote { Text(launchNote).font(T.callout).foregroundStyle(P.ink2) }
            Toggle(isOn: $state.updateDaily) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(state.t("settings.startup.updateDaily"))
                    Text(state.t("settings.startup.updateDailyHint"))
                        .font(T.callout).foregroundStyle(P.ink2)
                }
            }
        }
        .onAppear {
            launchAtLogin = state.loginItem.isOn
            launchNote = state.loginItem.note
        }
    }

    @ViewState var memoryContents = MemoryStore.Contents()

    var memorySection: some View {
        Section(header: FormHeader(state.t("settings.section.memory"))) {
            Toggle(isOn: $state.companion.memoryEnabled) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(state.t("settings.memory.enable"))
                    Text(state.t("settings.memory.enableHint"))
                        .font(T.callout).foregroundStyle(P.ink2)
                }
            }
            if memoryContents.isEmpty {
                Text(state.t("settings.memory.empty")).font(T.callout).foregroundStyle(P.ink3)
            } else {
                ForEach(memoryContents.preferences) { e in
                    LabeledContent(state.t("settings.memory.preference")) { Text(e.text).font(T.callout).lineLimit(2).textSelection(.enabled) }
                }
                ForEach(memoryContents.tasks) { e in
                    LabeledContent(state.t("settings.memory.task")) { Text(e.text).font(T.callout).lineLimit(1).truncationMode(.middle).textSelection(.enabled) }
                }
            }
            Button(state.t("settings.memory.clear")) {
                state.clearMemory()
                memoryContents = state.memory.load()
            }
            .disabled(memoryContents.isEmpty)
        }
        .onAppear { memoryContents = state.memory.load() }
    }

    /// Per-app notes (#143): the brain keeps them and sends an app's notes
    /// only while that app is the one Freefall works in or the one in front.
    var appNotesSection: some View {
        Section(header: FormHeader(state.t("settings.section.appNotes"))) {
            Text(state.t("settings.appNotes.intro"))
                .font(T.callout).foregroundStyle(P.ink2)
            Text(Disclosure.appNotesLine(recipient: state.notesRecipient, locale: state.locale)).font(T.callout).foregroundStyle(P.ink2)
            if !appNotes.answer.enabled {
                Text(state.t("settings.appNotes.disabled"))
                    .font(T.callout).foregroundStyle(P.ink3)
            }
            ForEach(appNotes.answer.appNames, id: \.self) { app in
                LabeledContent(app) {
                    HStack(alignment: .top) {
                        VStack(alignment: .leading, spacing: 2) {
                            // Keyed by position, never by the text: two equal notes
                            // would make SwiftUI log a fault that quotes them.
                            ForEach(Array((appNotes.answer.apps[app] ?? []).enumerated()), id: \.offset) { _, line in
                                Text(line).font(T.callout).lineLimit(2).textSelection(.enabled)
                            }
                        }
                        Button(state.t("settings.appNotes.remove")) { removeNotesApp = app }
                            .disabled(appNotes.working)
                    }
                }
            }
            Picker(state.t("settings.appNotes.app"), selection: $noteApp) {
                Text(state.t("settings.appNotes.chooseApp")).tag("")
                ForEach(appNotes.choices, id: \.self) { Text($0).tag($0) }
            }
            TextField(state.t("settings.appNotes.note"), text: $noteText, prompt: Text(state.t("settings.appNotes.notePrompt")))
            Button(state.t("settings.appNotes.add")) {
                appNotes.add(app: noteApp, note: noteText) { ok in if ok { noteText = "" } }
            }
            .disabled(appNotes.working || noteApp.isEmpty || noteText.trimmingCharacters(in: .whitespaces).isEmpty)
            if let why = appNotes.error { Text(why).font(T.callout).foregroundStyle(.red) }
        }
        .confirmationDialog(
            state.t("settings.appNotes.confirmTitle", ["app": removeNotesApp ?? state.t("settings.appNotes.thisApp")]),
            isPresented: Binding(get: { removeNotesApp != nil }, set: { if !$0 { removeNotesApp = nil } }),
            titleVisibility: .visible
        ) {
            Button(state.t("settings.appNotes.confirmRemove"), role: .destructive) {
                if let app = removeNotesApp { appNotes.remove(app: app) }
                removeNotesApp = nil
            }
            Button(state.t("settings.appNotes.confirmCancel"), role: .cancel) { removeNotesApp = nil }
        } message: {
            Text(state.t("settings.appNotes.confirmMessage"))
        }
        .onAppear {
            appNotes.refreshChoices()
            appNotes.refresh()
        }
    }

    var about: some View {
        Form {
            Section {
                HStack(spacing: 12) {
                    DropMark(size: 36)
                    VStack(alignment: .leading) {
                        Text("Freefall").font(T.title)
                        Text(state.t("settings.about.version", ["version": Freefall.version])).font(T.callout).foregroundStyle(P.ink2)
                    }
                }
            }
        }
    }
}
