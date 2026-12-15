import Foundation
import FreefallCore
import SwiftUI

extension ClientSession {
    /// A walkthrough has no WireCommand, executor or keyboard event path.
    @discardableResult
    public func startTutorial(_ request: String) -> Bool {
        guard supportsTutorial, config.mode == .guide, config.captureEnabled, let overlay, overlay.model.visible,
              !overlay.drawing.store.paused, tutorialID == nil,
              live == nil, !busy, connection.isOpen, !request.isEmpty, request.unicodeScalars.count <= 1024 else { return false }
        let id = UUID().uuidString
        tutorialID = id
        resumeInput()
        send(EventType.tutorialControl, TutorialControl(id: id, action: "start", request: request))
        return true
    }

    public func tutorialAction(_ action: String) {
        guard let id = tutorialID, ["next", "back", "stop"].contains(action) else { return }
        if action == "stop" { clearTutorial() }
        send(EventType.tutorialControl, TutorialControl(id: id, action: action))
    }

    func clearTutorial() {
        guard tutorialID != nil else { return }
        tutorialID = nil
        tutorialTicket = nil
        stopSpeaking()
        overlay?.model.clearTutorialPoint()
        overlay?.model.bubble = nil
        events.tutorial(nil)
    }

    func showTutorial(_ update: TutorialState) {
        guard config.mode == .guide, !stopped, update.id == tutorialID, let model = overlay?.model else { return }
        switch update.state {
        case "step":
            guard let seq = update.frame_seq, let map = frames[seq], map == latest,
                  let x = update.x, let y = update.y, (0..<map.shotW).contains(x), (0..<map.shotH).contains(y),
                  let number = update.number, let total = update.total, number > 0, number <= total else {
                tutorialAction("stop")
                model.showError("Screen changed. Restart the walkthrough.")
                return
            }
            let p = map.toGlobal(Double(x), Double(y))
            let point = CGPoint(x: p.x, y: p.y)
            model.clearTutorialPoint()
            let ticket = UUID()
            tutorialTicket = ticket
            let pid = capturer?.bound?.pid
            guard config.captureMode == .screen || pid != nil else { tutorialAction("stop"); return }
            // Use the same local, bounds-only secure-field lookup as other Guide drawings.
            axWork.async { [weak self] in
                guard let self else { return }
                let found = self.drawLookup(point, pid, true)
                DispatchQueue.main.async {
                    guard self.tutorialTicket == ticket, self.tutorialID == update.id,
                          !self.stopped, self.latest == map, let overlay = self.overlay else { return }
                    guard overlay.model.visible, !overlay.drawing.store.paused,
                          pid == nil || (self.capturer?.bound?.pid == pid && found.window?.pid == pid),
                          overlay.model.showTutorialPoint(point, clip: self.inkClip(map) ?? [], fields: found.fields) else {
                        self.tutorialAction("stop")
                        overlay.model.showError("Can't mark this part of the screen.")
                        return
                    }
                    self.events.guide(GuideMark(kind: "point", point: point, label: update.text))
                }
            }
        case "planning":
            events.tutorial(update)
            return
        case "hint": break
        case "completed": clearTutorial()
        case "stopped":
            clearTutorial()
            return
        case "error":
            clearTutorial()
            model.showError(update.text)
            return
        default: return
        }
        stopSpeaking()
        model.say(update.text)
        speaker?.speak(update.text)
        if tutorialID != nil { events.tutorial(update) }
    }
}

extension BuddyModel {
    func clearTutorialPoint() {
        if let id = tutorialInk { ink.removeAll { $0.id == id } }
        tutorialInk = nil
    }

    @discardableResult
    func showTutorialPoint(_ point: CGPoint, clip: [CGRect], fields: [CGRect]) -> Bool {
        clearTutorialPoint()
        let rect = CGRect(x: point.x - 18, y: point.y - 18, width: 36, height: 36)
        guard clip.contains(where: { $0.contains(point) }),
              !SecureFields.covers(DrawPlacement(rect: rect), shape: .circle, fields: fields) else { return false }
        let mark = Ink(shape: "circle", rect: rect, color: Theme.Palette.canopy, until: .infinity, clip: clip)
        tutorialInk = mark.id
        draw(mark)
        return true
    }
}
