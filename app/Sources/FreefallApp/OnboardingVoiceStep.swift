import FreefallClient
import FreefallCore
import SwiftUI

/// Step 3, Voice: the talk shortcut, then speech to text. The on-device
/// models are the installer from Settings > Voice (`SpeechModels`): size,
/// installed state, the recommended default, download progress and Cancel.
/// Nothing downloads until the user picks a model, and nothing is bundled in
/// the DMG; every file is checked against its SHA-256 by the brain before it
/// counts. Continuing with no model is fine: speech then goes to the cloud,
/// or the user types instead.
extension OnboardingView {
    @ViewBuilder var voiceStep: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                Text("Hold").font(.system(.title3, weight: .semibold)).foregroundStyle(OB.ink)
                if state.companion.talk == .defaultTalk {
                    OBKeycap(text: "⌃ control", small: true)
                    Text("+").font(.title3).foregroundStyle(OB.ink2)
                    OBKeycap(text: "space", small: true)
                } else {
                    OBKeycap(text: state.companion.talk.display, small: true)
                }
                Text("to talk, in any app.").font(.system(.title3, weight: .semibold)).foregroundStyle(OB.ink)
            }
            .accessibilityElement(children: .ignore)
            .obLabel("Hold \(state.companion.talk.words) to talk, in any app. Change it in Settings > Shortcuts.")

            speechModelList

            OBSwitch(title: "Also speak replies",
                     isOn: $state.voiceOn, hint: "Turns spoken replies on or off. Answers stay written on screen either way.")
            if state.voiceOn {
                HStack(spacing: 12) {
                    OBSegments(label: "Reply voice", options: [(SpeechSettings.Engine.system, "On this Mac"), (.openai, "OpenAI")],
                               selection: Binding(get: { state.voiceEngine }, set: { e in
                                   state.voiceEngine = e
                                   state.voiceName = ""
                               }))
                    Button { state.playTestReply() } label: {
                        Label("Play a test reply", systemImage: "speaker.wave.2.fill").labelStyle(.titleAndIcon)
                    }
                    .buttonStyle(OBSecondaryButton())
                    .obControl("Play a test reply", hint: "Speaks one sample line in the chosen voice. No microphone needed.")
                    Text(voiceNote).font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .onAppear { if !isStatic { speech.refresh() } }
    }

    var voiceNote: String {
        if state.voiceEngine == .system { return "Uses your Mac’s system voice." }
        return state.keyIsSaved("OPENAI_API_KEY")
            ? "Each reply's text goes to OpenAI." : "Needs an OpenAI key. Until then it speaks on this Mac."
    }

    // MARK: Speech to text

    @ViewBuilder var speechModelList: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Speech to text").font(.system(.headline)).foregroundStyle(OB.ink)
                .obLabel("Speech to text").accessibilityAddTraits(.isHeader)
            if !speech.available {
                Text("On-device speech needs Python 3.12 or 3.13 in this brain. You can still use the cloud, or set it up later in Settings > Voice.")
                    .font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
            } else if speech.needsRuntime {
                Text("On-device speech is not part of this brain. Freefall.dmg includes it. You can still use the cloud.")
                    .font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
            }
            VStack(spacing: 0) {
                ForEach(Array(LocalSpeechModel.all.enumerated()), id: \.element.id) { i, m in
                    if i > 0 { Rectangle().fill(OB.line).frame(height: 1).padding(.leading, 46) }
                    speechRow(m)
                }
                Rectangle().fill(OB.line).frame(height: 1).padding(.leading, 46)
                fallbackRow
            }
            .background(OB.card)
            .clipShape(RoundedRectangle(cornerRadius: 14))
            .overlay(RoundedRectangle(cornerRadius: 14).stroke(OB.line, lineWidth: 1))
            Text(speechNote).font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
        }
    }

    var speechNote: String {
        state.localSpeechNote ?? "Downloading a model selects it. You can also choose one later in Settings > Voice."
    }

    func speechRow(_ m: LocalSpeechModel) -> some View {
        let s = speech.state(m.id)
        let inUse = state.speechModel == m.id && s == .ready
        return HStack(spacing: 12) {
            Image(systemName: inUse ? "checkmark.circle.fill" : "waveform")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(inUse ? OB.accentText : OB.ink2)
                .frame(width: 22).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(m.name).font(.system(.body, weight: .semibold)).foregroundStyle(OB.ink)
                    if m.isDefault {
                        Text("Recommended").font(.system(.caption, weight: .semibold)).foregroundStyle(OB.accentText)
                            .padding(.horizontal, 7).padding(.vertical, 1)
                            .background(Capsule().fill(OB.cardOn))
                    }
                }
                if case .downloading(let p) = s {
                    HStack(spacing: 8) {
                        OBProgressBar(value: p).frame(width: 180)
                        Text("Downloading \(Int(p * 100))%").font(.callout.monospacedDigit()).foregroundStyle(OB.ink2)
                    }
                } else if case .failed(let why) = s {
                    Text(why).font(.callout).foregroundStyle(OB.ink).fixedSize(horizontal: false, vertical: true)
                } else {
                    Text(m.note).font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
                }
            }
            .accessibilityElement(children: .combine)
            .help(m.detail ?? m.note)
            Spacer(minLength: 8)
            Text(m.size).font(.callout.monospacedDigit()).foregroundStyle(OB.ink2).fixedSize()
            speechAction(m, s, inUse: inUse).frame(minWidth: 96, alignment: .trailing)
        }
        .padding(.horizontal, 12).padding(.vertical, 4)
        .background(inUse ? OB.cardOn : Color.clear)
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder func speechAction(_ m: LocalSpeechModel, _ s: SpeechModelState, inUse: Bool) -> some View {
        switch s {
        case .checking:
            if speech.available && !speech.needsRuntime && !isStatic { ProgressView().controlSize(.small) }
        case .unavailable:
            if speech.available {
                Text("Unavailable").font(.callout).foregroundStyle(OB.ink2)
                    .help("Update the Freefall brain to use this model.")
            }
        case .missing, .failed:
            Button(s == .missing ? "Download" : "Try again") { download(m) }
                .buttonStyle(OBSecondaryButton())
                .disabled(speech.working != nil || speech.needsRuntime || !speech.available)
                .obControl("Download \(m.name)", hint: "Downloads \(m.size) from Hugging Face, checks every file and selects this model. \(m.detail ?? "")")
        case .downloading:
            Button("Cancel") { speech.cancel() }
                .buttonStyle(OBSecondaryButton())
                .obControl("Cancel download", hint: "Stops the \(m.name) download. Nothing half-downloaded is kept.")
        case .ready:
            if inUse {
                OBStatusTag(on: true, onText: "In use")
                    .accessibilityElement(children: .ignore).accessibilityAddTraits(.isStaticText)
                    .obLabel("\(m.name): in use")
            } else {
                Button("Use") { state.speechModel = m.id }
                    .buttonStyle(OBSecondaryButton())
                    .disabled(speech.working != nil)
                    .obControl("Use \(m.name)", hint: "Already on this Mac. Turns your speech into text here.")
            }
        }
    }

    func download(_ m: LocalSpeechModel) {
        speech.install(m.id) { [state] in state.speechModel = m.id }
    }

    var fallbackRow: some View {
        let on = state.speechModel.isEmpty
        let server = state.voiceLocal
        let name = server ? "Whisper server" : "Cloud"
        return HStack(spacing: 12) {
            Image(systemName: on ? "checkmark.circle.fill" : (server ? "desktopcomputer" : "cloud"))
                .font(.system(size: 15, weight: .semibold)).foregroundStyle(on ? OB.accentText : OB.ink2)
                .frame(width: 22).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(name).font(.system(.body, weight: .semibold)).foregroundStyle(OB.ink)
                Text(server ? "Use the Whisper server you set up on this Mac." : "No download. Your audio goes to your speech provider.")
                    .font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
            }
            .accessibilityElement(children: .combine)
            Spacer(minLength: 8)
            if on {
                OBStatusTag(on: true, onText: "In use")
                    .accessibilityElement(children: .ignore).accessibilityAddTraits(.isStaticText)
                    .obLabel("\(name) speech to text: in use")
            } else {
                Button("Use") { state.speechModel = "" }
                    .buttonStyle(OBSecondaryButton())
                    .disabled(speech.working != nil)
                    .obControl("Use \(name) speech to text", hint: server ? "Uses your local server." : "Sends audio to your speech provider.")
            }
        }
        .padding(.horizontal, 12).padding(.vertical, 5)
        .background(on ? OB.cardOn : Color.clear)
    }
}

/// A thin progress bar drawn in SwiftUI (so it also renders to PNG).
struct OBProgressBar: View {
    let value: Double
    var body: some View {
        GeometryReader { g in
            ZStack(alignment: .leading) {
                Capsule().fill(OB.line)
                Capsule().fill(OB.action).frame(width: g.size.width * min(1, max(0, value)))
            }
        }
        .frame(height: 6)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Download progress")
        .accessibilityValue("\(Int(value * 100)) percent")
    }
}
