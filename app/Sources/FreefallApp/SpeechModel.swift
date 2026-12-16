import Foundation
import FreefallClient
import FreefallCore
import SwiftUI

/// The on-device speech models: asks the brain's `speech-model` command to
/// check, download or remove them, one at a time, and follows its output.
/// The states live in `SpeechInstall` (FreefallCore), which is tested.
/// Used by Settings > Voice and by the Voice step of onboarding.
final class SpeechModels: ObservableObject {
    @Published private(set) var flow = SpeechInstall()
    @Published var available = true
    @Published var needsRuntime = false  // this brain has no local-stt extra: nothing to download into
    @Published private(set) var removing: String?  // the model being removed
    @Published private(set) var removalErrors: [String: String] = [:]  // why the last remove failed, by model
    private var process: Process?
    /// The brain's command line for `speech-model ...`; a fake tool in tests.
    var tool: ([String]) throws -> (executable: String, arguments: [String]) = {
        let c = try BrainProcess.tool($0)
        return (c.executable, c.arguments)
    }

    init(preview: SpeechInstall? = nil) {
        if let preview { flow = preview }
    }

    func state(_ id: String) -> SpeechModelState { flow.state(id) }
    /// The model being downloaded or removed.
    var working: String? { flow.working ?? removing }

    func refresh() {
        needsRuntime = false
        run(["status"]) { [weak self] line in
            if line == "unavailable" { self?.available = false }
            if line == "needs-runtime" { self?.needsRuntime = true }
            if LocalSpeechModel.status(line: line) != nil { self?.available = true; self?.flow.status(line: line) }
        } end: { [weak self] ok in
            if ok { self?.flow.finishStatus() }
        }
    }

    /// Downloads one model (only when the user picked it); `done` gets it once ready.
    func install(_ id: String, then done: @escaping () -> Void) {
        guard process == nil, flow.begin(id) else { return }
        removalErrors[id] = nil
        run(["install", id]) { [weak self] line in
            self?.flow.install(line: line)
        } end: { [weak self] _ in
            if self?.flow.ended() == id { done() }
        }
    }

    func remove(_ id: String) {
        guard process == nil, working == nil else { return }
        removing = id
        removalErrors[id] = nil
        var output: [String] = []
        run(["remove", id]) { output.append($0) } end: { [weak self] ok in
            self?.removing = nil
            if let why = SpeechModelState.removalError(succeeded: ok, output: output) {
                // Files may remain: show why, and re-read what is really on disk.
                self?.removalErrors[id] = why
                self?.refresh()
            } else {
                self?.flow.removed(id)
            }
        }
    }

    func cancel() {
        process?.terminate()
        process = nil
        removing = nil
        flow.cancel()
    }

    /// Runs the tool off the main thread; `line` and `end` come on it, and
    /// not at all once cancelled.
    private func run(_ action: [String], line: @escaping (String) -> Void, end: @escaping (Bool) -> Void) {
        guard process == nil else { return }
        guard let cmd = try? tool(["speech-model"] + action) else {
            available = false
            return end(false)
        }
        let p = Process(), out = Pipe()
        p.executableURL = URL(fileURLWithPath: cmd.executable)
        p.arguments = cmd.arguments
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        p.standardInput = FileHandle.nullDevice
        process = p
        func onMain(_ f: @escaping () -> Void) {
            DispatchQueue.main.async { [weak self] in if self?.process === p { f() } }
        }
        DispatchQueue.global().async {
            var ok = false
            if (try? p.run()) != nil {
                var buffer = Data()
                while case let d = out.fileHandleForReading.availableData, !d.isEmpty {
                    buffer.append(d)
                    while let nl = buffer.firstIndex(of: 10) {
                        let text = String(decoding: buffer[..<nl], as: UTF8.self)
                        buffer.removeSubrange(...nl)
                        onMain { line(text) }
                    }
                }
                p.waitUntilExit()
                ok = p.terminationStatus == 0
            }
            onMain { [weak self] in
                self?.process = nil
                end(ok)
            }
        }
    }
}

/// Settings > Voice: who turns speech into text.
struct SpeechRecognitionSection: View {
    @ObservedObject var state: AppState
    @StateObject private var models = SpeechModels()

    var body: some View {
        Section(header: FormHeader("Speech recognition")) {
            Picker("Transcribe with", selection: $state.speechSource) {
                Text("Cloud").tag("")
                Text("Whisper server on this Mac").tag(BrainLaunch.Voice.localSTT)
                ForEach(LocalSpeechModel.all.filter { models.state($0.id) == .ready || $0.id == state.speechModel }) {
                    Text($0.name).tag($0.id)
                }
            }
            .disabled(models.working != nil)
            Picker("Language", selection: Binding(get: { state.voiceLanguage }, set: { code in
                state.voiceLanguage = code
                state.brainSettingsChanged()
            })) {
                ForEach(BrainLaunch.Voice.languages, id: \.code) { Text($0.name).tag($0.code) }
            }
            .help("The language you speak helps your agent read the transcript. Applies to the brain Freefall starts.")
            if let warning = LocalSpeechModel.named(state.speechModel)?.languageWarning(state.voiceLanguage) {
                Label(warning, systemImage: "exclamationmark.triangle")
                    .font(T.callout).foregroundStyle(P.ink).fixedSize(horizontal: false, vertical: true)
            }
            Text(note).font(T.callout).foregroundStyle(P.ink2)
            if state.speechSource == BrainLaunch.Voice.localSTT {
                Text("Requires a Whisper server at \(BrainLaunch.Voice.localURL). See “Voice that stays on your Mac” in the README for setup.")
                    .font(T.callout).foregroundStyle(P.ink2)
            }
        }
        .onAppear { models.refresh() }
        Section(header: FormHeader("On-device models")) {
            if models.available {
                if models.needsRuntime {
                    Text("On-device speech is not part of this brain. Freefall.dmg includes it; for a source install with Python 3.12 or 3.13, run in the Freefall folder: make app")
                        .font(T.callout).foregroundStyle(P.ink2)
                }
                ForEach(LocalSpeechModel.all) { row($0) }
                Text("Freefall selects the model after verifying the download from Hugging Face. No API key needed.")
                    .font(T.callout).foregroundStyle(P.ink2)
            } else {
                Text("On-device speech needs Python 3.12 or 3.13. Install Python 3.13, delete the .venv folder in the Freefall folder, then run: make app")
                    .font(T.callout).foregroundStyle(P.ink2)
            }
        }
    }

    func row(_ m: LocalSpeechModel) -> some View {
        let status = models.state(m.id)
        let inUse = state.speechModel == m.id
        return VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        Text(m.name).font(T.body.weight(.semibold))
                        Text(m.size).font(T.callout.monospacedDigit()).foregroundStyle(P.ink2).fixedSize()
                    }
                    if case .downloading(let p) = status {
                        HStack(spacing: 8) {
                            ProgressView(value: p).frame(maxWidth: 170)
                                .accessibilityLabel("Downloading \(m.name)")
                            Text("\(Int(p * 100))%").font(T.mono).foregroundStyle(P.ink2)
                        }
                    } else {
                        Text(m.note).font(T.callout).foregroundStyle(P.ink2).fixedSize(horizontal: false, vertical: true)
                    }
                }
                .accessibilityElement(children: .combine)
                .help(m.detail ?? m.note)
                Spacer(minLength: 0)
                switch status {
                case .checking: ProgressView().controlSize(.small)
                case .unavailable:
                    Text("Unavailable").font(T.callout).foregroundStyle(P.ink2)
                        .help("Update the Freefall brain to use this model.")
                case .missing, .failed:
                    Button(status == .missing ? "Download" : "Try again") { models.install(m.id) { state.speechModel = m.id } }
                        .accessibilityLabel("Download \(m.name)")
                        .accessibilityHint("Downloads \(m.size) and selects this model. \(m.detail ?? "")")
                        .disabled(models.working != nil || models.needsRuntime)
                case .downloading:
                    Button("Cancel") { models.cancel() }.accessibilityLabel("Cancel \(m.name) download")
                case .ready:
                    if inUse {
                        Label("In use", systemImage: "checkmark.circle.fill")
                            .font(T.callout.weight(.semibold)).foregroundStyle(OB.ok).fixedSize()
                            .accessibilityLabel("\(m.name) in use")
                    } else {
                        Button("Use") { state.speechModel = m.id }
                            .accessibilityLabel("Use \(m.name)")
                            .disabled(models.working != nil)
                    }
                    Button { models.remove(m.id) } label: {
                        Label("Remove \(m.name)", systemImage: "trash").labelStyle(.iconOnly)
                    }
                    .help(inUse ? "Choose another speech option before removing this model." : "Remove \(m.name)")
                    .disabled(inUse || models.working != nil)
                }
            }
            if case .failed(let why) = status { Text(why).font(T.callout).foregroundStyle(.red) }
            if let why = models.removalErrors[m.id] { Text(why).font(T.callout).foregroundStyle(.red) }
        }
    }

    var note: String {
        state.localSpeechNote ?? "Your audio goes to your speech provider. Choose an on-device model below to keep audio on this Mac."
    }
}
