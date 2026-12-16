import Foundation
import os
import Testing
@testable import FreefallApp

final class HistoryPersistenceTests {
    private let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    private var url: URL { dir.appendingPathComponent("history.json") }
    deinit { try? FileManager.default.removeItem(at: dir) }

    private func record(_ id: String, state: String = "done", session: String = "s") -> TaskRecord {
        TaskRecord(id: id, run: "\(session)/\(id)", title: "Synthetic \(id)", state: state,
                   started: Date(timeIntervalSinceReferenceDate: 100), mode: "guide",
                   steps: [Step(id: "cmd", line: "wait 10", text: "Waited", status: .done)])
    }

    @Test func clockDeadlineDoesNotSlideUnderContinuousUpdates() {
        let written = DispatchSemaphore(value: 0)
        let store = HistoryStore(url: url, window: .milliseconds(50)) { data, url in
            try HistoryStore.writeFile(data, to: url)
            written.signal()
        }
        var task = record("running", state: "active")
        let limit = DispatchTime.now() + .seconds(3)
        repeat {
            task.steps[0].act = (task.steps[0].act ?? 0) + 1
            store.save([task], session: "s", coalesceClocks: true)
            if written.wait(timeout: .now() + .milliseconds(5)) == .success { break }
        } while DispatchTime.now() < limit
        #expect(FileManager.default.fileExists(atPath: url.path))
        #expect(store.flush())
        #expect(store.load() == [task])
    }

    @Test(arguments: [false, true])
    func taskAdvancesDeadlineAndSlowWriteCannotOvertakeNewerClocks(failFirst: Bool) throws {
        let started = DispatchSemaphore(value: 0), release = DispatchSemaphore(value: 0)
        let writes = OSAllocatedUnfairLock(initialState: [String]())
        let store = HistoryStore(url: url, window: .seconds(60)) { data, url in
            let task = try JSONDecoder().decode([TaskRecord].self, from: data)[0]
            if task.state == "done" {
                started.signal()
                #expect(release.wait(timeout: .now() + 3) == .success)
                if failFirst { throw CocoaError(.fileWriteUnknown) }
            }
            try HistoryStore.writeFile(data, to: url)
            writes.withLock { $0.append(task.id) }
        }
        store.save([record("old", state: "active")], session: "s", coalesceClocks: true)
        store.save([record("old")], session: "s")
        try #require(started.wait(timeout: .now() + 3) == .success)
        for i in 1...50 {
            store.save([record("\(i)", state: "active")], session: "s", coalesceClocks: true)
        }
        release.signal()
        #expect(store.flush())
        #expect(writes.withLock { $0 } == (failFirst ? ["50"] : ["old", "50"]))
        #expect(store.load() == [record("50", state: "active")])
    }

    @Test func clearAndDisableDiscardPendingHistory() throws {
        let store = HistoryStore(url: url, window: .seconds(60))
        store.isEnabled = false
        store.save([record("self-test")], session: "s")
        #expect(store.flush())
        #expect(!FileManager.default.fileExists(atPath: dir.path))
        store.isEnabled = true
        store.save([record("saved")], session: "s")
        #expect(store.flush())
        store.save([record("pending")], session: "s", coalesceClocks: true)
        store.isEnabled = false
        #expect(store.load().isEmpty)
        store.save([], session: nil)
        store.isEnabled = true
        #expect(store.flush())
        #expect(store.load() == [record("saved")])
        store.save([record("pending")], session: "s", coalesceClocks: true)
        store.save([], session: nil)
        #expect(try Data(contentsOf: url) == Data("[]".utf8))
        #expect(store.flush())
        #expect(store.load().isEmpty)
    }

    @Test func olderFormatAndSessionRetentionSurviveAtomicReplacement() throws {
        let store = HistoryStore(url: url, window: .seconds(60))
        let old = #"[{"id":"1","title":"Old","state":"done","started":100,"mode":"guide","notes":[],"steps":[]}]"#
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try Data(old.utf8).write(to: url)
        let legacy = try #require(store.load().first)
        #expect(legacy.run == nil)
        let finished = [legacy] + (2...200).map { record("\($0)") }
        let live = [record("active", state: "active"), record("queued", state: "queued")]
        let tasks = finished + [record("stale", state: "active", session: "old")] + live
        store.save(tasks, session: "old", coalesceClocks: true)
        store.save(tasks, session: "s", coalesceClocks: true)
        #expect(store.flush())
        #expect(store.load() == finished + live)
        let attrs = try FileManager.default.attributesOfItem(atPath: url.path)
        #expect((attrs[.posixPermissions] as? NSNumber)?.intValue == 0o600)
    }

    @Test func encodingFailureKeepsLastGoodFileAndNewSaveRecovers() throws {
        let store = HistoryStore(url: url, window: .seconds(60))
        store.save([record("good")], session: "s", coalesceClocks: true)
        #expect(store.flush())
        var bad = record("invalid")
        bad.steps[0].see = .nan
        store.save([bad], session: "s", coalesceClocks: true)
        #expect(!store.flush())
        #expect(store.load() == [record("good")])
        store.save([record("new")], session: "s", coalesceClocks: true)
        #expect(store.flush())
        #expect(store.load() == [record("new")])
    }

    @Test func failedReplacementCleansStagingFileAndCanRetryOnQuit() throws {
        let store = HistoryStore(url: url, window: .seconds(60))
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        store.save([record("retry")], session: "s", coalesceClocks: true)
        #expect(!store.flush())
        #expect(try FileManager.default.contentsOfDirectory(atPath: dir.path) == ["history.json"])
        try FileManager.default.removeItem(at: url)
        #expect(store.flush())
        #expect(store.load() == [record("retry")])
    }

    // Run with --filter HistoryPersistenceTests/syntheticBurstAB. Times are
    // diagnostic only; compare decoded records and actual writes, not JSON key order.
    @Test func syntheticBurstAB() throws {
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let baseline = dir.appendingPathComponent("baseline.json")
        let seed = (1...200).map { record("\($0)") }
        let reports = 64
        var tasks = seed
        let clock = ContinuousClock()
        var bytes = 0
        let sync = try clock.measure {
            for i in 1...reports {
                tasks[0].steps[0].act = Double(i)
                let data = try JSONEncoder().encode(TaskBook.retainingHistory(tasks, session: "s"))
                try data.write(to: baseline, options: .atomic)
                bytes += data.count
            }
        }
        let writes = OSAllocatedUnfairLock(initialState: [Int]())
        let store = HistoryStore(url: url) { data, url in
            try HistoryStore.writeFile(data, to: url)
            writes.withLock { $0.append(data.count) }
        }
        tasks = seed
        let submit = clock.measure {
            for i in 1...reports {
                tasks[0].steps[0].act = Double(i)
                store.save(tasks, session: "s", coalesceClocks: true)
            }
        }
        let drain = clock.measure { #expect(store.flush()) }
        #expect(store.flush())
        let sizes = writes.withLock { $0 }
        #expect(sizes.count == 1)
        let expected = try JSONDecoder().decode([TaskRecord].self, from: Data(contentsOf: baseline))
        #expect(store.load() == expected)
        print("History A/B: \(seed.count) records, A \(reports) writes \(bytes) bytes \(sync); "
            + "B \(sizes.count) writes \(sizes.reduce(0, +)) bytes, submit \(submit), with flush \(submit + drain)")
    }
}
