import Foundation
import Testing
@testable import FreefallCore

/// The Custom provider: a user's own OpenAI-compatible server (…/v1), an
/// optional key, and a model picked from the server's list or typed by hand.
@Suite struct CustomEndpointTests {
    @Test func isAProviderTheBrainRunsAsOpenAICompatible() {
        let p = BrainLaunch.provider(named: "Custom")
        #expect(p.name == "Custom")
        #expect(p.vendor == "openai-compatible")
        #expect(p.keyAccount == "OPENAI_COMPATIBLE_API_KEY")
        #expect(p.keyOptional)
        #expect(BrainLaunch.spec(provider: "Custom", model: "qwen2.5-vl-7b") == "openai-compatible:qwen2.5-vl-7b")
        #expect(BrainLaunch.keyAccounts.contains("OPENAI_COMPATIBLE_API_KEY"))
    }

    @Test func normalizesWhatPeoplePaste() {
        #expect(CustomEndpoint.normalize(" http://box.lan:8000/v1/ ") == "http://box.lan:8000/v1")
        #expect(CustomEndpoint.normalize("http://box.lan:8000/v1/models") == "http://box.lan:8000/v1")
        #expect(CustomEndpoint.normalize("http://box.lan:8000/v1/chat/completions") == "http://box.lan:8000/v1")
        #expect(CustomEndpoint.normalize("http://box.lan:8000") == "http://box.lan:8000/v1")
        #expect(CustomEndpoint.normalize("http://box.lan:8000/") == "http://box.lan:8000/v1")
        #expect(CustomEndpoint.normalize("https://gw.example.com/api/v1") == "https://gw.example.com/api/v1")
        #expect(CustomEndpoint.normalize("") == "")
    }

    @Test func followsTheBrainsRuleForCleartext() {
        #expect(CustomEndpoint.isCleartextRemote("http://192.168.1.20:8000/v1"))
        #expect(CustomEndpoint.isCleartextRemote("http://gpu-box.local:8000/v1"))
        #expect(!CustomEndpoint.isCleartextRemote("http://127.0.0.1:8000/v1"))
        #expect(!CustomEndpoint.isCleartextRemote("http://localhost:1234/v1"))
        #expect(!CustomEndpoint.isCleartextRemote("https://gw.example.com/v1"))

        #expect(CustomEndpoint.problem(baseURL: "http://192.168.1.20:8000/v1", allowCleartext: false) != nil)
        #expect(CustomEndpoint.problem(baseURL: "http://192.168.1.20:8000/v1", allowCleartext: true) == nil)
        #expect(CustomEndpoint.problem(baseURL: "http://localhost:8000/v1", allowCleartext: false) == nil)
        #expect(CustomEndpoint.problem(baseURL: "", allowCleartext: true) != nil)
        #expect(CustomEndpoint.problem(baseURL: "box.lan:8000", allowCleartext: true) != nil)
        #expect(CustomEndpoint.problem(baseURL: "ftp://box.lan/v1", allowCleartext: true) != nil)
        #expect(CustomEndpoint.problem(baseURL: "https://user:pw@example.com/v1", allowCleartext: true) != nil)
        #expect(CustomEndpoint.problem(baseURL: "https://box.lan/v1?key=sk-x", allowCleartext: true) != nil)
        #expect(CustomEndpoint.problem(baseURL: "https://box.lan/v1#frag", allowCleartext: true) != nil)
    }

    @Test func originsNameOneServer() {
        #expect(CustomEndpoint.origin("http://Box.LAN:8000/v1") == "http://box.lan:8000")
        #expect(CustomEndpoint.origin("box.lan") == nil)
        #expect(CustomEndpoint.origin("https://gw.example.com/openai/v1") == "https://gw.example.com:443")
        #expect(CustomEndpoint.origin("http://box.lan/v1") == "http://box.lan:80")
    }

    @Test func aCredentialTypedIntoTheAddressIsNeverStored() {
        #expect(CustomEndpoint.storable("https://user:s3cret@example.com/v1") == "https://example.com/v1")
        #expect(CustomEndpoint.storable("https://box.lan/v1?api_key=s3cret#x") == "https://box.lan/v1")
        #expect(CustomEndpoint.storable("http://box.lan:8000/v1") == "http://box.lan:8000/v1")
        #expect(CustomEndpoint.storable("not a url with s3cret@") == "")
        // The disclosure never shows text it cannot parse.
        #expect(Disclosure.customServer(baseURL: "http://") == "the server you entered")
    }

    @Test func brainEnvironmentCarriesTheURLAndOnlyANeededCleartextOptIn() {
        #expect(CustomEndpoint.environment(baseURL: "http://box.lan:8000", allowCleartext: true)
            == ["FREEFALL_OPENAI_COMPATIBLE_BASE_URL": "http://box.lan:8000/v1",
                "FREEFALL_ALLOW_CLEARTEXT_BASE_URL": "http://box.lan:8000"])  // this server only, never "1"
        #expect(CustomEndpoint.environment(baseURL: "http://box.lan:8000/v1", allowCleartext: false)
            == ["FREEFALL_OPENAI_COMPATIBLE_BASE_URL": "http://box.lan:8000/v1"])
        // https or this Mac never turns the brain's cleartext switch on.
        #expect(CustomEndpoint.environment(baseURL: "https://gw.example.com/v1", allowCleartext: true)
            == ["FREEFALL_OPENAI_COMPATIBLE_BASE_URL": "https://gw.example.com/v1"])
        #expect(CustomEndpoint.environment(baseURL: "  ", allowCleartext: true).isEmpty)
    }

    @Test func childEnvironmentSetsTheSettingsOverInheritedOnes() {
        let env = BrainLaunch.childEnvironment(
            base: ["FREEFALL_OPENAI_COMPATIBLE_BASE_URL": "http://old/v1", "OPENAI_COMPATIBLE_API_KEY": "inherited"],
            keys: ["OPENAI_COMPATIBLE_API_KEY": "sk-from-keychain"],
            settings: ["FREEFALL_OPENAI_COMPATIBLE_BASE_URL": "http://127.0.0.1:8000/v1"])
        #expect(env["FREEFALL_OPENAI_COMPATIBLE_BASE_URL"] == "http://127.0.0.1:8000/v1")
        #expect(env["OPENAI_COMPATIBLE_API_KEY"] == "sk-from-keychain")
        #expect(env["FREEFALL_APP_KEYS"] == "OPENAI_COMPATIBLE_API_KEY")  // the URL is not a key
    }

    @Test func modelsRequestSendsTheKeyOnlyWhenThereIsOne() throws {
        let withKey = try #require(CustomEndpoint.modelsRequest(baseURL: "http://localhost:8000/v1", key: "sk-local-123",
                                                                allowCleartext: false))
        #expect(withKey.url?.absoluteString == "http://localhost:8000/v1/models")
        #expect(withKey.value(forHTTPHeaderField: "Authorization") == "Bearer sk-local-123")
        let without = try #require(CustomEndpoint.modelsRequest(baseURL: "http://localhost:8000/v1", key: " ",
                                                                allowCleartext: false))
        #expect(without.value(forHTTPHeaderField: "Authorization") == nil)
        // A URL the brain would refuse never gets the key.
        #expect(CustomEndpoint.modelsRequest(baseURL: "http://box.lan:8000/v1", key: "sk-local-123", allowCleartext: false) == nil)
    }

    @Test func parsesOpenAIAndOllamaModelLists() {
        func ids(_ json: String) -> [String]? { CustomEndpoint.parseCatalog(Data(json.utf8))?.ids }
        #expect(ids(#"{"object":"list","data":[{"id":"qwen2.5-vl-7b"},{"id":"Llama-3.2-11B-Vision"},{"id":"qwen2.5-vl-7b"}]}"#)
            == ["Llama-3.2-11B-Vision", "qwen2.5-vl-7b"])
        #expect(ids(#"{"models":[{"name":"qwen2.5vl:7b"},{"name":"gemma3:12b"}]}"#) == ["gemma3:12b", "qwen2.5vl:7b"])
        #expect(ids(#"[{"model":"a","input_modalities":["text"]},"b"]"#) == ["a", "b"])
        #expect(CustomEndpoint.parseCatalog(Data(#"[{"model":"a","input_modalities":["text"]}]"#.utf8))?.textOnly == ["a"])
        #expect(ids(#"{"data":[]}"#) == [])
        #expect(ids("<html>not found</html>") == nil)
        #expect(ids(#"{"error":"nope"}"#) == nil)
    }

    @Test func aHugeModelListIsCut() {
        let many = (0..<(CustomEndpoint.maxModels + 50)).map { #"{"id":"m\#($0)"}"# }.joined(separator: ",")
        #expect(CustomEndpoint.parseCatalog(Data(#"{"data":[\#(many)]}"#.utf8))?.ids.count == CustomEndpoint.maxModels)
    }

    @Test func listResultsSayWhatToDo() async {
        func list(_ status: Int?, _ body: String = "", key: String? = "sk-x") async -> CustomEndpoint.ListResult {
            await CustomEndpoint.listModels(baseURL: "http://127.0.0.1:8000/v1", key: key, allowCleartext: false) { _ in
                status.map { .http(status: $0, body: Data(body.utf8)) } ?? .failed(nil)
            }
        }
        #expect(await list(200, #"{"data":[{"id":"m1"}]}"#) == .models(["m1"]))
        #expect(await list(200, #"{"data":[]}"#) == .empty)
        #expect(await list(401) == .refused)
        #expect(await list(403) == .refused)
        #expect(await list(401, key: nil) == .needsKey)  // no key sent: ask for one, do not call it refused
        guard case .unavailable = await list(404) else { Issue.record("404 should be unavailable"); return }
        guard case .unavailable = await list(500) else { Issue.record("500 should be unavailable"); return }
        guard case .unavailable = await list(nil) else { Issue.record("no answer should be unavailable"); return }
        guard case .unavailable = await list(200, "not json") else { Issue.record("not a list"); return }
        #expect(CustomEndpoint.ListResult.models(["a"]).reached)
        #expect(CustomEndpoint.ListResult.empty.reached)
        #expect(!CustomEndpoint.ListResult.refused.reached)
    }

    @Test func aURLTheBrainWouldRefuseIsNeverAsked() async {
        var asked = false
        let r = await CustomEndpoint.listModels(baseURL: "http://box.lan:8000/v1", key: "sk-x", allowCleartext: false) { _ in
            asked = true
            return .http(status: 200, body: Data())
        }
        #expect(!asked)
        guard case .invalid = r else { Issue.record("expected invalid, got \(r)"); return }
    }

    @Test func aMissingKeyNeverBlocksCustom() {
        #expect(!ModelChoice.needsRealModel(provider: "Custom", keySaved: { _ in false }))
        #expect(ModelChoice.offer(provider: "Custom", chatgpt: .missing, keySaved: { _ in false }) == nil)
        // A saved Custom key never pulls Demo onto a server that may not be set up.
        #expect(ModelChoice.providerAfterSavingKey(current: "Demo", account: "OPENAI_COMPATIBLE_API_KEY") == nil)
        #expect(ModelChoice.offer(provider: "Demo", chatgpt: .missing,
                                  keySaved: { $0 == "OPENAI_COMPATIBLE_API_KEY" })?.provider == nil)
        // Nor does the first-launch pick choose Custom from its key alone.
        let first = ModelChoice.firstWorking(keySaved: { $0 == "OPENAI_COMPATIBLE_API_KEY" }, chatgpt: .missing, ollamaModels: [])
        #expect(first.provider != CustomEndpoint.providerName)
    }

    @Test func disclosureNamesARemoteServer() {
        let lan = Disclosure.recipients(provider: "Custom", model: "m", liveProvider: nil, openAIKey: false,
                                        localBaseURL: "http://gpu-box.lan:8000/v1")
        #expect(lan == ["the server at gpu-box.lan"])
        let local = Disclosure.recipients(provider: "Custom", model: "m", liveProvider: nil, openAIKey: false,
                                          localBaseURL: "http://127.0.0.1:8000/v1")
        #expect(local.isEmpty)
        #expect(Disclosure.notesRecipient(provider: "Custom", model: "m", localBaseURL: "https://gw.example.com/v1")
            == "the server at gw.example.com")
        // Ollama keeps its own wording.
        #expect(Disclosure.recipients(provider: "Local", liveProvider: nil, openAIKey: false,
                                      localBaseURL: "http://gpu.lan:11434/v1") == ["the Ollama server at gpu.lan"])
    }

    @Test func httpToAnotherComputerGoesThroughCurlWithTheKeyOnStdin() throws {
        let remote = try #require(CustomEndpoint.modelsRequest(baseURL: "http://gpu-box.tail1234.ts.net:8080/v1",
                                                               key: "sk-\"quoted\\", allowCleartext: true))
        #expect(CustomEndpoint.needsCurl(remote))
        let config = try #require(CustomEndpoint.curlConfig(remote))
        #expect(config.contains(#"url = "http://gpu-box.tail1234.ts.net:8080/v1/models""#))
        #expect(config.contains(#"header = "Authorization: Bearer sk-\"quoted\\""#))
        // The key is never an argument, and ~/.curlrc is never read.
        #expect(CustomEndpoint.curlArguments.first == "-q")
        #expect(!CustomEndpoint.curlArguments.joined().contains("sk-"))

        let local = try #require(CustomEndpoint.modelsRequest(baseURL: "http://127.0.0.1:8080/v1", key: nil, allowCleartext: false))
        #expect(!CustomEndpoint.needsCurl(local))
        let tls = try #require(CustomEndpoint.modelsRequest(baseURL: "https://gw.example.com/v1", key: nil, allowCleartext: false))
        #expect(!CustomEndpoint.needsCurl(tls))
    }

    @Test func aKeyWithALineBreakNeverReachesCurlsConfig() throws {
        var req = URLRequest(url: URL(string: "http://box.lan/v1/models")!)
        req.setValue("Bearer a\nurl = \"http://evil/\"", forHTTPHeaderField: "Authorization")
        // Foundation already drops such a header; either way no second line reaches curl.
        let config = CustomEndpoint.curlConfig(req)
        #expect(config.map { !$0.contains("evil") } ?? true)
        #expect(config.map { $0.split(separator: "\n").allSatisfy { $0.hasPrefix("url = ") || $0.hasPrefix("header = ") } } ?? true)
    }

    @Test func readsCurlsReply() {
        let ok = CustomEndpoint.curlReply(stdout: Data("{\"data\":[]}\n200".utf8), exitCode: 0, host: "box")
        #expect(ok == .http(status: 200, body: Data("{\"data\":[]}".utf8)))
        let multiline = CustomEndpoint.curlReply(stdout: Data("{\n}\n401".utf8), exitCode: 0, host: "box")
        #expect(multiline == .http(status: 401, body: Data("{\n}".utf8)))
        guard case .failed(let why?) = CustomEndpoint.curlReply(stdout: Data(), exitCode: 6, host: "box") else {
            Issue.record("exit 6 should explain"); return
        }
        #expect(why.contains("Could not find box"))
        guard case .failed = CustomEndpoint.curlReply(stdout: Data("garbage".utf8), exitCode: 0, host: "box") else {
            Issue.record("no status line"); return
        }
    }

    @Test func marksTextOnlyModelsAndNeverPicksOneFirst() async {
        // The shape synthetic.new returns: alphabetically, a text-only model comes first.
        let body = #"{"data":[{"id":"hf:Amazon-FMR/Ergo","input_modalities":["text"]},"#
            + #"{"id":"hf:zai-org/GLM-5.3-Flash","input_modalities":["text","image"]},"#
            + #"{"id":"or/model","architecture":{"input_modalities":["text"]}},{"id":"plain"}]}"#
        let r = await CustomEndpoint.listModels(baseURL: "https://api.synthetic.new/openai/v1", key: nil,
                                                allowCleartext: false) { _ in .http(status: 200, body: Data(body.utf8)) }
        guard case .models(let ids, let textOnly) = r else { Issue.record("expected models, got \(r)"); return }
        #expect(textOnly == ["hf:Amazon-FMR/Ergo", "or/model"])  // a model that does not say is not marked
        #expect(CustomEndpoint.firstVisionModel(ids, textOnly: textOnly) == "hf:zai-org/GLM-5.3-Flash")
        #expect(CustomEndpoint.firstVisionModel(["a"], textOnly: ["a"]) == nil)  // all text only: the user picks
        #expect(r.message.contains("text only"))
        // synthetic.new ids carry colons: the brain splits the spec at the first one only.
        #expect(BrainLaunch.spec(provider: "Custom", model: "hf:zai-org/GLM-5.3-Flash") == "openai-compatible:hf:zai-org/GLM-5.3-Flash")
        #expect(CustomEndpoint.normalize("https://api.synthetic.new/openai/v1/") == "https://api.synthetic.new/openai/v1")
    }

    @Test func thinkingOffIsNoneWhateverTheModelListClaims() {
        #expect(CustomEndpoint.effort(.off) == "none")
        #expect(CustomEndpoint.effort(.low) == "low")
        #expect(CustomEndpoint.effort(.server) == "")  // sends none, and overrides a config file's effort
    }

    @Test func theBrainGetsTheEffort() {
        let env = CustomEndpoint.environment(baseURL: "https://api.synthetic.new/openai/v1", allowCleartext: false, effort: "none")
        #expect(env["FREEFALL_REASONING_EFFORT"] == "none")
        #expect(CustomEndpoint.environment(baseURL: "https://x.dev/v1", allowCleartext: false, effort: "")["FREEFALL_REASONING_EFFORT"] == "")
    }
}
