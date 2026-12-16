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
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                Text(state.t("onboarding.voice.holdPrefix")).font(.system(.title3, weight: .semibold)).foregroundStyle(OB.ink)
                if state.companion.talk == .defaultTalk {
                    OBKeycap(text: "⌃ control")
                    Text("+").font(.title3).foregroundStyle(OB.ink2)
                    OBKeycap(text: "space")
                } else {
                    OBKeycap(text: state.companion.talk.display)
                }
                Text(state.t("onboarding.voice.holdSuffix")).font(.system(.title3, weight: .semibold)).foregroundStyle(OB.ink)
            }
            .accessibilityElement(children: .ignore)
            .obLabel(state.t("onboarding.voice.holdAccessibility", ["words": state.companion.talk.words]))

            speechModelList

            OBSwitch(title: state.t("onboarding.voice.alsoSpeak"), detail: state.t("onboarding.voice.alsoSpeakDetail"),
                     isOn: $state.voiceOn, hint: state.t("onboarding.voice.alsoSpeakHint"), locale: state.locale)
            if state.voiceOn {
                HStack(spacing: 12) {
                    OBSegments(label: state.t("onboarding.voice.replyVoice"),
                               options: [(SpeechSettings.Engine.system, state.t("settings.voice.engineMac")), (.openai, "OpenAI")],
                               selection: Binding(get: { state.voiceEngine }, set: { e in
                                   state.voiceEngine = e
                                   state.voiceName = ""
                               }), locale: state.locale)
                    Button { state.playTestReply() } label: {
                        Label(state.t("settings.voice.playTest"), systemImage: "speaker.wave.2.fill").labelStyle(.titleAndIcon)
                    }
                    .buttonStyle(OBSecondaryButton())
                    .obControl(state.t("settings.voice.playTest"), hint: state.t("settings.voice.playTestHint"))
                }
                Text(voiceNote).font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
            }
        }
        .onAppear { if !isStatic { speech.refresh() } }
    }

    var voiceNote: String {
        if state.voiceEngine == .system { return state.t("onboarding.voice.noteSystem") }
        return state.keyIsSaved("OPENAI_API_KEY")
            ? state.t("onboarding.voice.noteOpenAI")
            : state.t("onboarding.voice.noteOpenAINoKey")
    }

    // MARK: Speech to text

    @ViewBuilder var speechModelList: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(state.t("onboarding.voice.sttHeader")).font(.system(.headline)).foregroundStyle(OB.ink)
                .obLabel(state.t("onboarding.voice.sttHeader")).accessibilityAddTraits(.isHeader)
            if !speech.available {
                Text(state.t("onboarding.voice.sttUnavailable"))
                    .font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
            } else if speech.needsRuntime {
                Text(state.t("onboarding.voice.sttNeedsRuntime"))
                    .font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
            }
            VStack(spacing: 0) {
                ForEach(Array(LocalSpeechModel.all.enumerated()), id: \.element.id) { i, m in
                    if i > 0 { Rectangle().fill(OB.line).frame(height: 1).padding(.leading, 14) }
                    speechRow(m)
                }
                Rectangle().fill(OB.line).frame(height: 1).padding(.leading, 14)
                cloudRow
            }
            .background(RoundedRectangle(cornerRadius: 14).fill(OB.card))
            .overlay(RoundedRectangle(cornerRadius: 14).stroke(OB.line, lineWidth: 1))
            Text(speechNote).font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
        }
    }

    var speechNote: String {
        state.speechModel.isEmpty ? state.t("onboarding.voice.noteNone") : state.t("onboarding.voice.noteLocal")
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
                    Text(m.isDefault ? state.t("onboarding.voice.recommendedSize", ["size": m.size]) : m.size)
                        .font(.callout).foregroundStyle(OB.ink2)
                }
                if case .downloading(let p) = s {
                    HStack(spacing: 8) {
                        OBProgressBar(value: p, locale: state.locale).frame(width: 180)
                        Text(state.t("onboarding.voice.downloadingPct", ["pct": "\(Int(p * 100))"]))
                            .font(.callout.monospacedDigit()).foregroundStyle(OB.ink2)
                    }
                } else if case .failed(let why) = s {
                    Text(why).font(.callout).foregroundStyle(OB.ink).fixedSize(horizontal: false, vertical: true)
                } else {
                    Text(m.localizedNote(in: state.locale)).font(.callout).foregroundStyle(OB.ink2).lineLimit(1)
                }
            }
            .accessibilityElement(children: .combine)
            Spacer(minLength: 8)
            speechAction(m, s, inUse: inUse)
        }
        .padding(.horizontal, 12).padding(.vertical, 8)
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder func speechAction(_ m: LocalSpeechModel, _ s: SpeechModelState, inUse: Bool) -> some View {
        switch s {
        case .checking, .unavailable:
            if speech.available && !speech.needsRuntime && !isStatic { ProgressView().controlSize(.small) }
        case .missing, .failed:
            Button(s == .missing ? state.t("speech.download") : state.t("onboarding.voice.tryAgain")) { download(m) }
                .buttonStyle(OBSecondaryButton())
                .disabled(speech.working != nil || speech.needsRuntime || !speech.available)
                .obControl(state.t("onboarding.voice.downloadControl", ["name": m.name]),
                           hint: state.t("onboarding.voice.downloadHint", ["size": m.size]))
        case .downloading:
            Button(state.t("speech.cancel")) { speech.cancel() }
                .buttonStyle(OBSecondaryButton())
                .obControl(state.t("onboarding.voice.cancelDownload"),
                           hint: state.t("onboarding.voice.cancelDownloadHint", ["name": m.name]))
        case .ready:
            if inUse {
                OBStatusTag(on: true, onText: state.t("speech.inUse"))
                    .obLabel(state.t("onboarding.voice.inUseAccessibility", ["name": m.name]))
            } else {
                Button(state.t("onboarding.voice.use")) { state.speechModel = m.id }
                    .buttonStyle(OBSecondaryButton())
                    .obControl(state.t("onboarding.voice.useControl", ["name": m.name]),
                               hint: state.t("onboarding.voice.useHint"))
            }
        }
    }

    func download(_ m: LocalSpeechModel) {
        speech.install(m.id) { [state] in state.speechModel = m.id }
    }

    var cloudRow: some View {
        let on = state.speechModel.isEmpty
        return HStack(spacing: 12) {
            Image(systemName: on ? "checkmark.circle.fill" : "cloud")
                .font(.system(size: 15, weight: .semibold)).foregroundStyle(on ? OB.accentText : OB.ink2)
                .frame(width: 22).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(state.t("speech.cloud")).font(.system(.body, weight: .semibold)).foregroundStyle(OB.ink)
                Text(state.t("onboarding.voice.cloudDetail"))
                    .font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
            }
            .accessibilityElement(children: .combine)
            Spacer(minLength: 8)
            if on {
                OBStatusTag(on: true, onText: state.t("speech.inUse"))
                    .obLabel(state.t("onboarding.voice.cloudInUseAccessibility"))
            } else {
                Button(state.t("onboarding.voice.use")) { state.speechModel = "" }
                    .buttonStyle(OBSecondaryButton())
                    .obControl(state.t("onboarding.voice.useCloudControl"),
                               hint: state.t("onboarding.voice.useCloudHint"))
            }
        }
        .padding(.horizontal, 12).padding(.vertical, 8)
    }
}

/// A thin progress bar drawn in SwiftUI (so it also renders to PNG).
struct OBProgressBar: View {
    let value: Double
    var locale: AppLocale = .en
    var body: some View {
        GeometryReader { g in
            ZStack(alignment: .leading) {
                Capsule().fill(OB.line)
                Capsule().fill(OB.action).frame(width: g.size.width * min(1, max(0, value)))
            }
        }
        .frame(height: 6)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(L10n.string("onboarding.voice.progressLabel", locale: locale))
        .accessibilityValue(L10n.format("onboarding.voice.progressValue", ["pct": "\(Int(value * 100))"], locale: locale))
    }
}
