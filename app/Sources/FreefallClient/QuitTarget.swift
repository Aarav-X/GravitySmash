import AppKit

/// Keep the original application instance through verification, even if
/// another process starts with the same name or reuses the PID.
struct QuitTarget {
    let pid: pid_t
    let matches: (String) -> Bool
    let request: () -> Bool
    let exited: @Sendable () -> Bool

    static func running() -> [QuitTarget] {
        NSWorkspace.shared.runningApplications.compactMap { app in
            guard app.activationPolicy == .regular, !app.isTerminated else { return nil }
            return QuitTarget(pid: app.processIdentifier, matches: { query in
                app.localizedName?.caseInsensitiveCompare(query) == .orderedSame ||
                    app.bundleIdentifier?.caseInsensitiveCompare(query) == .orderedSame ||
                    app.bundleURL.map { ApplicationNames.matches(query, url: $0) } == true
            }, request: { app.terminate() }, exited: { app.isTerminated })
        }
    }
}
