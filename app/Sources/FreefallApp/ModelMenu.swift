import AppKit
import FreefallCore
import SwiftUI

/// The model as a menu of priced models that can see the screen (setup and
/// Settings), over `ModelCatalog`. "Type another model id…" reveals the
/// host's typed field; picking a listed model hides it again. Hosts only use
/// it for a provider with catalog entries, and dress the control and the
/// field in their own style and accessibility labels.
struct ModelMenu<Control: View, Field: View>: View {
    let provider: String
    @Binding var model: String
    /// After a listed model replaced the current one: a running brain picks it up.
    let picked: () -> Void
    /// The pop-up, sized and labelled by the host.
    let control: (ModelPopUp) -> Control
    /// The typed field, bound by the host to the same model.
    let field: () -> Field
    @ViewState private var typing = false
    @FocusState private var fieldFocused: Bool

    init(provider: String, model: Binding<String>, picked: @escaping () -> Void,
         @ViewBuilder control: @escaping (ModelPopUp) -> Control, @ViewBuilder field: @escaping () -> Field) {
        self.provider = provider
        _model = model
        self.picked = picked
        self.control = control
        self.field = field
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            control(ModelPopUp(entries: ModelCatalog.entries(for: provider),
                               current: ModelCatalog.current(provider: provider, model: model),
                               pick: choose, typeAnother: reveal))
            if typing { field().focused($fieldFocused) }
        }
        .onChange(of: provider) { _, _ in typing = false }
    }

    func choose(_ id: String) {
        typing = false
        guard id != model else { return }
        model = id
        picked()
    }

    func reveal() {
        typing = true
        DispatchQueue.main.async { fieldFocused = true }
    }
}

/// The native pop-up: each model's name with its price as the subtitle and
/// its tag as a badge, a divider, "Type another model id…", and a line that
/// is not clickable. A saved id that is not listed shows by its id, checked,
/// just above "Type another model id…".
struct ModelPopUp: NSViewRepresentable {
    let entries: [ModelCatalog.Entry]
    let current: ModelCatalog.Current
    let pick: (String) -> Void
    let typeAnother: () -> Void

    final class Coordinator: NSObject {
        var pick: (String) -> Void = { _ in }
        var typeAnother: () -> Void = {}
        var built: [String] = []
        var selected: NSMenuItem?
        weak var button: NSPopUpButton?

        @objc func choose(_ item: NSMenuItem) {
            if let id = item.representedObject as? String {
                pick(id)
            } else {
                // The button keeps naming the model, not the action.
                button?.select(selected)
                typeAnother()
            }
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSPopUpButton {
        let button = NSPopUpButton(frame: .zero, pullsDown: false)
        button.autoenablesItems = false
        button.setContentHuggingPriority(.defaultLow, for: .horizontal)
        button.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        button.cell?.lineBreakMode = .byTruncatingTail
        context.coordinator.button = button
        return button
    }

    func updateNSView(_ button: NSPopUpButton, context: Context) {
        let c = context.coordinator
        c.pick = pick
        c.typeAnother = typeAnother
        let key = entries.map(\.id) + [current.id]
        if key != c.built {
            c.built = key
            let (menu, selected) = Self.menu(entries: entries, current: current, target: c)
            button.menu = menu
            c.selected = selected
        }
        button.select(c.selected)
    }

    /// The menu and the item that stands for the current model.
    static func menu(entries: [ModelCatalog.Entry], current: ModelCatalog.Current,
                     target: Coordinator) -> (NSMenu, NSMenuItem?) {
        let menu = NSMenu()
        menu.autoenablesItems = false
        var selected: NSMenuItem?
        let action = #selector(Coordinator.choose(_:))
        for e in entries {
            let item = NSMenuItem(title: e.name, action: action, keyEquivalent: "")
            item.target = target
            item.representedObject = e.id
            item.toolTip = e.id
            if #available(macOS 14.4, *) {
                item.subtitle = e.price
            } else {
                item.attributedTitle = twoLines(e.name, e.price)
            }
            if let tag = e.tag { item.badge = NSMenuItemBadge(string: tag) }
            item.setAccessibilityLabel([e.name, e.tag, e.price].compactMap { $0 }.joined(separator: ", "))
            menu.addItem(item)
            if e.id == current.id { selected = item }
        }
        menu.addItem(.separator())
        if !current.listed {
            let item = NSMenuItem(title: current.id, action: action, keyEquivalent: "")
            item.target = target
            item.representedObject = current.id
            menu.addItem(item)
            selected = item
        }
        let type = NSMenuItem(title: ModelCatalog.typeAnother, action: action, keyEquivalent: "")
        type.target = target
        menu.addItem(type)
        let note = NSMenuItem(title: ModelCatalog.screenNote, action: nil, keyEquivalent: "")
        note.isEnabled = false
        note.image = NSImage(systemSymbolName: "eye", accessibilityDescription: nil)
        note.attributedTitle = NSAttributedString(string: ModelCatalog.screenNote, attributes: [
            .font: NSFont.menuFont(ofSize: NSFont.smallSystemFontSize),
            .foregroundColor: NSColor.secondaryLabelColor,
        ])
        menu.addItem(note)
        return (menu, selected)
    }

    /// Name over price, for macOS before 14.4 (no menu item subtitles).
    static func twoLines(_ title: String, _ subtitle: String) -> NSAttributedString {
        let s = NSMutableAttributedString(string: title, attributes: [.font: NSFont.menuFont(ofSize: 0)])
        s.append(NSAttributedString(string: "\n" + subtitle, attributes: [
            .font: NSFont.menuFont(ofSize: NSFont.smallSystemFontSize),
            .foregroundColor: NSColor.secondaryLabelColor,
        ]))
        return s
    }
}

/// The open menu drawn in SwiftUI, for PNGs only: ImageRenderer cannot
/// capture a pop-up while it is open. Same rows, same order, same words.
struct ModelMenuPreview: View {
    let provider: String
    let model: String

    var body: some View {
        let current = ModelCatalog.current(provider: provider, model: model)
        VStack(alignment: .leading, spacing: 2) {
            ForEach(ModelCatalog.entries(for: provider)) { e in
                row(checked: e.id == current.id) {
                    HStack(spacing: 6) {
                        Text(e.name).font(.system(size: 13, weight: .semibold))
                        if let tag = e.tag {
                            Text(tag).font(.system(size: 10, weight: .semibold)).foregroundStyle(.secondary)
                                .padding(.horizontal, 6).padding(.vertical, 1)
                                .background(Capsule().fill(Color.secondary.opacity(0.18)))
                        }
                    }
                    Text(e.price).font(.system(size: 11)).foregroundStyle(.secondary)
                }
            }
            Divider().padding(.horizontal, 10).padding(.vertical, 4)
            if !current.listed {
                row(checked: true) { Text(current.id).font(.system(size: 13)) }
            }
            row(checked: false) { Text(ModelCatalog.typeAnother).font(.system(size: 13)) }
            row(checked: false) {
                Label(ModelCatalog.screenNote, systemImage: "eye").font(.system(size: 11)).foregroundStyle(.secondary)
            }
        }
        .padding(.vertical, 5)
        .frame(width: 320, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 10).fill(Color(nsColor: .windowBackgroundColor)))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color(nsColor: .separatorColor), lineWidth: 0.5))
        .padding(16)
    }

    func row<Content: View>(checked: Bool, @ViewBuilder _ content: () -> Content) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: "checkmark").font(.system(size: 11, weight: .semibold)).opacity(checked ? 1 : 0)
            VStack(alignment: .leading, spacing: 1) { content() }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12).padding(.vertical, 4)
    }
}
