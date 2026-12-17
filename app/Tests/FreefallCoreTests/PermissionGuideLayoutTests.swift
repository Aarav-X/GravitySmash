import CoreGraphics
import Testing
@testable import FreefallCore

@Suite struct PermissionGuideLayoutTests {
    typealias L = PermissionGuideLayout

    @Test func picksTheSettingsWindowOverItsSheetsAndOtherApps() {
        let main = CGRect(x: 100, y: 50, width: 722, height: 640)
        let windows = [
            L.Window(pid: 7, layer: 0, quartzBounds: CGRect(x: 0, y: 0, width: 1400, height: 900)),  // another app
            L.Window(pid: 42, layer: 0, quartzBounds: CGRect(x: 300, y: 200, width: 420, height: 260)),  // a sheet
            L.Window(pid: 42, layer: 0, quartzBounds: main),
            L.Window(pid: 42, layer: 25, quartzBounds: CGRect(x: 0, y: 0, width: 1500, height: 24)),  // its menu
            L.Window(pid: 42, layer: 0, quartzBounds: CGRect(x: 0, y: 0, width: 40, height: 40)),
        ]
        #expect(L.settingsWindow(in: windows, pid: 42) == main)
        #expect(L.settingsWindow(in: windows, pid: 99) == nil)
    }

    @Test func flipsQuartzToAppKitCoordinates() {
        let r = L.appKitRect(fromQuartz: CGRect(x: 100, y: 50, width: 722, height: 640), mainScreenHeight: 1117)
        #expect(r == CGRect(x: 100, y: 427, width: 722, height: 640))
    }

    @Test func centresTheCardOnTheListNotTheWholeWindow() {
        let window = CGRect(x: 100, y: 427, width: 722, height: 640)
        let pane = L.pane(of: window)
        #expect(pane == CGRect(x: 322, y: 427, width: 500, height: 588))
        let card = L.cardPanel(size: CGSize(width: 300, height: 160), margin: 18, in: window)
        #expect(card.midX == pane.midX)
        #expect(card.minY + 18 == window.minY + L.bottomInset)
        #expect(card.size == CGSize(width: 300, height: 160))
    }

    @Test func aNarrowWindowHasNoSidebarToSkip() {
        let window = CGRect(x: 0, y: 0, width: 480, height: 500)
        #expect(L.pane(of: window).minX == 0)
        #expect(L.cardPanel(size: CGSize(width: 300, height: 160), margin: 18, in: window).midX == 240)
    }
}
