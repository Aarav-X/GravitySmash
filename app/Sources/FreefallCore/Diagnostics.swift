import Foundation

/// Pure helpers for Help > Save Diagnostics: what goes in the zip, the
/// default file name, and the brain command that builds it. The zip itself
/// is written by the brain (`freefall doctor --bundle`), so the redaction
/// rules live in one place. No keys are ever passed to that child.
public enum Diagnostics {
    /// Zip entries, in the order the brain writes them.
    public static let entries: [String] = [
        "versions.txt", "doctor.txt", "permissions.txt", "brain.log", "last-run.txt",
    ]

    /// One plain summary for the save panel, so the user sees what will be
    /// inside before choosing where to save it.
    public static let contentsSummary =
        "Includes versions, the doctor report, permission states, the last 200 brain log lines, "
        + "and the last run timing table. Keys and typed text are removed. Nothing is uploaded."

    /// Timestamped default name for the save panel.
    public static func bundleFilename(now: Date = Date()) -> String {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyyMMdd-HHmmss"
        return "freefall-diagnostics-\(f.string(from: now)).zip"
    }

    /// The command that runs `freefall doctor --bundle <destination>` with
    /// the installed brain's Python. Same resolution as the serve command:
    /// recorded venv Python, then the venv next to the app, then `uv run`.
    /// `exists` is injected for tests.
    public static func command(install: BrainLaunch.Install?, bundlePath: String, uvCandidates: [String],
                               destination: URL, exists: (String) -> Bool) throws -> BrainLaunch.Command {
        let doctor = ["doctor", "--bundle", destination.path]
        let nearRoot = BrainLaunch.rootNextTo(bundlePath: bundlePath)
        let roots = [install?.root, nearRoot].compactMap { $0 }.filter { exists($0 + "/pyproject.toml") }
        let pythons = [install?.python] + roots.map { $0 + "/.venv/bin/python" }
        if let py = pythons.compactMap({ $0 }).first(where: exists) {
            return BrainLaunch.Command(executable: py, arguments: ["-m", "freefall.cli"] + doctor)
        }
        if let root = roots.first, let uv = uvCandidates.first(where: exists) {
            return BrainLaunch.Command(executable: uv,
                                       arguments: ["run", "--quiet", "--project", root, "python", "-m", "freefall.cli"] + doctor)
        }
        throw BrainLaunch.LaunchError.notInstalled
    }
}
