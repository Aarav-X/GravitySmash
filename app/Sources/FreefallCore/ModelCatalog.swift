import Foundation

/// The priced models setup and Settings offer for a provider, as a menu in
/// place of a typed model id. Only models that can see the screen are listed.
/// A provider with no entries keeps the typed field.
public enum ModelCatalog {
    /// One model in the menu.
    public struct Entry: Equatable, Sendable, Identifiable {
        /// The model id the brain gets (`deepseek/deepseek-v4.1-flash`).
        public let id: String
        /// What people read (`DeepSeek V4.1 Flash`).
        public let name: String
        /// US dollars per million input and output tokens.
        public let input: Decimal
        public let output: Decimal
        /// Accepts images, so it can see the screen.
        public let seesImages: Bool
        /// A short tag next to the name ("Best value"), or nil.
        public let tag: String?
        /// Replaces the price line, for a model that costs nothing ("Free · runs on this Mac").
        public let note: String?

        public init(id: String, name: String, input: Decimal, output: Decimal, seesImages: Bool = true,
                    tag: String? = nil, note: String? = nil) {
            self.id = id
            self.name = name
            self.input = input
            self.output = output
            self.seesImages = seesImages
            self.tag = tag
            self.note = note
        }

        /// A model Ollama runs on this Mac: its tag as the name, free.
        public static func local(_ tag: String, best: Bool = false) -> Entry {
            Entry(id: tag, name: tag, input: 0, output: 0, tag: best ? bestValue : nil, note: ModelCatalog.freeOnThisMac)
        }

        /// "$0.05 in · $0.48 out per million tokens", or the note.
        public var price: String { note ?? ModelCatalog.price(input: input, output: output) }
    }

    public static let bestValue = "Best value"
    /// The price line of a model that runs on this Mac.
    public static let freeOnThisMac = "Free · runs on this Mac"
    /// The provider whose models are discovered on this Mac rather than listed here.
    public static let localProvider = "Local"
    /// The line under the menu's items.
    public static let screenNote = "Only models that can see your screen"
    /// The item that reveals the typed field.
    public static let typeAnother = "Type another model id…"

    /// A price from its decimal text; the catalog's own literals always parse.
    static func usd(_ text: String) -> Decimal { Decimal(string: text, locale: Locale(identifier: "en_US_POSIX")) ?? 0 }

    // Prices: OpenRouter's public model list (openrouter.ai/models), read 2026-12-16.
    /// Per provider (`BrainLaunch.Provider.name`), best value first; the first
    /// entry is that provider's default model. Local's models are discovered
    /// (`OllamaModels`), not listed here.
    static let catalog: [String: [Entry]] = [
        "OpenRouter": [
            Entry(id: "deepseek/deepseek-v4.1-flash", name: "DeepSeek V4.1 Flash",
                  input: usd("0.05"), output: usd("0.48"), tag: bestValue),
            Entry(id: "anthropic/claude-haiku-5.5", name: "Claude Haiku 5.5",
                  input: usd("0.10"), output: usd("0.50")),
            Entry(id: "google/gemini-3.1-flash-lite", name: "Gemini 3.1 Flash Lite",
                  input: usd("0.25"), output: usd("1.50")),
        ],
        "OpenAI": [
            Entry(id: "gpt-6-luna", name: "GPT-6 Luna", input: usd("0.10"), output: usd("0.50"), tag: bestValue),
            Entry(id: "gpt-6.1-terra", name: "GPT-6.1 Terra", input: usd("1"), output: usd("5")),
            Entry(id: "gpt-6.2-sol", name: "GPT-6.2 Sol", input: usd("2"), output: usd("10")),
        ],
        "Anthropic": [
            Entry(id: "claude-haiku-5-5", name: "Claude Haiku 5.5", input: usd("0.10"), output: usd("0.50"), tag: bestValue),
            Entry(id: "claude-sonnet-5-5", name: "Claude Sonnet 5.5", input: usd("2"), output: usd("10")),
            Entry(id: "claude-opus-5-5", name: "Claude Opus 5.5", input: usd("4"), output: usd("20")),
        ],
        "Gemini": [
            Entry(id: "gemini-3.1-flash-lite", name: "Gemini 3.1 Flash Lite",
                  input: usd("0.25"), output: usd("1.50"), tag: bestValue),
            Entry(id: "gemini-3.5-flash-lite", name: "Gemini 3.5 Flash Lite", input: usd("0.30"), output: usd("2.50")),
            Entry(id: "gemini-3.8-flash", name: "Gemini 3.8 Flash", input: usd("0.825"), output: usd("4.125")),
        ],
        // `deepseek-flash` names the newest Flash, which reads images; V4 Pro is text only.
        "DeepSeek": [
            Entry(id: "deepseek-flash", name: "DeepSeek V4.1 Flash", input: usd("0.05"), output: usd("0.48"), tag: bestValue),
        ],
    ]

    /// The menu's models for a provider; empty means the typed field stays.
    /// For Local, `local` is what Ollama on this Mac reported
    /// (`OllamaModels.entries`); before it answers, or when it never does,
    /// the provider's default alone.
    public static func entries(for provider: String, local: [Entry]? = nil) -> [Entry] {
        if provider == localProvider { return local ?? OllamaModels.fallback }
        return catalog[provider] ?? []
    }

    /// What the menu shows as picked. A saved id that is not listed is shown
    /// by its id with no price, and is never changed.
    public struct Current: Equatable, Sendable {
        public let id: String
        public let title: String
        public let price: String?
        public let entry: Entry?
        public var listed: Bool { entry != nil }
    }

    public static func current(provider: String, model: String, local: [Entry]? = nil) -> Current {
        current(in: entries(for: provider, local: local), model: model)
    }

    public static func current(in entries: [Entry], model: String) -> Current {
        if let e = entries.first(where: { $0.id == model }) {
            return Current(id: model, title: e.name, price: e.price, entry: e)
        }
        return Current(id: model, title: model, price: nil, entry: nil)
    }

    /// "$0.05 in · $0.48 out per million tokens".
    public static func price(input: Decimal, output: Decimal) -> String {
        "\(dollars(input)) in · \(dollars(output)) out per million tokens"
    }

    /// Whole dollars bare ($1, $5), otherwise cents and only the digits
    /// needed past them ($0.10, $1.50, $0.825, $4.125).
    public static func dollars(_ amount: Decimal) -> String {
        var text = NSDecimalNumber(decimal: amount).description(withLocale: Locale(identifier: "en_US_POSIX"))
        if let dot = text.firstIndex(of: "."), text.distance(from: dot, to: text.endIndex) == 2 { text += "0" }
        return "$" + text
    }
}
