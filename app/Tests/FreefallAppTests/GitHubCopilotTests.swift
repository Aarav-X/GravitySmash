import Foundation
@testable import FreefallCore
import Testing
@testable import FreefallApp

@Suite struct GitHubCopilotStatusTests {
    @Test func onlyTheSingleLineStatusProtocolIsAccepted() {
        let cases: [(String, GitHubCopilot.SignIn)] = [
            ("signed-in\n", .signedIn), ("signed-out\n", .signedOut),
            ("missing\n", .missing), ("unknown\n", .unknown), ("signed-in", .signedIn),
            ("", .unknown), (" signed-in\n", .unknown), ("signed-in\n\n", .unknown),
            ("signed-in\nprivate-account-details", .unknown),
            ("Logged in as private-account", .unknown),
        ]
        for (output, expected) in cases {
            #expect(GitHubCopilot.classify(exitCode: 0, output: output) == expected)
        }
        #expect(GitHubCopilot.classify(exitCode: 1, output: "signed-in\n") == .unknown)
    }

    @Test func checksTheBrainCommandWithoutSurfacingDiagnostics() {
        let result = GitHubCopilot.check(tool: { arguments in
            #expect(arguments == ["copilot-status"])
            return BrainLaunch.Command(executable: "/bin/sh", arguments: ["-c",
                "printf 'private diagnostic\\n' >&2; printf 'signed-in\\n'"])
        }, environment: [:], home: FileManager.default.temporaryDirectory.path)
        #expect(result == .signedIn)
    }

    @Test func failuresNeverLookSignedInAndAStalledCheckEnds() {
        let home = FileManager.default.temporaryDirectory.path
        let missingBrain = GitHubCopilot.check(tool: { _ in throw CocoaError(.fileNoSuchFile) },
                                               environment: [:], home: home)
        #expect(missingBrain == .brainUnavailable)
        let failed = GitHubCopilot.check(tool: { _ in
            BrainLaunch.Command(executable: "/bin/sh", arguments: ["-c", "printf 'signed-in\\n'; exit 1"])
        }, environment: [:], home: home)
        #expect(failed == .unknown)
        let stalled = GitHubCopilot.check(tool: { _ in
            BrainLaunch.Command(executable: "/bin/sleep", arguments: ["30"])
        }, environment: [:], home: home, timeout: 0.05)
        #expect(stalled == .unknown)
        #expect(GitHubCopilot.SignIn.signedOut.help?.contains("copilot login") == true)
        #expect(GitHubCopilot.SignIn.missing.help?.contains("Install GitHub Copilot CLI") == true)
        #expect(GitHubCopilot.SignIn.unknown.help?.contains("Check again") == true)
    }
}

@MainActor
@Suite struct GitHubCopilotModelTests {
    let suite = "ai.freefall.copilot-tests.\(UUID().uuidString)"

    private func store() -> UserDefaults { UserDefaults(suiteName: suite)! }

    private func state(_ store: UserDefaults) -> AppState {
        let s = AppState(store: store)
        s.keyIsSaved = { _ in false }
        s.chatgptSignIn = .missing
        s.agentAccounts = [.codex: .missing, .claude: .missing, .antigravity: .missing]
        return s
    }

    private func finishCheck(_ state: AppState) async throws {
        for _ in 0..<200 where state.copilotSignIn == .checking {
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        #expect(state.copilotSignIn != .checking)
    }

    @Test func signedInAndSignedOutRechecksDoNotSwitchOrRestartTheModel() async throws {
        let defaults = store()
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set("Demo", forKey: "provider")
        defaults.set("demo", forKey: "model")
        let s = state(defaults)
        var applied = 0
        s.applyBrainSettings = { applied += 1 }
        s.copilotStatusTool = { _ in
            BrainLaunch.Command(executable: "/bin/sh", arguments: ["-c", "printf 'signed-in\\n'"])
        }
        s.checkGitHubCopilot()
        #expect(s.copilotSignIn == .checking)
        s.checkGitHubCopilot() // an in-flight recheck is ignored
        try await finishCheck(s)
        #expect(s.copilotSignIn == .signedIn)
        #expect(s.provider == "Demo" && s.model == "demo")
        #expect(applied == 0)
        #expect(s.session == nil)

        s.chooseModel(GitHubCopilot.providerName)
        s.model = "custom-copilot-model"
        #expect(applied == 1)
        s.copilotStatusTool = { _ in
            BrainLaunch.Command(executable: "/bin/sh", arguments: ["-c", "printf 'signed-out\\n'"])
        }
        s.checkGitHubCopilot()
        try await finishCheck(s)
        #expect(s.copilotSignIn == .signedOut)
        #expect(s.provider == GitHubCopilot.providerName && s.model == "custom-copilot-model")
        #expect(applied == 1)
        #expect(s.session == nil)
        #expect(defaults.string(forKey: "provider") == GitHubCopilot.providerName)
    }

    @Test func customModelsSurviveSwitchingRelaunchAndChatGPTToggle() {
        let defaults = store()
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set("OpenAI", forKey: "provider")
        defaults.set("saved-openai-model", forKey: "model")
        let s = state(defaults)
        var applied = 0
        s.applyBrainSettings = { applied += 1 }
        s.chooseModel(GitHubCopilot.providerName)
        #expect(s.model == "gpt-4.1")
        #expect(s.providerSpec == "github-copilot:gpt-4.1")
        #expect(s.missingKey == nil)
        s.model = "custom-copilot-model"
        s.applyBrainSettings() // submitting the model field
        s.chooseModel("OpenAI")
        #expect(s.model == "saved-openai-model")
        #expect(applied == 3)

        let relaunched = state(defaults)
        relaunched.applyBrainSettings = { applied += 1 }
        relaunched.chooseModel(GitHubCopilot.providerName)
        #expect(relaunched.model == "custom-copilot-model")
        #expect(relaunched.providerSpec == "github-copilot:custom-copilot-model")
        relaunched.chooseModel(GitHubCopilot.providerName)
        #expect(applied == 4)
        relaunched.setUseChatGPTPlan(true)
        #expect(relaunched.provider == ChatGPTPlan.providerName)
        relaunched.setUseChatGPTPlan(false)
        #expect(relaunched.provider == GitHubCopilot.providerName)
        #expect(relaunched.model == "custom-copilot-model")
        #expect(applied == 6)
        #expect(state(defaults).providerSpec == "github-copilot:custom-copilot-model")
    }

    @Test func aSavedCopilotProviderWithoutAModelUsesItsOwnDefault() {
        let defaults = store()
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set(GitHubCopilot.providerName, forKey: "provider")
        #expect(state(defaults).providerSpec == "github-copilot:gpt-4.1")
    }

    @Test func onboardingOffersCopilotWithoutAKeyAndKeepsItsSetupErrorVisible() async {
        let defaults = store()
        defer { defaults.removePersistentDomain(forName: suite) }
        let s = state(defaults)
        s.copilotSignIn = .signedIn
        var labels = await spoken(.agent, s).map(\.label)
        #expect(labels.contains("Use GitHub Copilot"))
        #expect(labels.contains("Check GitHub Copilot again"))
        #expect(!labels.contains("OpenAI API key"))

        s.chooseModel(GitHubCopilot.providerName)
        s.copilotSignIn = .signedOut
        labels = await spoken(.agent, s).map(\.label)
        #expect(labels.contains("GitHub Copilot: selected"))
        #expect(labels.contains("Model name"))
        #expect(labels.contains { $0.contains("copilot login") })
        #expect(!labels.contains { $0.hasSuffix("API key") })
        #expect(s.provider == GitHubCopilot.providerName)
    }
}
