import Foundation
import FreefallClient
import FreefallCore

/// Each editor gets an independent one-shot helper. Testing a draft never
/// saves it, starts a session or changes the running brain.
@MainActor final class ModelConnectionTest: ObservableObject {
    enum Status: Equatable {
        case idle, running, success(Int), failure(String)

        static func parse(_ line: String) -> Self {
            let words = line.split(whereSeparator: \.isWhitespace)
            let value = words.count == 2 ? Int(words[1]) : nil
            switch words.first {
            case "ok":
                if let ms = value, ms >= 0 { return .success(ms) }
            case "http":
                if let code = value, (300...599).contains(code) {
                    let hint: String
                    switch code {
                    case 300...399: hint = "Use the final URL"
                    case 401, 403: hint = "Check API key or access"
                    case 404: hint = "Check endpoint or model"
                    case 400, 422: hint = "Check model or API format"
                    case 429: hint = "Rate limit reached"
                    case 500...599: hint = "Server error"
                    default: hint = "Request refused"
                    }
                    return .failure("HTTP \(code) · \(hint)")
                }
            case "timeout": return .failure("Timed out after 30 seconds")
            case "tls": return .failure("Could not verify server certificate")
            case "connect": return .failure("Cannot reach server")
            case "invalid": return .failure("Unexpected API response")
            default: break
            }
            return .failure("Could not run test")
        }
    }

    @Published private(set) var status = Status.idle
    private let tool: ([String]) throws -> BrainLaunch.Command
    private var process: Process?
    private var launch: Task<Void, Never>?

    init(tool: @escaping ([String]) throws -> BrainLaunch.Command = BrainProcess.tool) {
        self.tool = tool
    }

    func reset() {
        launch?.cancel()
        launch = nil
        if let process, process.isRunning { process.terminate() }
        process = nil
        status = .idle
    }

    func start(_ server: CustomServer, draft: String, useSavedKey: Bool) {
        reset()
        status = .running
        launch = Task { [weak self] in
            var token = draft.trimmingCharacters(in: .whitespacesAndNewlines)
            if token.isEmpty, useSavedKey {
                let saved = await Task.detached { KeychainStore.read(account: server.account) }.value
                guard !Task.isCancelled else { return }
                guard let saved else {
                    self?.status = .failure("Keychain access failed")
                    return
                }
                token = saved
            }
            guard !Task.isCancelled else { return }
            self?.run(server, token: token)
        }
    }

    private func run(_ server: CustomServer, token: String) {
        do {
            let cmd = try tool(["test-connection", server.service.rawValue.lowercased(), "--model=" + server.model])
            let p = Process(), output = Pipe()
            p.executableURL = URL(fileURLWithPath: cmd.executable)
            p.arguments = cmd.arguments
            var env = ProcessInfo.processInfo.environment
            for service in CustomServer.Service.allCases { env.removeValue(forKey: service.key) }
            env.merge(server.environment) { _, value in value }
            if !token.isEmpty { env[server.service.key] = token }
            p.environment = env
            p.standardInput = FileHandle.nullDevice
            p.standardError = FileHandle.nullDevice
            p.standardOutput = output
            p.terminationHandler = { [weak self] finished in
                let data = output.fileHandleForReading.readDataToEndOfFile()
                let line = finished.terminationStatus == 0 ? String(decoding: data, as: UTF8.self) : ""
                Task { @MainActor in
                    guard let self, self.process === finished else { return }
                    self.process = nil
                    self.status = .parse(line)
                }
            }
            process = p
            try p.run()
        } catch {
            process = nil
            status = .failure("Could not start test")
        }
    }
}
