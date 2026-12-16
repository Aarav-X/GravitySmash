"""Windows UI strings. The English text is the message ID and the fallback."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

LANGUAGES = {"en": "English", "zh": "简体中文"}

ZH = {
    "Offline demo": "离线演示",
    "Windows screen assistant": "Windows 屏幕助手",
    "Ready": "准备就绪",
    "Protocol": "模型协议",
    "Base URL": "请求地址（Base URL）",
    "API key": "API 密钥",
    "Model ID (select or type)": "模型 ID（下拉选择或手动填写）",
    "Fetch models": "获取模型",
    "Test connection": "测试连接",
    "Text test may incur a fee": "仅测试文本，可能计费",
    "Save profile": "保存配置",
    "Forget": "忘记",
    "Task": "任务",
    "Allow mouse and keyboard control": "允许实际操作",
    "Stop": "停止",
    "Activity": "运行记录",
    "Open logs": "打开日志文件夹",
    "Press Esc twice to stop a task": "连续按两次 Esc 可停止任务",
    "Cannot open saved profiles. Check your Windows account or enter the settings manually.": "已保存的配置无法解密或读取，请检查当前 Windows 账户。仍可手动填写。",
    "Loaded your saved profile. No connection or data transfer has been made.": "已载入当前 Windows 账户保存的配置。尚未连接或发送数据。",
    "Mode": "运行方式",
    "Enter your URL and key, then fetch models or type a vision model ID.": "填写地址和密钥，获取模型后选择支持图片输入的模型。也可以直接填写模型 ID。",
    "Testing never captures your screen. Save profile encrypts your settings with your Windows account.": "测试连接不会读取屏幕。点击「保存配置」才会将填写的密钥加密保存在当前 Windows 账户中。",
    "API key (optional)": "API 密钥（可留空）",
    "Local simulation · No setup required": "本机模拟 · 无需配置",
    "Run the demo to check screen capture and task planning.": "首次使用可直接点击「运行演示」，检查屏幕捕获和任务规划。",
    "To use your own model, select a protocol such as OpenAI, Claude or Gemini.": "要连接自己的模型，请在「模型协议」中选择 OpenAI 兼容、Claude 或 Gemini 等服务。",
    "The endpoint changed. Enter a key for the new URL.": "地址已更改。请为新地址重新填写密钥。",
    "Could not save the profile. {error}": "保存失败。{error}",
    "Profile encrypted for your Windows account. It will load on startup with live control off.": "配置已用当前 Windows 账户加密保存。下次打开会自动载入，实际操作仍需确认。",
    "Could not remove the profile. Check file permissions.": "无法移除已保存的配置，请检查文件权限。",
    "Removed this protocol’s saved profile and cleared the key.": "已移除当前协议的已保存配置，并清空密钥。",
    "Captures the screen locally and simulates actions. No network, key or actual input is needed.": "仅在本机读取屏幕并模拟操作。无需密钥，不联网，也不会移动鼠标或输入文字。",
    "Run demo": "运行演示",
    "Preview sends your task and screenshots to the model without controlling your computer.": "预览会把任务和当前显示器的截图发送给模型，不会操作电脑。",
    "Live mode sends your task and screenshots to the model and allows mouse and keyboard control.": "实际操作会把任务和当前显示器的截图发送给模型，并允许控制鼠标和键盘。",
    "Run live": "确认执行",
    "Preview task": "预览任务",
    "Check settings": "请检查配置",
    "Fetching models": "正在获取模型",
    "Testing": "正在测试",
    "Requesting the model list": "正在获取模型列表",
    "Sending a text-only test": "正在发送纯文本测试",
    "Stopped": "已停止",
    "Request stopped.": "已停止请求。",
    "Fetch failed": "获取失败",
    "Test failed": "测试失败",
    "Some compatible services have no list endpoint. Type a model ID and try Test connection.": "部分兼容服务不提供列表。可手动输入模型 ID，再点「测试连接」。",
    "Models found · {count}": "已获取 {count} 个模型",
    "Model list received. Select a vision model and test the connection.": "模型列表可访问。请在模型 ID 下拉框中选择支持图片输入的模型，再点「测试连接」。",
    "Connected": "连接成功",
    "{model} returned text in {ms} ms. No screenshot was sent.": "{model} 已返回文本，用时 {ms} 毫秒。未发送截图。",
    "Enter a task and select Preview task. Screen tasks also require image input.": "请填写任务并点击「预览任务」。屏幕任务还需要模型支持图片输入。",
    "Cannot open the log folder. {error}": "无法打开日志文件夹。{error}",
    "Enter the API key only in the key field.": "请只在密钥栏填写 API 密钥。",
    "The model can control your mouse and keyboard. Press Esc twice to stop.": "将实际控制鼠标和键盘。连续按两次 Esc 可停止。",
    "Preview only. No mouse or keyboard input will be sent.": "只预览操作，不控制鼠标和键盘。",
    "Allow live control?": "允许执行任务？",
    "Share screenshots?": "允许发送屏幕截图？",
    "Your task and full screenshots of the current display will go to\n{host}\nusing {model}.\n\n{action}\nHide sensitive content before continuing. Proceed?": "任务和当前显示器的完整截图将发送到\n{host}\n模型为 {model}。\n\n{action}\n请先隐藏敏感内容。是否继续？",
    "Running": "执行中",
    "Previewing": "预览中",
    "Starting local engine…": "正在启动本地引擎…",
    "Allow this action?": "允许这项操作？",
    "Task stopped. {reason}": "已停止任务。{reason}",
    "Run failed": "运行失败",
    "Task incomplete. See the details above.": "任务未完成，请查看上方原因。",
    "Needs input": "需要补充信息",
    "Turn limit reached": "已达轮次上限",
    "Unverified": "结果未验证",
    "Completed": "已完成",
    "Finished": "运行结束",
    "Demo complete. No input was sent to your computer.": "演示成功，未向电脑发送实际输入。",
    "Run finished.": "本次运行已结束。",
    "Stopped by user": "用户停止",
    "Stopping": "正在停止",
    "Freefall could not start.": "无法启动 Freefall。",
    "Simulate moving, clicking and typing": "演示移动、单击和输入文字",
    "OpenAI compatible · Chat": "OpenAI 兼容 · Chat Completions",
    "Enter a complete URL without spaces, backslashes or fragments.": "请填写完整请求地址，不能包含空格、反斜杠或片段。",
    "Remove query parameters from the URL. Enter the key separately.": "地址中不能包含查询参数，请在密钥栏单独填写 API 密钥。",
    "Use HTTPS or local HTTP. The URL must not contain credentials.": "请使用有效的 HTTPS 地址，本机服务也可用 HTTP。地址中不能包含账号或密钥。",
    "The request path does not match the protocol. Check the protocol or enter a base URL.": "请求路径与所选协议不匹配，请核对协议或填写基础地址。",
    "Choose a provider.": "请选择模型服务。",
    "Choose or enter a valid model ID.": "请选择或手动填写有效的模型 ID。",
    "Enter an API key for this URL.": "请为当前请求地址填写 API 密钥。",
    "Enter a task first.": "请先填写任务。",
    "The offline demo only supports preview mode.": "离线演示只支持预览。",
    "Paste only the API key, without spaces, line breaks or non-ASCII characters.": "密钥中不能包含空格、换行或非 ASCII 字符，请只粘贴密钥值。",
    "Select the provider again.": "请重新选择模型服务。",
    "Request timed out. Check the network, proxy and service URL.": "请求超时，请检查网络、代理和服务地址。",
    "Connection failed. Check the service, URL and network.": "连接失败，请检查服务是否已启动、请求地址和网络设置。",
    "Check your API key.": "请检查密钥。",
    "Check the key and access permissions.": "请检查密钥和访问权限。",
    "Check the protocol, base URL and model ID.": "请核对协议、地址和模型 ID。",
    "Check your quota or try again later.": "请检查额度或稍后重试。",
    "No text returned. Check whether the model supports this protocol and streamed text output.": "服务未返回文本，请检查模型是否支持所选协议和流式文本输出。",
    "Live mode requires a real model, input monitoring and confirmations.": "执行模式需要真实模型、输入监控和操作确认。",
    "Saved profiles are too large.": "保存的配置文件过大。",
    "Invalid saved profile format.": "保存的配置格式不正确。",
    "The response has no model list. Check the protocol and URL, or type a model ID.": "返回内容中没有模型列表，请检查协议和请求地址，或手动填写模型 ID。",
    "The model list is too large. Type a model ID instead.": "模型列表过大，请手动填写模型 ID。",
    "The service did not return a JSON model list. Check the URL or type a model ID.": "服务没有返回 JSON 模型列表，请检查请求地址或手动填写模型 ID。",
    "No usable models found. Check access or type a model ID.": "没有找到可用模型。请检查访问权限，或手动填写模型 ID。",
    "Invalid pagination in the model list. Type a model ID instead.": "模型列表的分页信息无效，请手动填写模型 ID。",
    "Too many model pages. Type a model ID instead.": "模型列表分页过多，请手动填写模型 ID。",
    "Could not save the language preference.": "无法保存语言偏好。",
    "Esc pressed twice": "连续按了两次 Esc",
    "Screen capture failed": "屏幕捕获失败",
    "Preview step {step} · {command}": "预览步骤 {step} · {command}",
    "Step {step} · {command}": "步骤 {step} · {command}",
    "Model reply · {text}": "模型回复 · {text}",
    "Result · {text}": "运行结果 · {text}",
    "Capturing display {display} · {size}": "正在读取显示器 {display} · {size}",
    "Simulated moving to {point}": "模拟移动到 {point}",
    "Simulated clicking at {point}": "模拟单击 {point}",
    "Simulated typing {text}": "模拟输入 {text}",
}


def _preference() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Freefall" / "language.txt"


def language() -> str:
    try:
        code = _preference().read_text(encoding="ascii").strip()
        if code in LANGUAGES:
            return code
    except (OSError, UnicodeError):
        pass
    if sys.platform == "win32" and ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 4:
        return "zh"
    return "en"


def save_language(code: str) -> None:
    if code not in LANGUAGES:
        raise ValueError("Unsupported language")
    path = _preference()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code, encoding="ascii")


def translate(code: str, message: str, **fields: object) -> str:
    localized = ZH.get(message, message) if code == "zh" else message
    return localized.format(**fields) if fields else localized
