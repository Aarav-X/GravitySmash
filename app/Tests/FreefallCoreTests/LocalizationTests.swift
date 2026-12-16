import Testing
@testable import FreefallCore

@Suite struct LocalizationTests {
    @Test func chineseResourcesLoadAndFallBackToEnglish() {
        #expect(L10n.text("Continue", language: "zh-Hans") == "继续")
        #expect(L10n.text("Settings", language: "zh-Hans") == "设置")
        #expect(L10n.text("Continue", language: "en") == "Continue")
        #expect(L10n.text("No such localization key", language: "zh-Hans") == "No such localization key")
    }

    @Test func supportedChineseLanguageTagsAreNormalized() {
        for language in ["zh", "zh-Hans", "zh-Hans-CN", "zh_CN", "zh-cn", "zh-SG"] {
            #expect(L10n.text("Continue", language: language) == "继续", "\(language)")
        }
        #expect(L10n.text("Continue", language: "zh-Hant") == "Continue")
        #expect(L10n.text("Continue", language: "fr") == "Continue")
    }

    @Test func formattedTextKeepsArgumentsInOrder() {
        #expect(L10n.formatted("Port %d is taken by another program.", language: "en",
                              arguments: [8765]) == "Port 8765 is taken by another program.")
        #expect(L10n.formatted("Step %d of %d: %@", language: "zh-Hans",
                              arguments: [2, 3, "语音"]) == "第 2 步，共 3 步：语音")
        #expect(L10n.formatted("Freefall could not reach the brain after %d tries (%@). Check Settings > Brain, or ask again to try once more.",
                              language: "zh-Hans", arguments: [4, "timeout"]).contains("4 次"))
        #expect(L10n.formatted("Downloading %d%%", language: "zh-Hans", arguments: [42]) == "正在下载 42%")
        #expect(L10n.formatted("%@ (%@ model)", language: "zh-Hans",
                              arguments: ["OpenRouter", "Google"]) == "OpenRouter（Google 模型）")
    }

    @Test func dynamicUiStringsAreTranslated() {
        let translations = [
            "Runs on this Mac with Ollama, no key needed": "在这台 Mac 上通过 Ollama 运行，无需密钥",
            "Uses your own Codex CLI (codex login), no API key": "使用你自己的 Codex CLI（codex login），无需 API 密钥",
            "A scripted model for a first look: no key, no network": "用于初步体验的脚本模型：无需密钥，不联网",
            "scroll down": "向下滚动",
            "next tab": "下一个标签页",
            "zoom in": "放大",
            "open Safari": "打开 Safari",
            "again": "再来一次",
            "Blocked for safety": "因安全原因已阻止",
            "Hear": "听见",
            "⌃ control": "⌃ 控制键",
        ]
        for (key, value) in translations {
            #expect(L10n.text(key, language: "zh-Hans") == value, "\(key)")
        }
    }

    @Test func chineseNoticesFitTheOverlayLimit() {
        let notice = CompanionNotice.fit("Freefall 无法在多次重试后连接大脑，请检查设置或再次提问", limit: 20)
        #expect(notice.count <= 20)
        #expect(notice.hasSuffix("…"))
        #expect(CompanionNotice.fit("正在思考") == "正在思考")
    }
}
