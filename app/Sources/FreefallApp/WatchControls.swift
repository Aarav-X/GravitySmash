import FreefallClient
import FreefallCore
import SwiftUI

struct WatchControls: View {
    @ObservedObject var state: AppState
    @ViewState private var expanded = false
    @ViewState private var question = ""
    @ViewState private var includeTask = false
    @ViewState private var task = ""
    @ViewState private var minutes = 30

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let request = state.screenWatch.request {
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(request.question ?? "").font(T.body).lineLimit(2)
                        if let task = request.follow_up { Text("Then · \(task)").lineLimit(2) }
                        Text("Expires after \((request.ttl_s ?? 1800) / 60) minutes")
                            .foregroundStyle(P.ink2)
                    }
                    Spacer()
                    Button(state.screenWatch.cancelling ? "Cancelling…" : "Cancel") {
                        if let session = state.session, let cancel = state.screenWatch.cancel() {
                            session.controlWatch(cancel)
                        }
                    }
                    .disabled(state.screenWatch.cancelling)
                    .accessibilityLabel("Cancel watch")
                }
            } else if let result = state.screenWatch.result {
                HStack {
                    Text(result).lineLimit(3)
                    Spacer()
                    Button("Dismiss") { state.screenWatch.dismissResult() }
                }
            } else if let offer = state.screenWatch.offer, !state.live, state.current == nil {
                DisclosureGroup("Watch for a change", isExpanded: $expanded) {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(offer.cost).foregroundStyle(P.ink2)
                        Text("Checks changed frames from \(offer.scope) and your question until a match or expiry.")
                        TextField("Is the export finished?", text: $question)
                            .accessibilityLabel("Question about the screen")
                        Toggle("Then start a task in \(state.effectiveMode.rawValue)", isOn: $includeTask)
                        if includeTask {
                            TextField("Follow-up request", text: $task)
                            Text("Normal confirmations and task costs apply.").foregroundStyle(P.ink2)
                        }
                        HStack {
                            Picker("For", selection: $minutes) {
                                ForEach([5, 15, 30, 60], id: \.self) { Text("\($0) min").tag($0) }
                            }
                            .frame(width: 130)
                            Spacer()
                            Button(includeTask ? "Watch, then run" : "Watch") { start() }
                                .disabled(!canStart)
                        }
                    }.padding(.top, 4)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .font(T.callout)
        .foregroundStyle(P.ink)
    }

    private var canStart: Bool {
        state.status == .connected && !state.listening && !state.live && state.current == nil
            && ScreenWatch.valid(question, limit: 512) && (!includeTask || ScreenWatch.valid(task, limit: 1024))
    }

    private func start() {
        guard canStart, state.disclosureAccepted, let session = state.session,
              let request = state.screenWatch.start(question: question, followUp: includeTask ? task : nil,
                                                    minutes: minutes) else { return }
        session.controlWatch(request)
        question = ""
        task = ""
        includeTask = false
        minutes = 30
        expanded = false
    }
}
