import Foundation

/// The Custom provider: any server that speaks the OpenAI API (vLLM,
/// llama.cpp, LM Studio, Ollama, a gateway) at a base URL the user types,
/// such as `http://gpu-box.lan:8000/v1`. The key is optional. The brain runs
/// it as `openai-compatible:<model>` and reads the URL from
/// FREEFALL_OPENAI_COMPATIBLE_BASE_URL, which the app sets only for the brain
/// it starts. Pure, so the URL rules and the model list are tested.
public enum CustomEndpoint {
    public static let providerName = "Custom"
    public static let vendor = "openai-compatible"
    public static let keyAccount = "OPENAI_COMPATIBLE_API_KEY"
    public static let baseURLEnv = "FREEFALL_OPENAI_COMPATIBLE_BASE_URL"
    /// The brain's switch for cleartext http:// (src/freefall/config.py
    /// check_base_url). The app sets it to the one server's origin the user
    /// allowed, never "1", so no other provider's http:// URL is let through.
    public static let cleartextEnv = "FREEFALL_ALLOW_CLEARTEXT_BASE_URL"
    public static let placeholder = "http://192.168.1.20:8000/v1"

    /// What the user typed, as the brain will read it: trimmed, no trailing
    /// slash, a pasted `/models` or `/chat/completions` taken off, and `/v1`
    /// added to a bare host (`http://box:8000`), where these servers listen.
    public static func normalize(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while s.hasSuffix("/") { s.removeLast() }
        for suffix in ["/chat/completions", "/models"] where s.lowercased().hasSuffix(suffix) {
            s.removeLast(suffix.count)
        }
        while s.hasSuffix("/") { s.removeLast() }
        guard !s.isEmpty, var c = URLComponents(string: s), c.host != nil else { return s }
        if c.path.isEmpty {
            c.path = "/v1"
            return c.string ?? s
        }
        return s
    }

    /// `scheme://host:port` (lowercased, default port filled in): the server a
    /// saved key or the http:// opt-in belongs to. nil without a host.
    public static func origin(_ baseURL: String) -> String? {
        guard let c = URLComponents(string: normalize(baseURL)), let scheme = c.scheme?.lowercased(),
              ["http", "https"].contains(scheme), let host = c.host?.lowercased(), !host.isEmpty else { return nil }
        let port = c.port ?? (scheme == "https" ? 443 : 80)
        let h = host.contains(":") ? "[\(host)]" : host
        return "\(scheme)://\(h):\(port)"
    }

    /// The address as it may be kept in the app's settings: a user name,
    /// password, query or fragment (which can hold a credential) is never
    /// stored. Unparsable text with an `@` in it is not stored either.
    public static func storable(_ raw: String) -> String {
        guard var c = URLComponents(string: raw.trimmingCharacters(in: .whitespacesAndNewlines)), c.host != nil else {
            return raw.contains("@") ? "" : raw
        }
        if c.user == nil && c.password == nil && c.query == nil && c.fragment == nil { return raw }
        c.user = nil
        c.password = nil
        c.query = nil
        c.fragment = nil
        return c.string ?? ""
    }

    /// http:// to a host that is not this Mac: the key and the screenshots
    /// would cross the network unencrypted, so the brain refuses it unless
    /// the user allows it.
    public static func isCleartextRemote(_ baseURL: String) -> Bool {
        guard let c = URLComponents(string: normalize(baseURL)), c.scheme?.lowercased() == "http",
              let host = c.host, !host.isEmpty else { return false }
        return !Disclosure.isLoopback(host: host.hasSuffix(".") ? String(host.dropLast()) : host)
    }

    /// Why the brain would refuse this URL, in plain words; nil when it is fine.
    public static func problem(baseURL: String, allowCleartext: Bool) -> String? {
        let url = normalize(baseURL)
        if url.isEmpty { return "Enter the server's address, for example \(placeholder)" }
        guard let c = URLComponents(string: url), let scheme = c.scheme?.lowercased(),
              ["http", "https"].contains(scheme), let host = c.host, !host.isEmpty
        else { return "Enter a full address that starts with http:// or https://" }
        if c.user != nil || c.password != nil { return "Leave the user name and password out of the address; put a key in API key." }
        if c.query != nil || c.fragment != nil { return "Leave ? and # parts out of the address; put a key in API key." }
        if isCleartextRemote(url) && !allowCleartext {
            return "This address uses http:// to another computer. Turn on Allow http:// to send to it unencrypted, or use https://."
        }
        return nil
    }

    /// The URL is set and the brain would use it.
    public static func ready(baseURL: String, allowCleartext: Bool) -> Bool {
        problem(baseURL: baseURL, allowCleartext: allowCleartext) == nil
    }

    /// Environment for the brain the app starts while Custom is selected.
    /// `effort`: sent as `reasoning_effort` with every planner request; ""
    /// sends none and overrides an effort set anywhere else.
    public static func environment(baseURL: String, allowCleartext: Bool, effort: String? = nil) -> [String: String] {
        let url = normalize(baseURL)
        guard !url.isEmpty else { return [:] }
        var env = [baseURLEnv: url]
        if allowCleartext && isCleartextRemote(url), let o = origin(url) { env[cleartextEnv] = o }
        if let effort { env[effortEnv] = effort }
        return env
    }

    // MARK: Thinking

    /// The brain's `reasoning_effort` setting (src/freefall/config.py).
    public static let effortEnv = "FREEFALL_REASONING_EFFORT"

    /// How much the model thinks before each step. Every step waits for it,
    /// so Off is the default: a thinking model can take many seconds a step.
    public enum Thinking: String, CaseIterable, Sendable {
        case off, low, server

        public var title: String {
            switch self {
            case .off: return "Off"
            case .low: return "Low"
            case .server: return "Server default"
            }
        }

        public var line: String {
            switch self {
            case .off: return "Fastest: the model answers without thinking first."
            case .low: return "Thinks a little before each step: slower, sometimes better on busy screens."
            case .server: return "Whatever the server does. A thinking model can take many seconds per step."
            }
        }
    }

    /// The `reasoning_effort` setting for the brain. Off is "none", and the
    /// brain adds the chat-template switches (`thinking`, `enable_thinking`)
    /// that many servers honor instead. Server default is "": nothing is
    /// sent, whatever a config file says. The levels a server's model list
    /// claims are not used: in testing they did not match what the models
    /// did. A server that refuses these fields is retried without them.
    public static func effort(_ thinking: Thinking) -> String {
        switch thinking {
        case .server: return ""
        case .off: return "none"
        case .low: return "low"
        }
    }

    /// GET <base>/models, with the key as a Bearer token when there is one.
    /// nil when the brain would refuse the URL: the key never goes there.
    public static func modelsRequest(baseURL: String, key: String?, allowCleartext: Bool) -> URLRequest? {
        guard problem(baseURL: baseURL, allowCleartext: allowCleartext) == nil,
              let url = URL(string: normalize(baseURL) + "/models") else { return nil }
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 8)
        req.httpMethod = "GET"
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if let k = key?.trimmingCharacters(in: .whitespacesAndNewlines), !k.isEmpty {
            req.setValue("Bearer \(k)", forHTTPHeaderField: "Authorization")
        }
        return req
    }

    /// The most models a list may hold: a larger one is cut there.
    public static let maxModels = 2000

    /// A server's model list: the ids (sorted, no duplicates) and those the
    /// list says cannot read images.
    public struct Catalog: Equatable, Sendable {
        public var ids: [String]
        public var textOnly: Set<String>
    }

    /// Reads an OpenAI-style list (`{"data": [{"id": ...}]}`), Ollama's native
    /// shape (`{"models": [{"name": ...}]}`) or a bare array. A model whose
    /// `input_modalities` (or OpenRouter's `architecture.input_modalities`)
    /// lacks "image" is text only: Freefall plans from screenshots, so it
    /// cannot do the work. A list that does not say is taken as able.
    /// nil: not a model list.
    public static func parseCatalog(_ data: Data) -> Catalog? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) else { return nil }
        let items: [Any]
        if let dict = obj as? [String: Any] {
            guard let list = (dict["data"] as? [Any]) ?? (dict["models"] as? [Any]) else { return nil }
            items = list
        } else if let list = obj as? [Any] {
            items = list
        } else {
            return nil
        }
        var seen = Set<String>(), ids: [String] = [], textOnly = Set<String>()
        for item in items.prefix(maxModels) {
            let entry = item as? [String: Any]
            let raw = (item as? String) ?? entry.flatMap { ($0["id"] as? String) ?? ($0["name"] as? String) ?? ($0["model"] as? String) }
            guard let id = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !id.isEmpty, seen.insert(id).inserted else { continue }
            ids.append(id)
            let inputs = (entry?["input_modalities"] as? [String])
                ?? ((entry?["architecture"] as? [String: Any])?["input_modalities"] as? [String])
            if let inputs, !inputs.contains(where: { $0.lowercased() == "image" }) { textOnly.insert(id) }
        }
        return Catalog(ids: ids.sorted { $0.localizedStandardCompare($1) == .orderedAscending }, textOnly: textOnly)
    }

    /// The model to select when none is set: the first that can see the
    /// screen; nil when every model is text only (the user picks).
    public static func firstVisionModel(_ ids: [String], textOnly: Set<String>) -> String? {
        ids.first { !textOnly.contains($0) }
    }

    /// What the network gave back for one request.
    public enum Reply: Equatable, Sendable {
        case http(status: Int, body: Data)
        /// No HTTP answer; the reason in plain words when there is one.
        case failed(String?)
    }

    /// What asking the server for its models gave.
    public enum ListResult: Equatable, Sendable {
        /// The model ids, and those among them that cannot read images.
        case models([String], textOnly: Set<String> = [])
        /// The server answered but listed nothing: type the model id.
        case empty
        /// 401 or 403 with no key sent: the server wants one.
        case needsKey
        /// 401 or 403: the server refused the key.
        case refused
        /// The brain would refuse the URL; nothing was sent.
        case invalid(String)
        /// No answer, an error status or not a model list.
        case unavailable(String)

        /// The server accepted the key (or needs none).
        public var reached: Bool {
            switch self {
            case .models, .empty: return true
            default: return false
            }
        }

        public var message: String {
            switch self {
            case .models(let m, let textOnly):
                let found = m.count == 1 ? "Found 1 model." : "Found \(m.count) models."
                return textOnly.isEmpty ? found : found + " Models marked text only cannot see the screen."
            case .empty: return "The server listed no models. Enter the model ID by hand."
            case .needsKey: return "The server wants an API key. Paste it in API key."
            case .refused: return "The server refused the key. Check it and paste it again."
            case .invalid(let why): return why
            case .unavailable(let why): return why
            }
        }
    }

    /// `send` is the network (URLSession or curl in the app, a stub in tests).
    public static func listModels(baseURL: String, key: String?, allowCleartext: Bool,
                                  send: (URLRequest) async -> Reply) async -> ListResult {
        if let why = problem(baseURL: baseURL, allowCleartext: allowCleartext) { return .invalid(why) }
        guard let req = modelsRequest(baseURL: baseURL, key: key, allowCleartext: allowCleartext) else {
            return .invalid("Enter a full address that starts with http:// or https://")
        }
        let sentKey = req.value(forHTTPHeaderField: "Authorization") != nil
        let status: Int, body: Data
        switch await send(req) {
        case .http(let s, let b):
            status = s
            body = b
        case .failed(let why):
            return .unavailable((why ?? "No answer from the server.") + " Check the address, or enter the model ID by hand.")
        }
        switch status {
        case 200..<300:
            guard let catalog = parseCatalog(body) else {
                return .unavailable("The server did not return a model list. Enter the model ID by hand.")
            }
            return catalog.ids.isEmpty ? .empty : .models(catalog.ids, textOnly: catalog.textOnly)
        case 401, 403: return sentKey ? .refused : .needsKey
        case 404: return .unavailable("The server has no model list at this address (404). Check that it ends in /v1, or enter the model ID by hand.")
        default: return .unavailable("The server answered \(status). Enter the model ID by hand, or try again.")
        }
    }

    // MARK: curl, for http:// to another computer

    /// The app's URLSession follows App Transport Security, which refuses
    /// http:// to a named host (`box.tailnet.ts.net`) whatever the user
    /// allowed. Such a request, which the user opted into with Allow http://,
    /// goes through the system's /usr/bin/curl instead. The brain (Python)
    /// is not bound by ATS and reaches the server itself.
    public static func needsCurl(_ request: URLRequest) -> Bool {
        guard let url = request.url, url.scheme?.lowercased() == "http", let host = url.host else { return false }
        return !Disclosure.isLoopback(host: host)
    }

    public static let curlPath = "/usr/bin/curl"

    /// The largest model list read, on either path (curl or URLSession).
    public static let maxListBytes = 4_000_000

    /// -q first: never read ~/.curlrc. The URL and headers (the key) come
    /// on stdin as a config file (-K -), never in the arguments, where any
    /// process on this Mac could read them. The status follows the body on
    /// its own last line.
    public static let curlArguments = [
        "-q", "--silent", "--show-error", "--config", "-", "--max-time", "8", "--max-filesize", String(maxListBytes),
        "--proto", "=http,https", "--noproxy", "*", "--output", "-", "--write-out", "\n%{http_code}",
    ]

    /// curl's config text for this request; nil when a value would break out
    /// of its quoted line.
    public static func curlConfig(_ request: URLRequest) -> String? {
        guard let url = request.url?.absoluteString else { return nil }
        func quoted(_ v: String) -> String? {
            if v.contains("\n") || v.contains("\r") { return nil }
            return "\"" + v.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"") + "\""
        }
        guard let u = quoted(url) else { return nil }
        var lines = ["url = \(u)"]
        for (name, value) in (request.allHTTPHeaderFields ?? [:]).sorted(by: { $0.key < $1.key }) {
            guard let h = quoted("\(name): \(value)") else { return nil }
            lines.append("header = \(h)")
        }
        return lines.joined(separator: "\n") + "\n"
    }

    /// curl's stdout (body, then the status on the last line) and exit code -> a reply.
    public static func curlReply(stdout: Data, exitCode: Int32, host: String) -> Reply {
        guard exitCode == 0 else {
            switch exitCode {
            case 6: return .failed("Could not find \(host). Check the name, and that Tailscale or your network is connected.")
            case 7: return .failed("Could not connect to \(host). Check that the server is running and listening on that port.")
            case 28: return .failed("\(host) did not answer in time.")
            case 63: return .failed("The model list from \(host) is too large.")
            default: return .failed("Could not reach \(host) (curl error \(exitCode)).")
            }
        }
        let newline = UInt8(ascii: "\n")
        guard let cut = stdout.lastIndex(of: newline),
              let status = Int(String(decoding: stdout[stdout.index(after: cut)...], as: UTF8.self)
                .trimmingCharacters(in: .whitespacesAndNewlines)), status > 0
        else { return .failed(nil) }
        return .http(status: status, body: Data(stdout[..<cut]))
    }
}
