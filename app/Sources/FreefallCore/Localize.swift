import Foundation

/// Look `text` up in the app's string table (the keys are the English source
/// strings) and return the translation, or `text` itself when it has none.
///
/// The string table translates `Text("...")` literals and `String(localized:)`
/// by itself. Text built at runtime, or handed to a view as a plain `String`,
/// reaches SwiftUI verbatim, so those places pass through `L`.
public func L(_ text: String) -> String {
    guard !text.isEmpty else { return text }
    return Bundle.main.localizedString(forKey: text, value: text, table: nil)
}

/// A confirmation summary as the brain sends it: a command line with what
/// its element id stands for (`press return (button "Send")`), or a safety
/// verdict reason (`deletes: cmd+a, delete`, `multiline text presses Return`,
/// `risk 0.86 >= 0.50`). Words outside quotes and the common key names are
/// translated; the quoted app text (which comes from the target app) and the
/// numbers stay exactly as they are.
public func localizedSummary(_ text: String) -> String {
    let exact = L(text)
    if exact != text { return exact }
    let replacements: [(String, String)] = [
        ("no usable risk score: ", "无法评估风险："),
        ("deletes: ", "将删除："), ("sends: ", "将发送："),
        ("multiline text presses Return", "多行文本里按 Return 会发送"),
        (" (held: ", "（按住中："), ("(held: ", "（按住中："),
        ("press ", "按下 "), ("type ", "输入 "), ("click ", "点击 "), ("double ", "双击 "),
        ("scroll ", "滚动 "), ("drag ", "拖动 "), ("move ", "移动 "), ("wait ", "等待 "),
        ("hold ", "按住 "), ("release ", "松开 "), ("open ", "打开 "), ("focus ", "聚焦 "),
        ("say ", "说 "), ("done ", "完成 "), ("inspect", "细看"), ("clear ", "清除 "),
        ("box ", "框选 "), ("arrow ", "箭头 "), ("label ", "标签 "), ("step ", "步骤 "),
        ("button ", "按钮 "), ("link ", "链接 "), ("text field ", "文本框 "), ("search field ", "搜索框 "),
        ("menu item ", "菜单项 "), ("menu ", "菜单 "), ("dialog ", "对话框 "), ("window ", "窗口 "),
        ("checkbox ", "复选框 "), ("tab ", "标签页 "), ("risk ", "风险 "), ("(", "（"), (")", "）"),
    ]
    let keys: [(String, String)] = [
        ("return", "回车"), ("enter", "回车"), ("escape", "Esc"), ("esc", "Esc"),
        ("space", "空格"), ("tab", "Tab"), ("delete", "删除"), ("backspace", "退格"),
        ("cmd", "⌘"), ("command", "⌘"), ("ctrl", "⌃"), ("control", "⌃"),
        ("option", "⌥"), ("alt", "⌥"), ("shift", "⇧"),
        ("up", "上方向键"), ("down", "下方向键"), ("left", "左方向键"), ("right", "右方向键"),
    ]
    func translate(_ text: String) -> String {
        var s = text
        for (en, zh) in replacements { s = s.replacingOccurrences(of: en, with: zh) }
        for (en, zh) in keys {
            s = s.replacingOccurrences(of: "(?<![A-Za-z0-9_])" + en + "(?![A-Za-z0-9_])", with: zh,
                                       options: [.regularExpression, .caseInsensitive])
        }
        return s
    }
    var out = ""
    var run = ""
    var inQuotes = false
    for ch in text {
        if ch == "\"" {
            out += inQuotes ? run : translate(run)
            run = ""
            out.append(ch)
            inQuotes.toggle()
        } else {
            run.append(ch)
        }
    }
    out += inQuotes ? run : translate(run)
    return out
}
