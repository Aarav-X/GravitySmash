import Foundation
import FreefallCore
import Testing
@testable import FreefallClient

/// These sessions have no socket, screen capture, input tap or microphone.
@Suite struct RoutineSessionTests {
    private func config() -> SessionConfig {
        var cfg = SessionConfig()
        cfg.routinesEnabled = true
        cfg.inputTap = false
        cfg.mode = .dryRun
        cfg.captureMode = .app
        cfg.targetApp = "FixtureApp"
        return cfg
    }

    private func created(_ supported: Bool = true) -> Envelope {
        var data: JSONValue = ["session": .string("fixture")]
        if supported { data = ["session": .string("fixture"), "routines": .bool(true)] }
        return Envelope(type: EventType.sessionCreated, ts: 1, data: data)
    }

    @Test func onlyTheChildsLocalEndpointQualifies() throws {
        let endpoint = (host: "127.0.0.1", port: 8765)
        let local = try #require(URL(string: "ws://127.0.0.1:8765/v1/session"))
        #expect(BrainProcess.matches(local, endpoint))
        #expect(!BrainProcess.matches(local, nil))
        #expect(!BrainProcess.matches(local, ("127.0.0.1", 8877)))
        let remote = try #require(URL(string: "wss://remote.invalid:8765/v1/session"))
        #expect(!BrainProcess.matches(remote, endpoint))
    }

    @Test func olderBrainsAndOtherCaptureScopesNeverGetTheCatalogOrRun() {
        var excluded = [SessionConfig]()
        var cfg = config()
        cfg.routinesEnabled = false
        excluded.append(cfg)
        cfg = config()
        cfg.captureMode = .screen
        excluded.append(cfg)
        cfg = config()
        cfg.targetApp = nil
        excluded.append(cfg)
        cfg = config()
        cfg.mode = .guide
        excluded.append(cfg)
        cfg = config()
        cfg.captureEnabled = false
        excluded.append(cfg)
        cfg = config()
        cfg.brainURL = URL(string: "wss://remote.invalid/v1/session")!
        excluded.append(cfg)

        for invalid in excluded {
            let s = ClientSession(config: invalid)
            #expect(!s.capabilities.contains("routines"))
            s.handle(created())
            #expect(!s.supportsRoutines)
        }
        let older = ClientSession(config: config())
        var sent = [Envelope]()
        older.connection.sentTap = { sent.append($0) }
        older.handle(created(false))
        older.setRoutines([])
        older.runRoutine("weekly report")
        #expect(sent.isEmpty)
    }

    @Test func candidatesMustMatchTheConnectionAndTargetBeforeReachingHistory() throws {
        let s = ClientSession(config: config())
        var tasks = [TaskUpdated]()
        s.events.task = { tasks.append($0) }
        func receive(_ session: String, _ target: String) {
            let data: JSONValue = [
                "task_id": .number(1), "title": "weekly", "state": "done", "origin": "user",
                "routine": ["request": "weekly", "target": .string(target),
                            "steps": [["action": "press", "role": "AXButton", "label": "Export"]]],
            ]
            s.handle(Envelope(type: EventType.taskUpdated, session: session, ts: 0, data: data))
        }
        receive("fixture", "FixtureApp")
        s.handle(created())
        receive("previous", "FixtureApp")
        receive("fixture", "OtherApp")
        receive("fixture", "FixtureApp")
        #expect(tasks.map { $0.routine != nil } == [false, false, false, true])
    }

    @Test func registerOnlyThisAppThenRequestAnExplicitRun() throws {
        let s = ClientSession(config: config())
        #expect(s.capabilities.contains("routines"))
        var sent = [Envelope]()
        s.connection.sentTap = { sent.append($0) }
        let json = #"""
        {"name":"weekly report","plan":{"request":"export report","target":"FixtureApp",
         "steps":[{"action":"press","role":"AXButton","label":"Export"}]}}
        """#
        let row = try JSONDecoder().decode(NamedRoutine.self, from: Data(json.utf8))
        var other = row
        other.name = "other"
        other.plan.target = "AnotherApp"
        s.setRoutines([row, other])
        #expect(sent.isEmpty)
        s.handle(created())
        s.setRoutines([row, other])
        s.runRoutine(row.name)
        s.setRoutines([])
        #expect(sent.map(\.type) == [EventType.routinesSet, EventType.inputTextAppend, EventType.routinesSet])
        let rows = try #require(sent.first?.data["routines"]?.array)
        #expect(rows.count == 1)
        #expect(rows.first?["name"]?.string == row.name)
        let request = try #require(sent.first { $0.type == EventType.inputTextAppend })
        #expect(request.data["routine_only"]?.bool == true)
        #expect(request.data["text"]?.string == "run weekly report")
        #expect(request.data["replay"] == nil)
        #expect(sent.last?.data["routines"]?.array?.isEmpty == true)
    }
}
