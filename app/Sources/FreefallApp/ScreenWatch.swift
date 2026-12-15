import Foundation
import FreefallCore

/// Exists only for this connection. The question and task never enter defaults or History here.
struct ScreenWatch {
    struct Offer {
        let checker: String
        let scope: String
        let rate: Int
        let hourlyUSD: Double

        var cost: String {
            let price = String(format: "US$%.3f", hourlyUSD)
            return "\(checker) · about \(price)/hour at \(rate) checks per minute"
        }
    }

    private(set) var offer: Offer?
    private(set) var request: WatchControl?
    private(set) var cancelling = false
    private(set) var result: String?
    private(set) var matched = false

    init() {}

    init(_ created: SessionCreated, consent: Disclosure.Consent, target: String?) {
        guard let rate = created.watch_checks_per_minute, rate > 0,
              let price = created.watch_usd_per_hour, price.isFinite, price >= 0,
              let backend = created.decider?.split(separator: ":").first?.lowercased() else { return }
        let checker: String
        switch backend {
        case "openai", "openai-decisions", "decisions":
            guard consent.covers(["OpenAI"]) else { return }
            checker = "OpenAI"
        case "fake":
            guard consent.covers([]) else { return }
            checker = "Demo checker"
        default:
            return  // do not guess the recipient or its pricing
        }
        offer = Offer(checker: checker, scope: target ?? "Screen", rate: rate, hourlyUSD: price)
    }

    var title: String? {
        guard let offer, request != nil else { return nil }
        return "Watching \(offer.scope) → \(offer.checker)"
    }

    var indicator: String? {
        guard let offer, request != nil else { return nil }
        return "\(offer.scope) · Changed frames and your question go to \(offer.checker)"
    }

    func cancellationHint(shortcut: String) -> String? {
        guard request != nil else { return nil }
        return "Hold \(shortcut) and say “stop” to cancel the watch."
    }

    static func valid(_ text: String, limit: Int) -> Bool {
        !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && text.unicodeScalars.count <= limit
    }

    mutating func start(question: String, followUp: String?, minutes: Int) -> WatchControl? {
        guard offer != nil, request == nil, (1...60).contains(minutes), Self.valid(question, limit: 512),
              followUp.map({ Self.valid($0, limit: 1024) }) ?? true else { return nil }
        dismissResult()
        request = WatchControl(id: UUID().uuidString, action: "start", question: question,
                               followUp: followUp, ttl: minutes * 60)
        return request
    }

    mutating func cancel() -> WatchControl? {
        guard let request, !cancelling else { return nil }
        cancelling = true  // maintain the capture disclosure until the brain acknowledges
        return WatchControl(id: request.id, action: "cancel")
    }

    /// Only the first match of the current watch may show a notification.
    mutating func receive(_ update: WatchState) -> Bool {
        guard let request, request.id == update.id else { return false }
        switch update.state {
        case "matched":
            result = "Watch matched. " + (request.question ?? "")
            matched = true
        case "expired": result = "Watch expired."
        case "cancelled": result = "Watch cancelled."
        case "error": result = update.message
        default: return false
        }
        self.request = nil
        cancelling = false
        return matched
    }

    mutating func dismissResult() {
        result = nil
        matched = false
    }
}
