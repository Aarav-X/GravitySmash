import FreefallCore
import SwiftUI

/// Settings > Voice: the wake word of hands-free listening, with a test that
/// shows how speech-to-text writes it. Speech-to-text often respells a name;
/// "Accept" makes that spelling work too.
struct WakeWordSection: View {
    @ObservedObject var state: AppState
    @State private var draft = ""

    private var changed: Bool { WakeWord.clean(draft) != state.wakeWord }

    var body: some View {
        Section(header: FormHeader("Wake word")) {
            HStack {
                TextField("Name", text: $draft, prompt: Text(WakeWord.standard))
                    .onSubmit(save)
                Button("Save", action: save).disabled(!changed)
            }
            HStack {
                Button(state.wakeTest == .listening ? "Listening\u{2026}" : "Test") {
                    save()
                    state.startWakeTest()
                }
                .disabled(state.live || state.wakeTest == .listening)
                result
            }
            if !state.wakeSpellings.isEmpty {
                LabeledContent("Also accepted") {
                    HStack {
                        Text(state.wakeSpellings.joined(separator: ", ")).foregroundStyle(P.ink2)
                        Button("Clear") { state.wakeSpellings = [] }.disabled(state.live)
                    }
                }
            }
            Text("In Live, start with this word: \u{201C}\(state.wakeWord), open Safari\u{201D}. Pick a clear name of two or three syllables that nobody around you has; very short names are often misheard. While Live is on, everything said near the microphone goes to DeepSeek.")
                .font(T.callout).foregroundStyle(P.ink2)
        }
        .onAppear { draft = state.wakeWord }
    }

    @ViewBuilder private var result: some View {
        switch state.wakeTest {
        case .idle:
            Text(state.live ? "Turn Live off to test" : "Say it and see what Freefall hears. Nothing runs.").foregroundStyle(P.ink2)
        case .listening:
            Text("Say \u{201C}\(state.wakeWord), open Safari\u{201D}").foregroundStyle(P.ink)
        case .heard(let text, let matches):
            Image(systemName: matches ? "checkmark.circle.fill" : "xmark.circle.fill").foregroundStyle(matches ? P.landed : P.cutaway)
            Text("Heard \u{201C}\(text)\u{201D}").foregroundStyle(P.ink).lineLimit(2)
            if !matches, let spelling = WakeWord.spelling(text) {
                Button("Accept \u{201C}\(spelling)\u{201D}") { state.addWakeSpelling(spelling) }
            }
        case .failed(let why):
            Text(why).foregroundStyle(P.cutaway)
        }
    }

    private func save() {
        state.setWakeWord(draft)
        draft = state.wakeWord
    }
}
