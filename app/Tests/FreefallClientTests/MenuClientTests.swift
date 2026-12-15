import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// `menu "Edit > Clear Results"` on the client (issue #130). Offline: the menu
/// bar is a fake (`findMenu`), nothing is pressed in a real app and no input
/// event is posted.
@Suite struct MenuClientTests {
    final class Presses { var paths: [[String]] = [] }

    func executor(_ mode: InputMode, presses: Presses, pressOK: Bool = true) -> Executor {
        let e = Executor(mode: mode)
        e.menuApp = { 4242 }
        e.findMenu = { _, path in
            switch path.map { $0.lowercased() } {
            case ["edit", "clear results"]:
                return .success(.init(path: ["Edit", "Clear Results"]) {
                    presses.paths.append(path)
                    return pressOK
                })
            case ["file", "print…"]:
                return .failure(ExecError("menu_disabled: File > Print…"))
            default:
                return .failure(ExecError("menu_not_found: \(path.joined(separator: " > ")); closest: Clear Results"))
            }
        }
        return e
    }

    @Test func menuFollowsTheMode() {
        let presses = Presses()
        // Dry-run resolves and reports the path as the app names it, presses nothing.
        var out = executor(.dryRun, presses: presses).execute(.menu(path: ["edit", "clear results"]), mapping: nil)
        #expect(out.ok && out.via == "dry-run" && out.observed["menu"] == "Edit > Clear Results" && out.planned.isEmpty)
        #expect(presses.paths.isEmpty)
        // Background and Drive press through accessibility: no events posted.
        for mode in [InputMode.background, .drive] {
            let e = executor(mode, presses: presses)
            out = e.execute(.menu(path: ["Edit", "Clear Results"]), mapping: nil)
            #expect(out.ok && out.via == "ax-menu" && out.planned.isEmpty)
            #expect(e.postedCount == 0)
        }
        #expect(presses.paths.count == 2)
    }

    @Test func guideRefusesBeforeLookingTheMenuUp() {
        let presses = Presses()
        let e = executor(.guide, presses: presses)
        var looked = false
        e.findMenu = { _, _ in looked = true; return .failure(ExecError("menu_not_found")) }
        let out = e.execute(.menu(path: ["Edit", "Clear Results"]), mapping: nil)
        #expect(!out.ok && out.error == Executor.guideRefusal && !looked)
    }

    @Test func errorsCarryTheReasonForTheBrain() {
        let presses = Presses()
        for mode in [InputMode.dryRun, .background, .drive] {
            let e = executor(mode, presses: presses)
            let miss = e.execute(.menu(path: ["Edit", "Clear"]), mapping: nil)
            #expect(!miss.ok && miss.error?.hasPrefix("menu_not_found: Edit > Clear; closest: Clear Results") == true)
            let off = e.execute(.menu(path: ["File", "Print…"]), mapping: nil)
            #expect(!off.ok && off.error == "menu_disabled: File > Print…")
        }
        #expect(presses.paths.isEmpty)
        let failed = executor(.background, presses: presses, pressOK: false).execute(.menu(path: ["Edit", "Clear Results"]), mapping: nil)
        #expect(!failed.ok && failed.error == "menu_press_failed")
    }

    @Test func inspectMenuReadsTheMenusInEveryModeButGuide() {
        for mode in [InputMode.dryRun, .background, .drive] {
            let e = executor(mode, presses: Presses())
            e.listMenus = { pid in pid == 4242 ? "Edit: Clear Results" : "" }
            let out = e.execute(.inspectMenu, mapping: nil)
            #expect(out.ok && out.via == "ax-read" && out.observed["menus"] == "Edit: Clear Results" && e.postedCount == 0)
        }
        let guide = executor(.guide, presses: Presses())
        #expect(guide.execute(.inspectMenu, mapping: nil).error == Executor.guideRefusal)
    }

    @Test func freefallNeverPressesItsOwnMenus() {
        let presses = Presses()
        let e = executor(.background, presses: presses)
        e.menuApp = { ProcessInfo.processInfo.processIdentifier }
        let out = e.execute(.menu(path: ["Edit", "Clear Results"]), mapping: nil)
        #expect(!out.ok && out.error == "no_target_app" && presses.paths.isEmpty)
    }
}
