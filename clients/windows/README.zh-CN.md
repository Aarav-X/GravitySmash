# Freefall Windows 桌面版

[English](README.md)

## 安装与启动

Windows 10 或 11 的 64 位电脑可以任选一种方式。

- **源码启动**　安装带 pip 和 Tcl/Tk 的 64 位 Python 3.11 至 3.14，再双击项目根目录的 [Start-Freefall.cmd](../../Start-Freefall.cmd)。首次启动需要联网安装依赖。脚本会在项目中创建 `.venv`，并为当前用户添加桌面和开始菜单快捷方式。保留项目目录，更新依赖后重新运行脚本。
- **独立安装包**　使用从本版本构建的 x64 MSI。内含 Python 和图形界面，安装到系统目录需要管理员权限。安装后从桌面或开始菜单打开 Freefall。上游 0.2.0 安装包只提供命令行组件。

窗口会自动启动任务引擎。右上角可切换简体中文和 English，程序会记住语言偏好。切换时保留已填写的配置和任务草稿。

## 连接模型

1. 首次使用可以先选「离线演示」，点击「运行演示」。程序在本机读取屏幕并模拟操作，无需密钥。
2. 选择模型协议，填写可信的请求地址和 API 密钥。密钥只填在专用输入框里。地址必须使用 HTTPS，本机回环地址也可以使用 HTTP。
3. 点击「获取模型」，选择支持图片输入和流式文本输出的模型。输入部分名称再展开下拉框可以筛选。服务没有列表接口时，直接手动填写模型 ID。
4. 点击「测试连接」。选好模型后会发送一条简短的文本请求，可能产生少量费用。模型为空时只检查列表接口。这两步都不会读取屏幕。文本测试通过后，仍需确认模型支持图片输入。
5. 输入任务，点击「预览任务」。核对弹窗中的主机和模型，隐藏敏感信息后再确认。预览会发送任务和当前显示器的完整截图，鼠标和键盘不会执行模型指令。
6. 需要执行时，勾选「允许实际操作」，再点击「确认执行」。每次运行结束都会重置为预览。在一秒内连按两次 Esc 可停止任务。管理员窗口处于前台时，普通权限程序可能收不到快捷键。

## 请求地址

| 模型协议 | 基础地址示例 | 程序自动追加的请求路径 |
|---|---|---|
| OpenAI 兼容 · Chat Completions | `https://api.openai.com/v1` | `/chat/completions` |
| OpenAI · Responses | `https://api.openai.com/v1` | `/responses` |
| Claude · Messages | `https://api.anthropic.com/v1` | `/messages` |
| Gemini · GenerateContent | `https://generativelanguage.googleapis.com/v1beta` | `/models/{id}:streamGenerateContent?alt=sse` |
| DeepSeek、OpenRouter、Ollama、LM Studio | 使用预设或兼容网关地址 | `/chat/completions` |

第三方网关按服务商说明填写完整的基础路径，保留版本号和路径前缀。模型列表使用基础地址后的 `/models`。更改地址会清空当前输入的密钥和模型列表，避免把旧密钥发往新地址。

## 本地数据与排错

- 「保存配置」使用当前 Windows 账户的 DPAPI 加密本协议的地址、模型和手填密钥，保存到 `%LOCALAPPDATA%\Freefall\connections.dpapi`。下次打开会载入最近保存的配置。「忘记」删除当前协议保存的配置。未主动保存的密钥只在本次打开期间使用。
- 「打开日志文件夹」对应 `%LOCALAPPDATA%\Freefall\runs`。任务历史默认在用户目录的 `.freefall\tasks.sqlite` 中。日志和历史可能包含任务、输入文字和模型输出，请勿公开上传。
- `401` 或 `403` 通常需要核对密钥和访问权限。`404` 时检查协议、路径前缀、版本号和模型名称。仅列表请求失败时，可手填模型 ID 测试。
- 源码安装失败时，在根目录运行 `.\Start-Freefall.cmd -Repair -SetupOnly` 查看错误。使用 `-NoShortcuts` 可以跳过创建快捷方式。

打包、命令行客户端和离线测试见 [Windows 开发说明](README.md)。
