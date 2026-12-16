import AppKit
import ApplicationServices
import FreefallCore

/// A write-only handle to the field the user chose. Never read its value,
/// fall back to a previous focus, replace a whole value or post keystrokes.
struct DictationField {
    let isCurrent: () -> Bool
    let insert: (String) -> Bool

    static func eligible(role: String, subrole: String?) -> Bool {
        guard let subrole, AXNode.textRoles.contains(role) else { return false }
        let kind = subrole.lowercased()
        return !kind.contains("secure") && !kind.contains("password")
    }

    // An ordinary field can have no subrole. A failed AX read must not hide
    // a secure subrole (AXNode.subrole normally treats all errors as "").
    private static func subrole(_ node: AXNode) -> String? {
        var value: CFTypeRef?
        switch AXUIElementCopyAttributeValue(node.element, kAXSubroleAttribute as CFString, &value) {
        case .success: return value as? String
        case .noValue, .attributeUnsupported: return ""
        default: return nil
        }
    }

    static func focused(config: SessionConfig, bound: ProcessIdentity?) -> DictationField? {
        guard AXPermission.trusted,
              config.captureMode != .app || (config.isPrivate && bound != nil),
              let app = AXSearch.app(target: config.targetApp, bound: bound),
              app.processIdentifier == Apps.frontmost?.processIdentifier,
              let owner = ProcessIdentity.of(app.processIdentifier) else { return nil }
        let root = AXNode.application(pid: owner.pid)
        AXUIElementSetMessagingTimeout(root.element, 0.25)
        guard let field = root.focused, field.pid == owner.pid else { return nil }
        AXUIElementSetMessagingTimeout(field.element, 0.25)
        return DictationField(isCurrent: {
            guard ProcessIdentity.stillBound(owner, current: ProcessIdentity.of(owner.pid)),
                  Apps.frontmost?.processIdentifier == owner.pid,
                  let current = root.focused, CFEqual(current.element, field.element),
                  field.enabled, field.isSettable(kAXSelectedTextAttribute) else { return false }
            return eligible(role: field.role, subrole: subrole(field))
        }, insert: { text in
            field.set(kAXSelectedTextAttribute, text as CFString)
        })
    }
}

extension Executor {
    /// Stop may arrive while Accessibility is checking the field. Recheck
    /// the execution ticket immediately before the single targeted write.
    func dictate(_ text: String, into field: DictationField, current: () -> Bool) -> ExecOutcome {
        let refused = ExecOutcome(ok: false, error: "off_target_element", via: "none")
        guard mode != .guide, held.isEmpty, current(), field.isCurrent(), current() else { return refused }
        if mode == .dryRun { return ExecOutcome(ok: true, via: "dry-run") }
        guard field.insert(text) else { return refused }
        return ExecOutcome(ok: true, via: "ax-insert", postedAt: clock.now())
    }
}

protocol DictationMic: AnyObject {
    var onChunk: ((Data) -> Void)? { get set }
    func start() throws
    func stop()
}

extension MicStreamer: DictationMic {}

/// One hold owns its microphone and buffer. Even a late audio callback
/// cannot put samples in a later hold or in the push-to-talk stream.
final class Dictation {
    let id = UUID().uuidString
    let field: DictationField
    private(set) var mic: DictationMic?
    private let lock = NSLock()
    private var samples: Data? = Data()
    static let seconds = 60
    static let limit = seconds * 24_000 * 2

    init(field: DictationField, mic: DictationMic) {
        self.field = field
        self.mic = mic
        mic.onChunk = { [weak self] data in self?.append(data) }
    }

    private func append(_ data: Data) {
        lock.withLock {
            guard let count = samples?.count, count + data.count <= Self.limit else {
                samples = nil  // reject the whole recording, never type a prefix
                return
            }
            samples?.append(data)
        }
    }

    @discardableResult
    func stop() -> Data? {
        mic?.stop()  // delivers any last partial chunk
        mic = nil
        return lock.withLock {
            defer { samples = nil }
            return samples
        }
    }
}

extension ClientSession {
    public var hasDictation: Bool { dictation != nil }

    public func startDictation(deviceID: UInt32?) {
        guard !hasDictation, !busy, !insertPending, live?.on != true else { return }
        guard supportsDictation else { overlay?.model.showError("Update the brain to use dictation"); return }
        guard config.mode != .guide else { overlay?.model.showError("Guide never types"); return }
        guard tap?.tap != nil else { overlay?.model.showError("Allow Input Monitoring to dictate"); return }
        guard let field = DictationField.focused(config: config, bound: capturer?.bound) else {
            overlay?.model.showError("Focus an editable, non-password field")
            return
        }
        let mic = MicStreamer()
        mic.deviceID = deviceID
        beginDictation(field: field, mic: mic)
    }

    func beginDictation(field: DictationField, mic: DictationMic) {
        guard field.isCurrent() else {
            overlay?.model.showError("Focus an editable, non-password field")
            return
        }
        stopSpeaking()
        resumeInput()
        let hold = Dictation(field: field, mic: mic)
        dictation = hold
        do { try mic.start() } catch {
            cancelDictation()
            overlay?.model.showError("Microphone unavailable")
            return
        }
        events.dictationRecording(true)
        overlay?.model.set(state: .listening, text: "Dictating")
        DispatchQueue.main.asyncAfter(deadline: .now() + .seconds(Dictation.seconds)) { [weak self, weak hold] in
            guard let self, let hold, self.dictation === hold, hold.mic != nil else { return }
            self.cancelDictation()
            self.overlay?.model.showError("Dictate less than a minute at a time")
        }
    }

    public func endDictation() {
        guard let hold = dictation, hold.mic != nil else { return }
        let audio = hold.stop()
        events.dictationRecording(false)
        guard let audio, !audio.isEmpty, audio.count.isMultiple(of: 2), hold.field.isCurrent() else {
            cancelDictation()
            overlay?.model.showError("Check the focused field and try again")
            return
        }
        overlay?.model.set(state: .thinking, text: "Transcribing")
        if connection.isOpen { publishState() }
        send(EventType.inputDictation, InputDictation(id: hold.id, audio: audio))
    }

    func cancelDictation() {
        guard let hold = dictation else { return }
        dictation = nil
        if hold.mic != nil {
            hold.stop()
            events.dictationRecording(false)
        }
    }
}
