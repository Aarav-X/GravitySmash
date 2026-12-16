import FreefallClient
import FreefallCore
import SwiftUI

extension AppState {
    func reloadRoutines() {
        guard HistoryStore.enabled else { return }
        do {
            savedRoutines = try routineStore.load()
            routineError = nil
        } catch {
            savedRoutines = []
            routineError = "Couldn’t read the private files in Freefall’s routines folder."
        }
        syncRoutines()
    }

    /// Keep other apps' plans out of this connection, even after a reconnect.
    func syncRoutines() {
        guard status == .connected, let session, session.supportsRoutines, brain.owns(session.config.brainURL) else { return }
        let allowed = disclosureAccepted && captureMode == .app && sharedApp == session.config.routineTarget
        session.setRoutines(allowed ? savedRoutines.map(\.routine) : [])
    }

    func canRun(_ row: SavedRoutine) -> Bool {
        guard status == .connected, let session, session.supportsRoutines, brain.owns(session.config.brainURL),
              !session.busy, current == nil, !live, !listening, disclosureAccepted,
              session.config.mode == effectiveMode, captureMode == .app, sharedApp == row.plan.target,
              session.config.routineTarget == row.plan.target else { return false }
        return savedRoutines.contains(row)
    }

    func runRoutine(_ row: SavedRoutine) {
        // A file may have been changed or removed since this menu opened.
        reloadRoutines()
        guard canRun(row) else { return }
        session?.runRoutine(row.name)
    }
}

struct RoutineMenu: View {
    @ObservedObject var state: AppState
    @ViewState private var editing: SavedRoutine?

    var body: some View {
        if !state.savedRoutines.isEmpty || state.routineError != nil {
            Menu("Routines") {
                if let error = state.routineError {
                    Text(error)
                    Button("Try again") { state.reloadRoutines() }
                }
                ForEach(state.savedRoutines) { row in
                    Menu {
                        Button("Run in \(state.effectiveMode.rawValue)") { state.runRoutine(row) }
                            .disabled(!state.canRun(row))
                        Button("View, rename or delete…") { editing = row }
                    } label: {
                        Text(verbatim: row.name)
                    }
                }
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
            .sheet(item: $editing) { row in
                RoutineEditor(state: state, plan: row.plan, existing: row)
            }
        }
    }
}

struct SaveRoutineButton: View {
    @ObservedObject var state: AppState
    let plan: RoutinePlan
    @ViewState private var editing = false

    var body: some View {
        Button("Save as routine…") { editing = true }
            .buttonStyle(SecondaryButton())
            .sheet(isPresented: $editing) { RoutineEditor(state: state, plan: plan) }
    }
}

private struct RoutineEditor: View {
    @ObservedObject var state: AppState
    let plan: RoutinePlan
    let existing: SavedRoutine?
    @Environment(\.dismiss) private var dismiss
    @ViewState private var name: String
    @ViewState private var problem: String?
    @ViewState private var deleting = false

    init(state: AppState, plan: RoutinePlan, existing: SavedRoutine? = nil) {
        self.state = state
        self.plan = plan
        self.existing = existing
        _name = ViewState(initialValue: existing?.name ?? "")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(existing == nil ? "Save as routine" : "Edit routine").font(.headline)
            TextField("Routine name", text: $name)
            ScrollView {
                Text(verbatim: plan.plainText)
                    .font(.system(.body, design: .monospaced))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(12)
            }
            .frame(height: 165)
            .background(RoundedRectangle(cornerRadius: Theme.Radius.card).fill(P.surfaceSunken))
            Text("Saved on this Mac. Share \(plan.target) in Private mode with the local brain, then say or type “run” and the name. If a step can’t be matched, your planner gets the original request.")
                .font(T.callout).foregroundStyle(P.ink2).fixedSize(horizontal: false, vertical: true)
            if let problem { Text(problem).font(T.callout).foregroundStyle(.red) }
            HStack {
                if let existing {
                    Button("Delete…", role: .destructive) { deleting = true }
                        .confirmationDialog("Delete this routine?", isPresented: $deleting) {
                            Button("Delete routine", role: .destructive) {
                                change { try state.routineStore.delete(existing) }
                            }
                        } message: {
                            Text("The original task will stay in History.")
                        }
                }
                Spacer()
                Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
                Button(existing == nil ? "Save" : "Rename") {
                    change { _ = try state.routineStore.save(plan, name: name, replacing: existing) }
                }
                .disabled(name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || name == existing?.name)
                .keyboardShortcut(.defaultAction)
            }
        }
        .padding(22)
        .frame(width: 470)
    }

    private func change(_ action: () throws -> Void) {
        do {
            try action()
            state.reloadRoutines()
            dismiss()
        } catch {
            problem = error.localizedDescription
        }
    }
}
