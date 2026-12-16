import Foundation
import FreefallClient
import FreefallCore
import SwiftUI

/// Copilot supplies the planner model; Freefall still runs its own tools.
/// Authentication belongs to Copilot CLI, never to an API-key field in the app.
enum GitHubCopilot {
    static let providerName = "GitHub Copilot"
    static let installURL = URL(string: "https://github.com/github/copilot-cli#installation")!
    static let explainer = "Use your Copilot subscription, without an API key. Available models depend on your Copilot access."
    static let privacy = "When selected, requests and screenshots go to GitHub Copilot. The app receives only a sign-in status, not your Copilot credentials. Checking never switches your model."

    enum SignIn: Equatable, Sendable {
        case unchecked, checking, signedIn, signedOut, missing, unknown, brainUnavailable

        var summary: String {
            switch self {
            case .unchecked: return "Copilot sign-in not checked"
            case .checking: return "Checking GitHub Copilot…"
            case .signedIn: return "GitHub Copilot: signed in on this Mac"
            case .signedOut: return "GitHub Copilot: not signed in"
            case .missing: return "GitHub Copilot CLI not found"
            case .unknown: return "Could not verify GitHub Copilot sign-in"
            case .brainUnavailable: return "The Freefall brain is not installed"
            }
        }

        var help: String? {
            switch self {
            case .signedOut:
                return "Run copilot login in Terminal, then choose Check again. No API key is needed."
            case .missing:
                return "Install GitHub Copilot CLI, run copilot login in Terminal, then choose Check again."
            case .unknown:
                return "Run copilot login in Terminal, then choose Check again. If it still cannot check, update Freefall and Copilot CLI."
            case .brainUnavailable:
                return BrainLaunch.notInstalledMessage + " Then choose Check again."
            case .unchecked, .checking, .signedIn:
                return nil
            }
        }
    }

    /// Accept only the brain's single-line protocol, never surface raw output.
    static func classify(exitCode: Int32, output: String) -> SignIn {
        guard exitCode == 0 else { return .unknown }
        let line = output.hasSuffix("\n") ? String(output.dropLast()) : output
        switch line {
        case "signed-in": return .signedIn
        case "signed-out": return .signedOut
        case "missing": return .missing
        case "unknown": return .unknown
        default: return .unknown
        }
    }

    static func check(tool: ([String]) throws -> BrainLaunch.Command,
                      environment: [String: String], home: String, timeout: TimeInterval = 12) -> SignIn {
        let command: BrainLaunch.Command
        do { command = try tool(["copilot-status"]) }
        catch { return .brainUnavailable }
        guard let result = CLIProbe.run(command.executable, command.arguments, environment: environment,
                                        directory: home, timeout: timeout, limit: 256, mergeStderr: false)
        else { return .unknown }
        return classify(exitCode: result.exitCode, output: result.output)
    }
}

extension AppState {
    /// Uses the installed/bundled brain, not an ACP route or credential-file scan.
    /// A recheck changes only this category: no model, consent, or connection changes.
    func checkGitHubCopilot() {
        guard copilotSignIn != .checking else { return }
        copilotSignIn = .checking
        let tool = copilotStatusTool
        let environment = ProcessInfo.processInfo.environment
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let result = GitHubCopilot.check(tool: tool, environment: environment, home: home)
            DispatchQueue.main.async { self?.copilotSignIn = result }
        }
    }
}

struct GitHubCopilotRow: View {
    @ObservedObject var state: AppState

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(GitHubCopilot.providerName).font(T.body)
                Spacer()
                if state.provider == GitHubCopilot.providerName {
                    Label("Selected", systemImage: "checkmark.circle.fill").font(T.callout).foregroundStyle(P.landed)
                } else {
                    Button("Use GitHub Copilot") { state.chooseModel(GitHubCopilot.providerName) }
                        .disabled(state.copilotSignIn != .signedIn)
                }
            }
            Text(GitHubCopilot.explainer).font(T.callout).foregroundStyle(P.ink2)
                .fixedSize(horizontal: false, vertical: true)
            HStack(alignment: .firstTextBaseline) {
                Text(state.copilotSignIn.summary).font(T.callout).foregroundStyle(P.ink2)
                Spacer()
                Button("Check again") { state.checkGitHubCopilot() }
                    .buttonStyle(LinkButton()).disabled(state.copilotSignIn == .checking)
                    .accessibilityLabel("Check GitHub Copilot again")
                    .accessibilityHint("Checks sign-in without changing your chosen model")
            }
            if let help = state.copilotSignIn.help {
                Text(help).font(T.callout).foregroundStyle(P.ink2).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if state.copilotSignIn == .missing {
                Link("Install Copilot CLI", destination: GitHubCopilot.installURL).font(T.callout)
            }
            Text(GitHubCopilot.privacy).font(T.caption).foregroundStyle(P.ink2)
                .fixedSize(horizontal: false, vertical: true)
        }
        .onAppear { if state.copilotSignIn == .unchecked { state.checkGitHubCopilot() } }
    }
}
