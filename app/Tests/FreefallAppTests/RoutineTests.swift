import Foundation
import FreefallCore
import Testing
@testable import FreefallApp

@Suite struct RoutineTests {
    private func search() throws -> RoutinePlan {
        let json = #"""
        {"request":"search for Jev","target":"FixtureApp","steps":[
            {"action":"type","role":"AXTextField","label":"Search","word":3},
            {"action":"press","role":"AXButton","label":"Search"}
        ]}
        """#
        return try JSONDecoder().decode(RoutinePlan.self, from: Data(json.utf8))
    }

    private func permissions(_ url: URL) throws -> Int {
        let attrs = try FileManager.default.attributesOfItem(atPath: url.path)
        return try #require(attrs[.posixPermissions] as? NSNumber).intValue
    }

    @Test func saveAHistoryCandidateAndManagePrivateFiles() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let store = RoutineStore(root: root)
        let event: JSONValue = [
            "task_id": .number(7), "state": .string("done"), "title": .string("search for Jev"),
            "origin": .string("user"), "routine": try JSONValue.from(search()),
        ]
        let t = try Envelope(type: EventType.taskUpdated, ts: 0, data: event).payload(TaskUpdated.self)
        var tasks = [TaskRecord]()
        TaskBook.update(t, session: "one", mode: "dry-run", in: &tasks)
        let plan = try #require(tasks.first?.routine)
        let history = try JSONDecoder().decode([TaskRecord].self, from: JSONEncoder().encode(tasks))
        #expect(history.first?.routine == plan)
        #expect(!FileManager.default.fileExists(atPath: store.directory.path))
        let saved = try store.save(plan, name: "  Weekly   report ")
        #expect(saved.name == "Weekly report")
        let file = store.directory.appendingPathComponent(saved.id.uuidString + ".json")
        #expect(try permissions(file) == 0o600)
        #expect(try permissions(store.directory) == 0o700)
        #expect(try RoutineStore(root: root).load() == [saved])
        #expect(plan.plainText.contains("Type “Jev” into AXTextField “Search”"))
        #expect(plan.plainText.contains("2. Press AXButton “Search”"))
        let bytes = try String(contentsOf: file, encoding: .utf8)
        #expect(bytes.components(separatedBy: "Jev").count == 2)
        #expect(!bytes.contains("#1"))
        #expect(throws: RoutineStore.Problem.duplicate) { try store.save(plan, name: "weekly REPORT") }
        let renamed = try store.save(plan, name: "Search again", replacing: saved)
        #expect(renamed.id == saved.id)
        #expect(try permissions(file) == 0o600)
        #expect(try store.load() == [renamed])
        #expect(throws: RoutineStore.Problem.changed) { try store.delete(saved) }
        try store.delete(renamed)
        #expect(try store.load().isEmpty)
        #expect(!FileManager.default.fileExists(atPath: file.path))
    }

    @Test func replacingAnOlderHistoryFileAlsoMakesTheCandidatePrivate() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try fm.createDirectory(at: root, withIntermediateDirectories: false)
        defer { try? fm.removeItem(at: root) }
        let url = root.appendingPathComponent("history.json")
        try Data("[]".utf8).write(to: url)
        try fm.setAttributes([.posixPermissions: 0o644], ofItemAtPath: url.path)
        let data = try JSONEncoder().encode(search())
        try RoutineStore.writePrivate(data, to: url)
        #expect(try permissions(url) == 0o600)
        #expect(try Data(contentsOf: url) == data)
        #expect(try fm.contentsOfDirectory(atPath: root.path) == ["history.json"])
    }

    @Test func privateHistoryKeepsTheRoutineAndCurrentSessionsPendingTasks() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try fm.createDirectory(at: root, withIntermediateDirectories: false)
        defer { try? fm.removeItem(at: root) }
        let url = root.appendingPathComponent("history.json")
        let plan = try search()
        let start = Date(timeIntervalSince1970: 1_000)
        var tasks = (1...201).map { id in
            TaskRecord(id: String(id), title: plan.request, state: "done", started: start, ended: start, mode: "dry-run")
        }
        tasks[0].routine = plan
        tasks.append(TaskRecord(id: "a", run: "live/a", title: "Active", state: "active", started: start, mode: "dry-run"))
        tasks.append(TaskRecord(id: "q", run: "live/q", title: "Next", state: "queued", started: start, mode: "dry-run"))

        try HistoryStore.write(tasks, session: "live", to: url)
        let saved = try JSONDecoder().decode([TaskRecord].self, from: Data(contentsOf: url))
        #expect(try permissions(url) == 0o600)
        #expect(saved.first?.routine == plan)
        #expect(saved.count == 202)
        #expect(saved.suffix(3).map(\.id) == ["200", "a", "q"])
    }

    @Test func namesNeverBecomePathsAndUnprotectedFilesAreRefused() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let store = RoutineStore(root: root)
        let plan = try search()
        for invalid in ["  ", String(repeating: "a", count: 81), "bad\u{0}name"] {
            #expect(throws: RoutineStore.Problem.invalidName) { try store.save(plan, name: invalid) }
        }
        let row = try store.save(plan, name: "../weekly")
        let file = store.directory.appendingPathComponent(row.id.uuidString + ".json")
        #expect(try store.load() == [row])
        #expect(!FileManager.default.fileExists(atPath: root.appendingPathComponent("weekly.json").path))
        try FileManager.default.setAttributes([.posixPermissions: 0o644], ofItemAtPath: file.path)
        #expect(throws: RoutineStore.Problem.unsafe) { try store.load() }
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
        try FileManager.default.setAttributes([.posixPermissions: 0o777], ofItemAtPath: root.path)
        #expect(throws: RoutineStore.Problem.unsafe) { try store.save(plan, name: "another") }
    }

    @Test func candidateMustBelongToTheSuccessfulUserRun() throws {
        var tasks = [TaskRecord]()
        let plan = try search()
        func update(_ state: String, user: Bool = true, includePlan: Bool = true, title: String = "search for Jev") {
            var t = TaskUpdated(taskID: "1", state: state, title: title, origin: user ? "user" : "model")
            if includePlan { t.routine = plan }
            TaskBook.update(t, session: "fixture", mode: "dry-run", in: &tasks)
        }
        update("active")
        #expect(tasks.first?.routine == nil)
        update("done", user: false)
        #expect(tasks.first?.routine == nil)
        update("done", title: "another request")
        #expect(tasks.first?.routine == nil)
        update("done")
        update("done", includePlan: false)
        #expect(tasks.first?.routine == plan)
        update("active", includePlan: false)
        update("stopped")
        update("done", includePlan: false)
        #expect(tasks.first?.routine == nil)
    }
}
