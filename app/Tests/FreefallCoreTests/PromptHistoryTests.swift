import FreefallCore
import Testing

@Test func promptHistoryRestoresTheExactDraftAndStopsAtBothEnds() {
    var history = PromptHistory()
    #expect(history.older(from: "draft") == nil)
    history.record("打开计算器")
    history.record("scroll down")
    history.record("scroll down")
    #expect(history.newer() == nil)
    #expect(history.older(from: "  未完成 🎯 ") == "scroll down")
    #expect(history.older(from: "scroll down") == "打开计算器")
    #expect(history.older(from: "打开计算器") == "打开计算器")
    #expect(history.newer() == "scroll down")
    #expect(history.newer() == "  未完成 🎯 ")
    #expect(history.newer() == nil)
}

@Test func promptHistoryResetsOnEditAndSubmission() {
    var history = PromptHistory()
    history.record("first")
    #expect(history.older(from: "") == "first")
    history.reset()
    #expect(history.newer() == nil)
    #expect(history.older(from: "edited") == "first")
    #expect(history.newer() == "edited")
    #expect(history.older(from: "") == "first")
    history.record("second")
    #expect(history.newer() == nil)
    #expect(history.older(from: "") == "second")
    #expect(history.newer() == "")
}

@Test func promptHistoryIsBoundedAndSkipsSensitiveOrTruncatedRequests() {
    var history = PromptHistory()
    for i in 0...MemoryStore.maxTasks { history.record("task \(i)") }
    history.record("")
    history.record("enter my password")
    history.record(String(repeating: "a", count: MemoryStore.maxEntryChars + 1))
    for i in (1...MemoryStore.maxTasks).reversed() {
        #expect(history.older(from: "") == "task \(i)")
    }
    #expect(history.older(from: "") == "task 1")
}
