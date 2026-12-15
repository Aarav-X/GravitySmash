import AppKit
import CryptoKit
import Foundation
import FreefallCore
import Security

public struct SessionConfig {
    public var brainURL = URL(string: Freefall.defaultBrainURL)!
    public var mode: InputMode = .dryRun
    public var driveConsent = false
    public var targetApp: String?
    public var capture = CaptureOptions()
    public var captureEnabled = true
    /// Without an overlay (freefall-client), confirmations are answered by this policy.
    public var autoConfirm: Bool? = nil
    public var staleMs: Double = 1500
    /// Shared secret with the brain (Authorization Bearer + HMAC proof).
    /// Empty = legacy unauthenticated mode: frames/commands proceed (with a
    /// warning logged) exactly as before mutual auth existed.
    public var brainToken = ""
    /// Settings > Safety: when false, brain confirmation requests are
    /// auto-approved without asking (the user opted out of the friction).
    /// When true (default), the overlay pill decides; timeout denies.
    public var confirmRisky = true
    /// Settings countdown cap in seconds; 0 = use the brain's, capped at 10.
    public var confirmCountdownS: Double = 0
    /// Stop screen capture after this many idle seconds (no task, not live,
    /// nothing queued); 0 = capture for the whole session (legacy).
    public var idleCaptureStopS: Double = 30
    /// False (default): commands execute on takeoff and the overlay flight is
    /// cosmetic only. True: the action waits for the Drop to land.
    public var flyBeforeActing = false
    /// Stop a running command when the user touches the mouse or keyboard.
    /// nil = by mode: on for drive and dry-run, off for background (the user
    /// keeps working while Freefall acts inside another app; Esc twice still
    /// stops everything).
    public var interruptOnUserInput: Bool? = nil
    public var interruptsOnInput: Bool { interruptOnUserInput ?? (mode != .background) }
    /// Live mode: play the agent's voice (brain -> client PCM). Off for freefall-client.
    public var speakLive = false
    public init() {}
}

/// What the UI (or freefall-client) hears about. All callbacks run on the main queue.
public struct SessionEvents {
    public var log: (String) -> Void = { _ in }
    public var connected: (SessionCreated) -> Void = { _ in }
    public var disconnected: (String) -> Void = { _ in }
    public var label: (LabelUpdated) -> Void = { _ in }
    public var task: (TaskUpdated) -> Void = { _ in }
    public var clock: (ClockReport) -> Void = { _ in }
    public var say: (String) -> Void = { _ in }
    public var error: (ErrorEvent) -> Void = { _ in }
    public var commandDone: (WireCommand, ExecOutcome) -> Void = { _, _ in }
    public var safety: (SafetyEvent, Bool) -> Void = { _, _ in }  // (event, finished)
    public var frame: (CapturedFrame) -> Void = { _ in }
    public var liveState: (LiveState) -> Void = { _ in }
    public var liveTranscript: (LiveTranscript) -> Void = { _ in }
    public var liveActivity: (LiveActivity) -> Void = { _ in }
    public var axQuery: (AXQuery, Int, Double) -> Void = { _, _, _ in }  // (query, elements, ms)
    public init() {}
}

/// The client half of PROTOCOL.md: streams frames up, runs commands down,
/// acknowledges every line, NACKs on user input, releases held input on stop.
public final class ClientSession {
    public let config: SessionConfig
    public var events = SessionEvents()
    public let clock = SessionClock()
    public let executor: Executor
    public let connection: BrainConnection
    public let overlay: OverlayController?
    public private(set) var sessionID: String?
    public private(set) var busy = false
    public private(set) var stopped = false
    // Mutual auth state: nonce sent in session.create and the proof we expect
    // back, until session.created verifies it. Tokenless = always ready.
    var expectedAuthProof: String?
    var brainAuthenticated = false
    var warnedLegacyAuth = false
    var loggedAuthDrop = false
    var authReady: Bool { config.brainToken.isEmpty || brainAuthenticated }
    var capturer: ScreenCapturer?
    var tap: UserInputTap?
    var history: FrameHistory
    var frames: [UInt32: Mapping] = [:]
    var latest: Mapping?
    private let simulation = Executor(mode: .dryRun)
    private var generation = UUID()
    var lastWorkT: Double = 0
    var voiceStarted = false
    var displayObserver: NSObjectProtocol?

    func backend(for command: WireCommand) -> Executor? {
        guard !stopped else { return nil }
        if command.mode == InputMode.dryRun.rawValue { return simulation }
        guard command.mode == config.mode.rawValue,
              config.mode != .drive || config.driveConsent else { return nil }
        return executor
    }

    var queue: [WireCommand] = []
    var inFlight: WireCommand?
    let work = DispatchQueue(label: "freefall.exec")
    let axWork = DispatchQueue(label: "freefall.ax")
    public private(set) var live: LiveState?
    lazy var voice = VoicePlayer()
    var lastState: ClientState?
    var stateTimer: Timer?

    public init(config: SessionConfig, overlay: OverlayController? = nil) {
        self.config = config
        self.overlay = overlay
        executor = Executor(mode: config.mode, targetApp: config.targetApp, clock: clock)
        connection = BrainConnection(url: config.brainURL, token: config.brainToken)
        history = FrameHistory(staleMs: config.staleMs)
    }

    // MARK: - Lifecycle

    public func start() {
        connection.onOpen = { [weak self] in self?.opened() }
        connection.onEvent = { [weak self] in self?.handle($0) }
        connection.onMedia = { [weak self] m in
            guard let self, m.kind == .voice, self.config.speakLive, !self.stopped else { return }
            self.voiceStarted = true
            self.voice.play(m.payload)
        }
        connection.onClose = { [weak self] why in
            self?.events.disconnected(why)
            self?.close()
        }
        // Connect only after the takeover tap is installed in drive mode.
        let t = UserInputTap(clock: clock)
        let interrupts = config.interruptsOnInput
        t.agentBusy = { [weak self] in
            guard let self, interrupts else { return false }
            return self.busy || !self.executor.heldSnapshot.isEmpty
        }
        t.onDecision = { [weak self] d, _ in
            DispatchQueue.main.async { self?.userInput(d) }
        }
        if !t.start() {
            if config.mode == .drive {
                events.disconnected("Drive requires Input Monitoring")
                return
            }
            events.log("input tap unavailable; user takeover detection is off")
        }
        tap = t
        connection.connect()
        overlay?.model.onStop = { [weak self] in self?.userStop() }
        overlay?.model.onConfirm = { [weak self] id, ok in
            self?.send(EventType.confirmReply, ConfirmReply(confirmID: id, approved: ok))
        }
        installCrashRelease()
    }

    public func close() {
        stopped = true
        connection.onEvent = nil
        connection.onOpen = nil
        connection.onClose = nil
        halt(nack: nil)
        // halt's release now runs async on the serial `work` queue. close() is
        // the dying/session-replacing path (app quit, reconnect), where nothing
        // would retain the session long enough for a fire-and-forget block, so
        // wait -- bounded -- for that queue to drain behind the release. The
        // sentinel is queued after halt's release; on this dedicated serial
        // queue (never the caller's) the wait cannot deadlock, and the timeout
        // bounds even a hung in-flight AX/CGEvent call.
        let drained = DispatchSemaphore(value: 0)
        work.async { drained.signal() }
        _ = drained.wait(timeout: .now() + 2)
        appObservers.forEach { NSWorkspace.shared.notificationCenter.removeObserver($0) }
        appObservers.removeAll()
        capturing = true  // no more retries
        capturer?.stop()
        tap?.stop()
        if voiceStarted { voice.stop() }
        if let displayObserver {
            NotificationCenter.default.removeObserver(displayObserver)
            self.displayObserver = nil
        }
        stateTimer?.invalidate()
        connection.close()
    }

    func opened() {
        // Advertise only the display capture actually grabs (main display by
        // default): out-of-frame points for other displays would be rejected
        // or clamped inconsistently downstream.
        let captured = capturer?.capturedGeometry ?? Displays.geometry(for: config.capture.displayID)
        let displays = Displays.all().filter { $0.id == captured.id }.map(Displays.info)
        // Mutual auth: fresh nonce per session.create; the brain must prove
        // it holds the same token (auth_proof in session.created) before we
        // send frames or run commands. No token = legacy, warned once.
        var authNonce: String?
        if config.brainToken.isEmpty {
            expectedAuthProof = nil
            brainAuthenticated = false
            if !warnedLegacyAuth {
                warnedLegacyAuth = true
                events.log("warning: no brain token configured; legacy unauthenticated mode (loopback only)")
            }
        } else {
            authNonce = Self.randomHex(byteCount: 16)
            expectedAuthProof = authNonce.flatMap { Self.authProof(token: config.brainToken, nonceHex: $0) }
            brainAuthenticated = false
            loggedAuthDrop = false
        }
        let create = SessionCreate(displays: displays, mode: config.mode, inputBackend: executor.inputBackend, targetApp: config.targetApp, authNonce: authNonce)
        var data = (try? JSONValue.from(create)) ?? [:]
        if case .object(var o) = data {
            o["drive_consent"] = .bool(config.driveConsent)
            data = .object(o)
        }
        connection.send(Envelope(type: EventType.sessionCreate, ts: clock.now(), data: data))
        events.log("connected to brain, mode \(config.mode.rawValue)")
        // Capture is lazy (privacy): it starts on first task/live/audio work
        // via ensureCapture(), not merely because a session opened.
        lastWorkT = clock.now()
        watchDisplayChanges()
        stateTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in self?.publishState() }
    }

    func startCapture() {
        let c = ScreenCapturer(options: configCapture(), clock: clock) { [weak self] f in
            DispatchQueue.main.async { self?.sendFrame(f) }
        }
        c.onLog = { [weak self] m in DispatchQueue.main.async { self?.events.log(m) } }
        c.onError = { [weak self] e in
            DispatchQueue.main.async {
                self?.events.log(e)
                if e.contains("target app exited") { self?.capturing = false }
            }
        }
        capturer = c
        capturing = true
        Task {
            do { try await c.start() } catch {
                await MainActor.run {
                    self.capturing = false
                    self.events.log("capture failed: \(error.localizedDescription)")
                }
            }
        }
        watchTargetApp()
    }

    /// Start capture on demand (first task/live/audio work), and restart it
    /// after an idle stop. No-op when capture is disabled or already running.
    func ensureCapture() {
        lastWorkT = clock.now()
        guard config.captureEnabled, !capturing else { return }
        if capturer != nil { capturer?.stop() }
        startCapture()
    }

    /// Display reconfiguration/resolution changes freeze capture geometry at
    /// start; restart capture so the mapping is rebuilt fresh.
    func watchDisplayChanges() {
        guard displayObserver == nil else { return }
        displayObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in
            guard let self, self.capturing else { return }
            self.capturer?.stop()
            self.capturing = false
            self.events.log("display changed; restarting capture")
            self.ensureCapture()
        }
    }

    /// Idle-capture stop, called from publishState (0.5 s timer): with no
    /// task running, not live, nothing queued and no recent work, stop the
    /// stream instead of capturing (and sending frames) forever.
    func stopCaptureIfIdle() {
        guard config.idleCaptureStopS > 0, capturing, !busy, queue.isEmpty, inFlight == nil, live == nil else { return }
        guard clock.now() - lastWorkT > config.idleCaptureStopS else { return }
        capturer?.stop()
        capturing = false
        events.log("capture idle-stopped (no task/live work)")
    }

    /// False when target-app capture refused (app not on screen yet) or the
    /// bound process exited.
    var capturing = false
    var appObservers: [NSObjectProtocol] = []

    /// With a target app: when it launches (or relaunches) after the session
    /// started, or the user switches Space, try capture again. Each start()
    /// binds to the new process instance (pid + start time) from scratch.
    func watchTargetApp() {
        guard config.targetApp != nil, appObservers.isEmpty else { return }
        let ws = NSWorkspace.shared.notificationCenter
        let retry: (Notification) -> Void = { [weak self] _ in
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                guard let self, self.connection.isOpen, !self.capturing else { return }
                self.events.log("capture: retrying target app")
                self.ensureCapture()
            }
        }
        appObservers = [
            ws.addObserver(forName: NSWorkspace.didLaunchApplicationNotification, object: nil, queue: .main, using: retry),
            ws.addObserver(forName: NSWorkspace.activeSpaceDidChangeNotification, object: nil, queue: .main, using: retry),
        ]
    }

    func configCapture() -> CaptureOptions {
        var o = config.capture
        if o.targetApp == nil { o.targetApp = config.targetApp }
        return o
    }

    // MARK: - Outgoing

    func send<T: Encodable>(_ type: String, _ payload: T) {
        guard let data = try? JSONValue.from(payload) else { return }
        connection.send(Envelope(type: type, session: sessionID, ts: clock.now(), data: data))
    }

    public func resumeInput() {
        stopped = false
        executor.stopRequested = false
        simulation.stopRequested = false
        tap?.resetKillSwitch()
    }

    public func sendText(_ text: String) {
        resumeInput()
        ensureCapture()
        send(EventType.inputTextAppend, ["text": text])
    }

    public func sendAudio(_ chunk: Data, seq: UInt32) {
        ensureCapture()
        connection.send(media: MediaFrame(kind: .pcm16, ts: clock.now(), seq: seq, payload: chunk))
    }

    public func endAudio() { connection.send(Envelope(type: EventType.inputAudioEnd, session: sessionID, ts: clock.now(), data: [:])) }

    public func taskAction(_ type: String, id: String) {
        ensureCapture()
        send(type, ["task_id": id])
    }

    /// Start the always-on live session (voice + screen). Audio then goes to
    /// the live model continuously via `sendAudio`; no `endAudio` needed.
    public func startLive(provider: String? = nil) {
        stopped = false
        executor.stopRequested = false
        simulation.stopRequested = false
        tap?.resetKillSwitch()
        ensureCapture()
        send(EventType.liveStart, LiveStart(provider: provider))
    }

    public func stopLive() {
        send(EventType.liveStop, [String: String]())
        voice.flush()
    }

    func answerAX(_ q: AXQuery) {
        // A session with a target app answers about that target only (the
        // process the capture is bound to); the query's own `app` is ignored.
        let target = config.targetApp ?? q.app
        let bound = config.targetApp != nil ? capturer?.bound : nil
        let mapping = latest
        let t0 = Date()
        axWork.async { [weak self] in
            let app = AXSearch.app(target: target, bound: bound)
            let (name, els) = AXSearch.elements(of: app, mapping: mapping)
            let wins = AXSearch.windowRects(of: app, mapping: mapping)
            DispatchQueue.main.async {
                guard let self else { return }
                self.send(EventType.axResult, AXResult(queryID: q.query_id, app: name, elements: els, windows: wins,
                                                          frame: mapping.map { [$0.shotW, $0.shotH] }))
                self.events.axQuery(q, els.count, Date().timeIntervalSince(t0) * 1000)
            }
        }
    }

    func sendFrame(_ f: CapturedFrame) {
        guard connection.isOpen else { return }
        guard authReady else {
            if !loggedAuthDrop {
                loggedAuthDrop = true
                events.log("dropping frames until the brain proves its token (session.created auth_proof)")
            }
            return
        }
        connection.send(media: MediaFrame(kind: .jpeg, ts: f.ts, seq: f.seq, payload: f.jpeg))
        send(EventType.mediaFrameMeta, f.meta)
        history.record(seq: f.seq, ts: f.ts, changedRect: f.changedRect)
        frames[f.seq] = f.mapping
        if frames.count > 64, let oldest = frames.keys.min() { frames[oldest] = nil }
        latest = f.mapping
        events.frame(f)
    }

    /// The frontmost app name the brain may see (it goes into the planner's
    /// context): with a target app, only the target's own name, never
    /// another app's.
    static func reportedFrontmost(name: String?, pid: pid_t?, hasTarget: Bool, targetPID: pid_t?) -> String? {
        guard hasTarget else { return name }
        guard let pid, let targetPID, pid == targetPID else { return nil }
        return name
    }

    func publishState() {
        stopCaptureIfIdle()
        let front = Apps.frontmost
        let p = Displays.pointer
        guard !busy else { return }
        let targetPID = config.targetApp.flatMap { t in capturer?.bound?.pid ?? ScreenCapturer.targetProcess(t)?.processIdentifier }
        let frontName = Self.reportedFrontmost(name: front?.localizedName, pid: front?.processIdentifier,
                                               hasTarget: config.targetApp != nil, targetPID: targetPID)
        let s = ClientState(held: executor.heldSnapshot, frontmostApp: frontName, pointerX: p.x.rounded(), pointerY: p.y.rounded())
        // Only on change, and the pointer only coarsely, to keep traffic low.
        var coarse = s
        coarse.pointer = .init(x: (p.x / 50).rounded() * 50, y: (p.y / 50).rounded() * 50)
        guard coarse != lastState else { return }
        lastState = coarse
        var data = (try? JSONValue.from(s)) ?? [:]
        if case .object(var o) = data {
            o["drive_consent"] = .bool(config.driveConsent)
            data = .object(o)
        }
        connection.send(Envelope(type: EventType.clientState, session: sessionID, ts: clock.now(), data: data))
    }

    // MARK: - Incoming

    func handle(_ env: Envelope) {
        // Brain-initiated work counts as activity: (re)start capture so fresh
        // frames exist for it. Pure notifications (labels/clocks) do not
        // resurrect an idle-stopped stream.
        switch env.type {
        case EventType.commands, EventType.liveState, EventType.axQuery, EventType.taskUpdated:
            ensureCapture()
        default:
            break
        }
        switch env.type {
        case EventType.sessionCreated:
            if let c = try? env.payload(SessionCreated.self) {
                sessionID = c.session
                // With a token the brain must prove it holds it before this
                // session may stream frames or run commands. Fail closed:
                // a missing/wrong proof leaves the gate shut (frames are
                // dropped in sendFrame, commands ack-failed in pump).
                if !config.brainToken.isEmpty {
                    if let proof = c.auth_proof, let expected = expectedAuthProof,
                       Self.constantTimeEqual(proof, expected) {
                        brainAuthenticated = true
                        events.log("brain authenticated (auth proof verified)")
                    } else {
                        brainAuthenticated = false
                        events.log("brain auth proof missing or wrong; not trusting this session")
                        return
                    }
                }
                events.connected(c)
            }
        case EventType.labelUpdated:
            if let l = try? env.payload(LabelUpdated.self) {
                if l.label == "Paused" || l.label == "Listening" { halt(nack: nil) }
                overlay?.model.setLabel(l.label, detail: l.detail)
                events.label(l)
            }
        case EventType.commands:
            if let c = try? env.payload(CommandsEvent.self) {
                queue += c.cmds.map { var w = $0; if w.frame_seq == nil { w.frame_seq = c.frame_seq }; return w }
                pump()
            }
        case EventType.safetyStarted, EventType.safetyFinished:
            if let s = try? env.payload(SafetyEvent.self) {
                events.safety(s, env.type == EventType.safetyFinished)
                if s.outcome == "block" { overlay?.model.showError(s.reason.map { String($0.prefix(40)) } ?? "Blocked for safety") }
            }
        case EventType.confirmRequest:
            if let r = try? env.payload(ConfirmRequest.self) { confirm(r) }
        case EventType.inkDraw:
            if let i = try? env.payload(InkDraw.self) { ink(i) }
        case EventType.say:
            if let s = try? env.payload(SayEvent.self) {
                overlay?.model.say(s.text)
                events.say(s.text)
            }
        case EventType.taskUpdated:
            if let t = try? env.payload(TaskUpdated.self) {
                if t.state == "done", overlay?.model.state != .error { overlay?.model.set(state: .done) }
                events.task(t)
            }
        case EventType.axQuery:
            if let q = try? env.payload(AXQuery.self) { answerAX(q) }
        case EventType.liveState:
            if let l = try? env.payload(LiveState.self) {
                live = l.on ? l : nil
                if !l.on { voice.flush() }
                overlay?.model.set(state: l.on ? .listening : .idle)
                if let e = l.error { overlay?.model.showError(e) }
                events.liveState(l)
            }
        case EventType.liveTranscript:
            if let t = try? env.payload(LiveTranscript.self) {
                if t.role == "user" { overlay?.model.transcript(t.text) } else { overlay?.model.say(t.text) }
                events.liveTranscript(t)
            }
        case EventType.liveActivity:
            if let a = try? env.payload(LiveActivity.self) {
                if a.interrupted == true { voice.flush() }
                if a.who == "user", a.active, !busy { overlay?.model.set(state: .listening) }
                events.liveActivity(a)
            }
        case EventType.clockReport:
            if let c = try? env.payload(ClockReport.self) { events.clock(c) }
        case EventType.error:
            if let e = try? env.payload(ErrorEvent.self) {
                overlay?.model.showError(e.message)
                events.error(e)
            }
        default:
            events.log("unhandled event \(env.type)")
        }
    }

    func confirm(_ r: ConfirmRequest) {
        if !config.confirmRisky {
            // Settings opted out of confirmation friction: approve w/o asking.
            events.log("confirmation auto-approved (Confirm risky is off in Settings)")
            send(EventType.confirmReply, ConfirmReply(confirmID: r.confirm_id, approved: true))
            return
        }
        if let o = overlay {
            let cap = config.confirmCountdownS > 0 ? config.confirmCountdownS : 10
            o.model.requestConfirm(id: r.confirm_id, summary: r.summary, countdown: min(r.countdown_s, cap))
        } else {
            let ok = config.autoConfirm ?? false
            events.log("confirmation \(ok ? "approved" : "denied") by --confirm policy")
            send(EventType.confirmReply, ConfirmReply(confirmID: r.confirm_id, approved: ok))
        }
    }

    func ink(_ i: InkDraw) {
        guard let o = overlay, let m = latest else { return }
        let x = i.params["x"]?.double ?? 0, y = i.params["y"]?.double ?? 0
        let w = i.params["w"]?.double ?? i.params["r"].map { ($0.double ?? 10) * 2 } ?? 40
        let h = i.params["h"]?.double ?? w
        let a = m.toGlobal(x, y), b = m.toGlobal(x + w, y + h)
        let color = Theme.Palette.canopy
        o.model.draw(.init(shape: i.shape, rect: CGRect(x: a.x, y: a.y, width: b.x - a.x, height: b.y - a.y), color: color,
                           until: BuddyModel.now + Double(i.ttl_ms ?? 1200) / 1000, text: i.params["text"]?.string))
    }

    // MARK: - Commands

    /// Run queued commands one at a time; acknowledge each.
    func pump() {
        guard inFlight == nil, !queue.isEmpty else { return }
        let cmd = queue.removeFirst()
        inFlight = cmd
        busy = true
        guard authReady else {
            // Drop-with-log: never execute for an unproven brain, but still
            // ack-fail so the brain's pending command resolves instead of hanging.
            events.log("dropping command until the brain proves its token: \(cmd.cmd_id)")
            finish(cmd, ExecOutcome(ok: false, error: "brain_unauthenticated", via: "none"))
            return
        }
        guard let backend = backend(for: cmd) else {
            finish(cmd, ExecOutcome(ok: false, error: "mode_unavailable", via: "none"))
            return
        }
        let ticket = generation
        let mapping = cmd.frame_seq.flatMap { frames[$0] } ?? latest
        let parsed = CommandParser.parse(cmd.line, width: mapping?.shotW, height: mapping?.shotH)
        guard let p = parsed, let command = p.command else {
            var reason = "unparsed"
            if case .rejected(let r)? = parsed?.result { reason = r }
            finish(cmd, ExecOutcome(ok: false, error: "bad_command: \(reason)", via: "none"))
            return
        }
        if let pt = command.point, history.isStale(seq: cmd.frame_seq, now: clock.now(), point: pt) {
            finish(cmd, ExecOutcome(ok: false, error: "stale_target", via: "none"))
            return
        }
        // Never block the serial input queue (and therefore Stop) on a wait.
        if case .wait(let ms) = command {
            DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(ms)) { [weak self] in
                guard let self, self.generation == ticket else { return }
                self.finish(cmd, ExecOutcome(ok: true, via: "noop", postedAt: self.clock.now()))
            }
            return
        }
        // The Drop flies to the target first; the action fires on landing.
        var target: CGPoint?
        if let pt = command.point, let m = mapping {
            let g = m.toGlobal(Double(pt.x), Double(pt.y))
            target = CGPoint(x: g.x, y: g.y)
        }
        let run = { [weak self] in
            guard let self, self.generation == ticket else { return }
            self.work.async {
                let out = backend.execute(command, mapping: mapping)
                DispatchQueue.main.async {
                    if self.generation == ticket { self.finish(cmd, out) }
                }
            }
        }
        if let o = overlay, let t = target {
            if config.flyBeforeActing {
                o.model.fly(to: t) { run() }
            } else {
                o.model.fly(to: t)  // cosmetic only: act on takeoff, still animate
                run()
            }
        } else {
            run()
        }
    }

    /// What the brain gets for one command: `error` and `observed` only,
    /// never `localNote`.
    func commandResult(_ cmd: WireCommand, _ out: ExecOutcome) -> CommandResult {
        var obs = out.observedJSON
        if case .object(var o) = obs, !out.planned.isEmpty, config.mode == .dryRun {
            o["planned"] = .array(out.planned.prefix(12).map { .string($0.describe) })
            obs = .object(o)
        }
        return CommandResult(cmdID: cmd.cmd_id, ok: out.ok, at: out.postedAt ?? clock.now(), error: out.error, observed: obs)
    }

    func finish(_ cmd: WireCommand, _ out: ExecOutcome) {
        guard inFlight?.cmd_id == cmd.cmd_id else { return }  // NACKed meanwhile
        inFlight = nil
        busy = !queue.isEmpty
        send(EventType.commandResults, CommandResults(results: [commandResult(cmd, out)]))
        // The local note may name another app: log and show it, never send it.
        // While the model may see Freefall the pill can land in a frame, so
        // it then shows the error without the name.
        if let note = out.localNote {
            events.log("cmd \(cmd.cmd_id): \(note)")
            if let o = overlay { o.model.showError(o.visibleToCapture ? "Blocked by another app" : note) }
        }
        events.commandDone(cmd, out)
        if !queue.isEmpty {
            DispatchQueue.main.async { [weak self] in self?.pump() }
        }
    }

    // MARK: - Stop paths

    func userInput(_ d: InputArbiter.Decision) {
        switch d {
        case .ignore: return
        case .interrupt: halt(nack: .userInput)
        case .killAll:
            halt(nack: .escape)
            stopped = true
            overlay?.model.set(state: .paused, text: "Stopped")
        }
    }

    public func userStop() {
        stopped = true
        overlay?.model.cancelLanding()
        halt(nack: .escape)
    }

    /// Cancel pending work, release held input, tell the brain.
    ///
    /// Non-blocking on the caller (the main/tap paths that invoke Stop): the
    /// ids, queue, in-flight slot, generation and busy flag are all captured
    /// and cleared synchronously, so Stop feels instant and Esc is never
    /// delayed by in-flight AX/CGEvent work. Only the release itself runs
    /// async on the serial work queue (behind any command already executing
    /// there, so it cannot race that command's held state), and the NACK is
    /// sent from main once the release lands. The executors are captured
    /// directly (not via self) so the release still happens if the session
    /// is dropped before the block runs; close() additionally bounds the
    /// drain with a semaphore wait.
    func halt(nack scope: NackScope?) {
        let ids = ([inFlight] + queue.map { Optional($0) }).compactMap { $0?.cmd_id }
        queue.removeAll()
        if scope == .escape { voice.flush() }
        inFlight = nil
        busy = false
        generation = UUID()
        executor.stopRequested = true
        simulation.stopRequested = true
        let sim = simulation
        let exec = executor
        work.async {
            let released = sim.releaseAll() + exec.releaseAll()
            guard let scope else { return }
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                if !ids.isEmpty || scope == .escape || !released.isEmpty {
                    self.send(EventType.inputNack, InputNack(scope: scope, cmdIDs: ids, released: released))
                    self.events.log("nack \(scope.rawValue) cmds=\(ids) released=\(released)")
                }
            }
        }
    }

    /// Release held keys and buttons if the process dies with them down.
    ///
    /// Termination signals are delivered via DispatchSourceSignal sources,
    /// whose handlers run on a dispatch queue -- a safe context for Swift
    /// and CGEvent posting. The previous raw signal() handlers called
    /// Swift directly in (async-)signal context, which is unsafe. The
    /// default action is ignored with signal(SIG_IGN) as DispatchSourceSignal
    /// requires, otherwise the process would die before delivery; the
    /// handler releases, then restores SIG_DFL and re-raises, preserving the
    /// previous exit semantics. Installed once (start() runs per session,
    /// e.g. on every reconnect): `current` is refreshed every call and the
    /// atexit handler reads it at exit, but sources/handlers are registered
    /// only on the first call. Install happens on the start() caller's
    /// (main) thread before connecting, which is what makes the plain
    /// static flag sound here.
    func installCrashRelease() {
        ClientSession.current = self
        guard !Self.crashReleaseInstalled else { return }
        Self.crashReleaseInstalled = true
        atexit { ClientSession.current?.executor.releaseAll() }
        let releaseQueue = DispatchQueue(label: "freefall.crash-release")
        for sig in [SIGINT, SIGTERM, SIGHUP] {
            _ = signal(sig, SIG_IGN)
            let source = DispatchSource.makeSignalSource(signal: sig, queue: releaseQueue)
            source.setEventHandler {
                ClientSession.current?.executor.releaseAll()
                _ = signal(sig, SIG_DFL)
                raise(sig)
            }
            Self.crashSources.append(source)
            source.resume()
        }
    }

    // MARK: - Brain mutual auth helpers

    /// `byteCount` cryptographically random bytes as lowercase hex, or nil.
    static func randomHex(byteCount: Int) -> String? {
        var bytes = [UInt8](repeating: 0, count: byteCount)
        guard SecRandomCopyBytes(kSecRandomDefault, byteCount, &bytes) == errSecSuccess else { return nil }
        return bytes.map { String(format: "%02x", $0) }.joined()
    }

    static func hexData(_ hex: String) -> Data? {
        func digit(_ c: Character) -> UInt8? {
            guard let v = c.asciiValue else { return nil }
            switch v {
            case 48...57: return v - 48          // 0-9
            case 97...102: return v - 97 + 10    // a-f
            case 65...70: return v - 65 + 10     // A-F
            default: return nil
            }
        }
        let chars = Array(hex)
        guard !chars.isEmpty, chars.count % 2 == 0 else { return nil }
        var out = Data(capacity: chars.count / 2)
        var i = 0
        while i < chars.count {
            guard let hi = digit(chars[i]), let lo = digit(chars[i + 1]) else { return nil }
            out.append(hi * 16 + lo)
            i += 2
        }
        return out
    }

    /// HMAC-SHA256(key = token UTF-8 bytes, message = nonce bytes), hex.
    /// Matches the brain's brain_auth_proof exactly (token is NOT hex-decoded).
    static func authProof(token: String, nonceHex: String) -> String? {
        guard let nonce = hexData(nonceHex) else { return nil }
        let key = SymmetricKey(data: Data(token.utf8))
        let mac = HMAC<SHA256>.authenticationCode(for: nonce, key: key)
        return mac.withUnsafeBytes { raw in
            raw.map { String(format: "%02x", $0) }.joined()
        }
    }

    static func constantTimeEqual(_ a: String, _ b: String) -> Bool {
        let x = Array(a.utf8), y = Array(b.utf8)
        guard x.count == y.count else { return false }
        var diff: UInt8 = 0
        for i in x.indices { diff |= x[i] ^ y[i] }
        return diff == 0
    }

    /// Retained for the process lifetime: a deallocated DispatchSourceSignal
    /// stops delivering signals.
    private static var crashSources: [DispatchSourceSignal] = []
    private static var crashReleaseInstalled = false

    nonisolated(unsafe) static weak var current: ClientSession?
}
