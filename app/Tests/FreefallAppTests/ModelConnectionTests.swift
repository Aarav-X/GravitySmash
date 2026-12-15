import Foundation
import Testing
@testable import FreefallCore
@testable import FreefallApp

@MainActor @Suite struct ModelConnectionTests {
    @Test func separateDraftsAndResults() async throws {
        let llm = try #require(CustomServer(service: .llm, endpoint: "https://first.example/v1", model: "a"))
        let stt = try #require(CustomServer(service: .stt, endpoint: "https://second.example/asr", model: "b"))
        let first = ModelConnectionTest { args in
            #expect(args == ["test-connection", "llm", "--model=a"])
            return BrainLaunch.Command(executable: "/bin/sh", arguments: ["-c", """
                test "$OPENAI_COMPATIBLE_API_KEY" = "sample" &&
                test -z "$REMOTE_STT_API_KEY" &&
                test "$FREEFALL_OPENAI_COMPATIBLE_BASE_URL" = "https://first.example/v1" &&
                echo 'ok 42'
                """])
        }
        let second = ModelConnectionTest { args in
            #expect(args == ["test-connection", "stt", "--model=b"])
            return BrainLaunch.Command(executable: "/bin/sh", arguments: ["-c", """
                test -z "$OPENAI_COMPATIBLE_API_KEY" &&
                test -z "$REMOTE_STT_API_KEY" &&
                test "$FREEFALL_REMOTE_STT_BASE_URL" = "https://second.example/asr" &&
                echo 'http 401'
                """])
        }
        first.start(llm, draft: " sample ", useSavedKey: false)
        second.start(stt, draft: "", useSavedKey: false)
        #expect(first.status == .running && second.status == .running)
        for _ in 0..<200 where first.status == .running || second.status == .running {
            try await Task.sleep(for: .milliseconds(10))
        }
        #expect(first.status == .success(42))
        #expect(second.status == .failure("HTTP 401 · Check API key or access"))
        first.reset()
        #expect(first.status == .idle)
        #expect(second.status != .idle)
    }

    @Test func editsCancelPendingTest() async throws {
        let model = try #require(CustomServer(service: .llm, endpoint: "https://first.example", model: "a"))
        let test = ModelConnectionTest { _ in
            Issue.record("A cancelled test should not start a request")
            throw BrainLaunch.LaunchError.notInstalled
        }
        test.start(model, draft: "", useSavedKey: false)
        test.reset()
        await Task.yield()
        #expect(test.status == .idle)
    }

    @Test func rejectsUnexpectedOutput() {
        #expect(ModelConnectionTest.Status.parse("ok 325\n") == .success(325))
        #expect(ModelConnectionTest.Status.parse("ok -5") == .failure("Could not run test"))
        #expect(ModelConnectionTest.Status.parse("http 400 private details") == .failure("Could not run test"))
        #expect(ModelConnectionTest.Status.parse("invalid") == .failure("Unexpected API response"))
    }
}
