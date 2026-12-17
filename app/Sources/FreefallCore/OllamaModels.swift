import Foundation

/// The Local provider's menu: the models Ollama has installed on this Mac
/// (`/api/tags`) that can see the screen (`/api/show` lists "vision" among
/// their capabilities). Asked only of the Ollama server the brain uses.
public enum OllamaModels {
    /// Ollama's own address, when no base URL is set for the brain.
    public static let defaultServer = "http://127.0.0.1:11434"
    /// How long the whole listing may take before the menu keeps the fallback.
    public static let timeout: Duration = .seconds(2)

    static var defaultModel: String { BrainLaunch.provider(named: ModelCatalog.localProvider).defaultModel }

    /// No answer in time, or no vision model installed: the provider's
    /// default alone. Setup already says to pull it once.
    public static var fallback: [ModelCatalog.Entry] { [.local(defaultModel, best: true)] }

    /// The server's root from the brain's base URL (`http://localhost:11434/v1`):
    /// a trailing `/v1` is the brain's OpenAI-style path, not Ollama's own API.
    /// nil or blank is Ollama's default; nil back for anything that is not http(s).
    public static func server(baseURL: String?) -> URL? {
        let raw = baseURL?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard var c = URLComponents(string: raw.isEmpty ? defaultServer : raw),
              let scheme = c.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = c.host, !host.isEmpty else { return nil }
        var path = c.path
        while path.hasSuffix("/") { path.removeLast() }
        if path.lowercased().hasSuffix("/v1") { path.removeLast(3) }
        c.path = path
        c.query = nil
        c.fragment = nil
        return c.url
    }

    /// `GET /api/tags`: what is installed.
    public static func tagsRequest(server: URL) -> URLRequest {
        var r = URLRequest(url: server.appendingPathComponent("api/tags"))
        r.httpMethod = "GET"
        return r
    }

    /// `POST /api/show {"model": …}`: one model's details. It reads, it changes nothing.
    public static func showRequest(server: URL, model: String) -> URLRequest {
        var r = URLRequest(url: server.appendingPathComponent("api/show"))
        r.httpMethod = "POST"
        r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        r.httpBody = try? JSONSerialization.data(withJSONObject: ["model": model])
        return r
    }

    /// The installed models' tags from `/api/tags`, each once, in the
    /// server's order; empty for anything else.
    public static func installed(tags data: Data) -> [String] {
        guard let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let models = root["models"] as? [[String: Any]] else { return [] }
        var seen = Set<String>()
        return models.compactMap { m in
            let name = ((m["name"] as? String) ?? (m["model"] as? String))?.trimmingCharacters(in: .whitespaces) ?? ""
            return !name.isEmpty && seen.insert(name).inserted ? name : nil
        }
    }

    /// True when `/api/show`'s `capabilities` include "vision".
    public static func seesImages(show data: Data) -> Bool {
        guard let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let caps = root["capabilities"] as? [String] else { return false }
        return caps.contains { $0.lowercased() == "vision" }
    }

    /// The menu from the installed models that can see images: the
    /// provider default first and alone "Best value" when it is installed,
    /// the others by name; none at all is the fallback.
    public static func entries(vision: [String]) -> [ModelCatalog.Entry] {
        let names = Array(Set(vision.filter { !$0.isEmpty }))
        guard !names.isEmpty else { return fallback }
        let others = names.filter { $0 != defaultModel }
            .sorted { $0.compare($1, options: [.caseInsensitive, .numeric]) == .orderedAscending }
        let head: [ModelCatalog.Entry] = names.contains(defaultModel) ? [.local(defaultModel, best: true)] : []
        return head + others.map { .local($0) }
    }

    /// Asks the server for its vision models. `send` is the network
    /// (URLSession in the app, a stub in tests): the body of a 2xx answer,
    /// else nil. No answer within `timeout`, or a base URL that is not
    /// http(s), gives the fallback.
    public static func discover(baseURL: String?, timeout: Duration = timeout,
                                send: @escaping @Sendable (URLRequest) async -> Data?) async -> [ModelCatalog.Entry] {
        guard let server = server(baseURL: baseURL) else { return fallback }
        let found = await withTaskGroup(of: [ModelCatalog.Entry]?.self) { group in
            group.addTask { await list(server: server, send: send) }
            group.addTask {
                try? await Task.sleep(for: timeout)
                return nil
            }
            let first = await group.next() ?? nil
            group.cancelAll()
            return first
        }
        return found ?? fallback
    }

    /// The listing itself, with no deadline: nil when `/api/tags` does not answer.
    static func list(server: URL, send: @escaping @Sendable (URLRequest) async -> Data?) async -> [ModelCatalog.Entry]? {
        guard let tags = await send(tagsRequest(server: server)) else { return nil }
        let names = installed(tags: tags)
        let vision = await withTaskGroup(of: String?.self) { group in
            for name in names {
                group.addTask {
                    guard let show = await send(showRequest(server: server, model: name)) else { return nil }
                    return seesImages(show: show) ? name : nil
                }
            }
            var out: [String] = []
            for await name in group { if let name { out.append(name) } }
            return out
        }
        return entries(vision: vision)
    }
}
