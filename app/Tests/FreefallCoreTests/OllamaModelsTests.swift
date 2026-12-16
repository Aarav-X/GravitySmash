import Foundation
import Testing
@testable import FreefallCore

/// The Local provider's menu: Ollama's installed vision models.

// Shaped like Ollama's own answers (trimmed).
private let tagsFixture = Data("""
{"models": [
  {"name": "llama3.2:3b", "model": "llama3.2:3b", "size": 2019393189, "details": {"family": "llama"}},
  {"name": "qwen2.5vl:7b", "model": "qwen2.5vl:7b", "size": 5969245856, "details": {"family": "qwen25vl"}},
  {"name": "gemma4:26b", "model": "gemma4:26b", "size": 17000000000},
  {"name": "Llava:13b", "model": "Llava:13b"},
  {"model": "gemma3:4b"},
  {"name": "gemma4:26b", "model": "gemma4:26b"}
]}
""".utf8)

private func showFixture(_ caps: [String]) -> Data {
    let list = caps.map { "\"\($0)\"" }.joined(separator: ", ")
    return Data("""
    {"license": "…", "modelfile": "…", "details": {"format": "gguf"}, "capabilities": [\(list)], "modified_at": "2026-12-01T10:00:00Z"}
    """.utf8)
}

private let vision: Set<String> = ["qwen2.5vl:7b", "gemma4:26b", "Llava:13b", "gemma3:4b"]

/// A stub Ollama: `/api/tags` answers the fixture, `/api/show` says vision for `vision`.
private func stub(tags: Data? = tagsFixture, delay: Duration = .zero) -> @Sendable (URLRequest) async -> Data? {
    { request in
        if delay > .zero { try? await Task.sleep(for: delay) }
        switch request.url?.path {
        case "/api/tags": return tags
        case "/api/show":
            guard let body = request.httpBody,
                  let json = try? JSONSerialization.jsonObject(with: body) as? [String: String],
                  let model = json["model"] else { return nil }
            return showFixture(vision.contains(model) ? ["completion", "vision"] : ["completion", "tools"])
        default: return nil
        }
    }
}

@Test func tagsParseEachInstalledModelOnce() {
    #expect(OllamaModels.installed(tags: tagsFixture) == ["llama3.2:3b", "qwen2.5vl:7b", "gemma4:26b", "Llava:13b", "gemma3:4b"])
    #expect(OllamaModels.installed(tags: Data("{\"models\": []}".utf8)).isEmpty)
    #expect(OllamaModels.installed(tags: Data("not json".utf8)).isEmpty)
    #expect(OllamaModels.installed(tags: Data("{\"error\": \"x\"}".utf8)).isEmpty)
}

@Test func showSaysWhetherAModelSeesImages() {
    #expect(OllamaModels.seesImages(show: showFixture(["completion", "vision"])))
    #expect(!OllamaModels.seesImages(show: showFixture(["completion", "tools"])))
    #expect(!OllamaModels.seesImages(show: Data("{\"details\": {}}".utf8)))  // an Ollama too old to say
    #expect(!OllamaModels.seesImages(show: Data("".utf8)))
}

@Test func theDefaultComesFirstAndAloneIsBestValue() {
    let e = OllamaModels.entries(vision: ["gemma4:26b", "qwen2.5vl:7b", "Llava:13b", "gemma3:4b"])
    #expect(e.map(\.id) == ["qwen2.5vl:7b", "gemma3:4b", "gemma4:26b", "Llava:13b"])
    #expect(e.map(\.name) == e.map(\.id))  // the tag is the title
    #expect(e.map(\.tag) == [ModelCatalog.bestValue, nil, nil, nil])
    #expect(e.allSatisfy { $0.price == "Free · runs on this Mac" && $0.seesImages })
}

@Test func withoutTheDefaultNoModelIsBestValue() {
    let e = OllamaModels.entries(vision: ["gemma4:31b", "gemma4:26b", "gemma3:4b"])
    #expect(e.map(\.id) == ["gemma3:4b", "gemma4:26b", "gemma4:31b"])
    #expect(e.allSatisfy { $0.tag == nil })
}

@Test func noVisionModelFallsBackToTheDefault() {
    let e = OllamaModels.entries(vision: [])
    #expect(e == OllamaModels.fallback)
    #expect(e.map(\.id) == [BrainLaunch.provider(named: "Local").defaultModel])
    #expect(e.first?.price == "Free · runs on this Mac")
}

@Test func theServerIsTheBrainsOllamaWithoutItsV1Path() {
    #expect(OllamaModels.server(baseURL: nil)?.absoluteString == "http://127.0.0.1:11434")
    #expect(OllamaModels.server(baseURL: "  ")?.absoluteString == "http://127.0.0.1:11434")
    #expect(OllamaModels.server(baseURL: "http://localhost:11434/v1")?.absoluteString == "http://localhost:11434")
    #expect(OllamaModels.server(baseURL: "http://localhost:11434/v1/")?.absoluteString == "http://localhost:11434")
    #expect(OllamaModels.server(baseURL: "http://127.0.0.1:9999")?.absoluteString == "http://127.0.0.1:9999")
    #expect(OllamaModels.server(baseURL: "https://gpu.lan/ollama/v1")?.absoluteString == "https://gpu.lan/ollama")
    #expect(OllamaModels.server(baseURL: "file:///etc/passwd") == nil)
    #expect(OllamaModels.server(baseURL: "localhost:11434") == nil)
    let server = OllamaModels.server(baseURL: nil)!
    #expect(OllamaModels.tagsRequest(server: server).url?.absoluteString == "http://127.0.0.1:11434/api/tags")
    let show = OllamaModels.showRequest(server: server, model: "gemma4:26b")
    #expect(show.url?.absoluteString == "http://127.0.0.1:11434/api/show")
    #expect(show.httpMethod == "POST")
    #expect(show.httpBody.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: String] } == ["model": "gemma4:26b"])
}

@Test func discoverKeepsOnlyVisionModels() async {
    let e = await OllamaModels.discover(baseURL: "http://localhost:11434/v1", send: stub())
    #expect(e.map(\.id) == ["qwen2.5vl:7b", "gemma3:4b", "gemma4:26b", "Llava:13b"])
    #expect(!e.map(\.id).contains("llama3.2:3b"))
}

@Test func discoverAsksOnlyThatServer() async {
    final class Seen: @unchecked Sendable {
        let lock = NSLock()
        var hosts = Set<String>()
    }
    let seen = Seen()
    let inner = stub()
    _ = await OllamaModels.discover(baseURL: "http://127.0.0.1:9999/v1") { r in
        seen.lock.withLock { _ = seen.hosts.insert("\(r.url?.host ?? ""):\(r.url?.port ?? 0)") }
        return await inner(r)
    }
    #expect(seen.hosts == ["127.0.0.1:9999"])
}

@Test func noAnswerOrASlowOneFallsBack() async {
    let down = await OllamaModels.discover(baseURL: nil, send: stub(tags: nil))
    #expect(down == OllamaModels.fallback)
    let slow = await OllamaModels.discover(baseURL: nil, timeout: .milliseconds(50), send: stub(delay: .seconds(5)))
    #expect(slow == OllamaModels.fallback)
    let notHTTP = await OllamaModels.discover(baseURL: "ftp://x", send: stub())
    #expect(notHTTP == OllamaModels.fallback)
}

@Test func noVisionModelInstalledFallsBack() async {
    let onlyText = Data("{\"models\": [{\"name\": \"llama3.2:3b\"}]}".utf8)
    #expect(await OllamaModels.discover(baseURL: nil, send: stub(tags: onlyText)) == OllamaModels.fallback)
}
