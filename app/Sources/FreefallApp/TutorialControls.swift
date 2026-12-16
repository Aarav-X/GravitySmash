import FreefallClient
import FreefallCore
import SwiftUI

extension PopoverView {
    @ViewBuilder var tutorialControls: some View {
        if let lesson = state.tutorial {
            VStack(alignment: .leading, spacing: 6) {
                if let number = lesson.number, let total = lesson.total {
                    Text("Step \(number) of \(total)").font(.caption).foregroundStyle(.secondary)
                }
                Text(lesson.text).fixedSize(horizontal: false, vertical: true)
                if let hint = state.tutorialHint {
                    Text(hint).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
                HStack {
                    Button("Back") { state.session?.tutorialAction("back") }
                        .keyboardShortcut(.leftArrow, modifiers: .command)
                        .disabled((lesson.number ?? 0) <= 1)
                    Button("Next") { state.session?.tutorialAction("next") }
                        .keyboardShortcut(.rightArrow, modifiers: .command)
                        .disabled(lesson.number == nil)
                    Spacer()
                    Button("Stop") { state.session?.tutorialAction("stop") }
                        .keyboardShortcut(".", modifiers: .command)
                }
                Text("Or hold the talk shortcut and say next, back or stop.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        } else if !state.showBuddy || !state.drawingOn {
            Text("Turn on the companion and drawing to use walkthroughs.").font(.caption)
        } else if state.status != .connected {
            Button("Connect for walkthroughs") { state.connect() }
                .disabled(state.status == .connecting)
        } else if state.session?.supportsTutorial == true {
            let request = state.draft.trimmingCharacters(in: .whitespacesAndNewlines)
            Button("Walk me through it") {
                guard state.disclosureAccepted else { state.connect(); return }
                if state.session?.startTutorial(request) == true { state.draft = "" }
            }
            .disabled(request.isEmpty || request.unicodeScalars.count > 1024 || state.listening || state.current != nil)
            .help("Guide points out one step at a time and checks your progress on changed screens.")
        }
    }
}
