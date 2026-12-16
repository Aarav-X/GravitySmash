<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/freefall-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/freefall-logo-light.png">
    <img src="assets/freefall-logo-light.png" alt="Freefall" width="320">
  </picture>
</h1>

<p align="center">
  <a href="https://github.com/walidboulanouar/freefall/actions/workflows/ci.yml"><img src="https://github.com/walidboulanouar/freefall/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/macOS-14%2B-black?logo=apple" alt="macOS 14 或更高版本">
</p>

<p align="center">
  <a href="README.md">English</a> · <b>简体中文</b>
</p>

<p align="center"><b>OpenAI Skydive 的开源替代品。动口，它就动手。</b></p>

<p align="center">
  <img src="assets/freefall-hook-talk-small.gif" alt="Freefall 运行演示：说出你的需求，Freefall 伴侣会飞到屏幕对应位置并替你操作。" width="420">
</p>

Freefall 是一款面向 macOS 的语音与屏幕智能体，支持任意模型：OpenAI、Anthropic、Google Gemini、OpenRouter，或运行在你本机的模型。它持续流式传输你的屏幕画面和语音，在你还在说话时就开始行动，并将快速判断交给轻量决策模型处理，让大模型专注于规划。

## 安装

需要 macOS 14 或更高版本。Windows 和 Linux 目前处于预览阶段：Windows MSI 安装包（暂未签名）和 Linux AppImage 可在 [Releases 页面](https://github.com/walidboulanouar/freefall/releases) 获取。

<p>
  <a href="https://github.com/walidboulanouar/freefall/releases/latest/download/Freefall-macOS.dmg"><img src="https://img.shields.io/badge/Download-Freefall%20for%20macOS-black?style=for-the-badge&logo=apple" alt="下载 Freefall for macOS (DMG)"></a>
</p>

在终端中一行命令安装（安装前自动校验 SHA-256，无需 sudo）：

```bash
curl -fsSL https://walidboulanouar.github.io/freefall/install.sh | sh
```

目前尚未上架 Homebrew，请使用上方的一键安装脚本或 DMG 安装包。

从源码构建（需要 Command Line Tools：`xcode-select --install`，无需安装完整 Xcode；以及 Python 3.11+ 或 [uv](https://docs.astral.sh/uv/)）：

```bash
git clone https://github.com/walidboulanouar/freefall && cd freefall
make app                      # 一条命令在 .venv 中安装 Python 大脑并构建 Freefall.app
open app/build/Freefall.app
```

**首次打开 DMG。** Freefall 目前尚未通过 Apple Developer ID 签名，因此 macOS 会拦截首次启动：

1. 将 Freefall 拖入“应用程序”文件夹并尝试打开一次，macOS 会提示无法验证开发者。
2. 打开“系统设置 > 隐私与安全性”，点击 **仍要打开**（在 macOS 14 上也可以右键点击应用并选择 **打开**）。

只需操作一次即可。一键安装脚本会先对照发布页的 `SHA256SUMS` 校验下载文件，校验通过后自动移除 Freefall.app 的隔离标记，无需上述步骤。

应用会自动启动内置大脑。首次引导会请求所需权限，让你选择模型并粘贴 API 密钥（安全保存在你的登录钥匙串中），清楚说明会向谁发送什么数据（见[哪些数据会离开你的电脑](#哪些数据会离开你的电脑)），然后运行一次 **演练模式（Dry-run）**：Freefall 会在你的真实屏幕上规划步骤并展示将要操作的位置，但不会真正点击。还没有密钥？选择 **演示模式（Demo）**，这是一个无需密钥、无需网络的预设脚本模型。

在命令行中体验同样的演示：运行 `freefall run --provider fake:demo --decider local --text hi`。如果演示默认点击的位置超出截图范围，它会自动改点屏幕中心。

仅使用终端（不启动桌面应用）：

```bash
make demo                     # 预设脚本演练，无需密钥
make doctor                   # 用清晰易懂的语言检查缺失项及修复方法
```

若要检测服务商接口是否可用，可运行 `freefall doctor --ping`。这会向每个已配置密钥的支持服务商发送一条简短文本请求，可能会产生少量费用。对于匹配的文本服务商，它会使用你配置的模型，其余使用默认模型。若只想测试单个模型，请使用 `freefall doctor --ping --ping-spec gemini:YOUR_MODEL_ID`。若在 20 个 token 内未返回文本，则会判定为无法确认并显示为失败项。

## 工作原理

<p align="center">
  <img src="assets/freefall-feature-how-it-works.png" alt="Freefall 工作原理：屏幕流和语音流输入给逐行输出命令的规划模型，快速决策模型负责即时判断，每条命令经过安全闸门后交由 Mac 上的执行器执行，新画面持续回流。连按两次 Esc 停止一切；触碰鼠标或键盘会立即暂停。">
</p>

```mermaid
flowchart LR
    S[屏幕流<br/>仅在变化时发送、带时间戳] --> P
    V[语音流<br/>实时分段转写] --> D
    D{决策模型<br/>在对我说？完成了？有风险？} --> P
    P[规划模型<br/>每行一条命令] -->|写完一行即下发| G
    D --> G
    G[安全闸门<br/>规则、风险评估与确认] --> E[执行器<br/>鼠标与键盘]
    E --> M[你的 Mac]
    M -->|最新画面| S
    U[你：连按两次 Esc、<br/>移动鼠标或按键] -.->|停止或暂停| E
```

## 核心特性

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/freefall-readme-hero-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/freefall-readme-hero-light.png">
    <img src="assets/freefall-readme-hero-light.png" alt="动口，它就动手。语音指令“Find Jev in Directory”，Freefall 光标移动到 Mac 通讯录应用的搜索栏。">
  </picture>
</p>

- **原生 macOS 应用。** 菜单栏应用，支持按住说话（按住语音快捷键，默认 ⌃Space）、实时显示操作位置的屏幕伴侣，以及四种模式：演练（Dry-run）、后台（Background，在目标应用内部操作而不移动你的光标）、接管（Drive）和指引（Guide，只讲解、指示和标注，绝不代点）。见 [macOS 应用](#macos-应用)。
- **多语言界面（支持中文与英文）。** macOS 应用、Python 大脑 / CLI 以及 Windows / Linux 客户端均原生支持界面多语言，默认自动跟随系统语言，也可随时切换：在 macOS 应用中通过 **设置 > 通用 > 界面语言** 实时切换；在 CLI / 客户端中通过 `--lang zh-CN`、`FREEFALL_UI_LANGUAGE=zh-CN` 或 `config.toml` 中的 `ui_language = "zh-CN"` 指定。新增语言方法见 [I18N.md](I18N.md)。
- **语音播报回复（默认关闭）。** 回复默认以文字显示在屏幕上。在“设置 > 语音”中开启“朗读回复”后，每条回复都会在抵达时立即在你的 Mac 上本地朗读（无需密钥和网络），也可选择 OpenAI 语音。按下语音快捷键（默认 ⌃Space）或 Esc 即可立刻打断播报。
- **任意模型。** 用一个 `vendor:model` 字符串即可切换规划模型：OpenAI、Anthropic、Gemini、OpenRouter、Ollama、LM Studio、vLLM 或任意 OpenAI 兼容服务；也可以直接通过已登录的 Codex CLI 使用你的 ChatGPT 订阅计划，无需 API 密钥。不依赖任何厂商 SDK，所有适配器均为轻量 HTTP 客户端。
- **持续屏幕流。** 基于 ScreenCaptureKit 捕获屏幕，仅发送发生变化的帧，自动缩放并附带时间戳。完整支持 Retina 与多显示器，可通过 `--exclude-app <bundle id>` 从捕获画面中隐藏指定应用。
- **实时语音输入。** 支持实时麦克风或 WAV 音频文件。说话过程中即开始分析分段转写文本，意图完整时立刻执行。
- **语音保留在你的 Mac 上。** `--stt whisper-local`（应用中为“设置 > 语音 > 语音保留在这台 Mac 上”）通过本机 127.0.0.1 上的本地 Whisper 服务转写语音，拒绝外部主机、重定向和代理。见[语音保留在你的 Mac 上](#语音保留在你的-mac-上)。
- **说你的母语。** `--stt-language zh`（或 `es`、`fr`、`de`、`pt-BR`、`ar`、`hi`、`ja`、`ko`、`ru` 等）会同时传给语音转文字和规划模型，让模型理解你的语言；底层执行命令保持统一格式。
- **本地即时命令，无需模型。** 支持英文、中文及部分西班牙语高频短指令，如“向下滚动 / scroll down”、“下一个标签页 / next tab”、“放大 / zoom in”、“刷新”、“新建标签页”、“双击 / click”、“再来一次 / again”等，约 1 毫秒内在本地直接完成，无需调用模型和密钥，并同样经过安全闸门与模式约束。其他请求才会发送给模型。见[命令语法](#命令语法)。
- **命令边生成边执行。** 规划模型每行输出一条命令（`click`、`type`、`press`、`drag`、`scroll` 等），每一行写完的瞬间就会执行。
- **快速决策模型。** 有界判断问题（这句话是对我说的吗、这一步完成了吗、这个操作有风险吗、计划是否过期）交给专用决策后端：OpenAI Decisions、任意服务商的结构化输出、TypeSafe，或离线启发式规则。
- **实时多模态与 Computer-Use 模型。** 支持 OpenAI Realtime、Gemini Live 以及 Gemini Computer Use。
- **Live 模式（预览）。** 常驻语音与屏幕会话：单个实时模型一边听你说话、一边观察屏幕，并通过工具调用边听边做。见 [Live 模式（预览）](#live-模式预览)。
- **六段计时日志。** 每次操作都会将观察、传输、推理、下发、应用响应和反馈耗时记录到本地 JSONL 文件。`freefall replay` 可打印耗时表；`freefall bench` 用于测试采集与服务商延迟。
- **MCP 服务器。** `freefall mcp` 允许其他智能体（Claude Code、Codex、Cursor）观察屏幕、启动任务并通过同一套安全闸门发送命令。见[在其他 Agent 中使用（MCP）](#在其他-agent-中使用mcp)。
- **大脑服务。** `freefall serve` 在本地 WebSocket 上运行规划器、决策模型、安全闸门和任务列表，macOS 应用将画面与音频流式传输给它。
- **不打扰你的工作。** 应用默认运行在后台模式，只在发送消息、删除、支付或输入密码前询问确认。连按两次 Esc 停止一切。命令行默认处于演练模式，只有传入 `--live` 且确认后才会真正操作。见[安全机制](#安全机制)。

## 命令行使用

运行 `make app`（或仅安装大脑：`make brain-only`）会在 `.venv` 中安装 `freefall` 命令。也可以手动安装：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"            # 如需麦克风语音支持，追加 ,voice：".[dev,voice]"
```

**界面语言设置。** CLI 默认根据系统环境自动选择中文或英文界面，也可以通过以下方式显式指定（优先级从高到低）：

```bash
freefall --lang zh-CN doctor                      # 单次命令指定简体中文
export FREEFALL_UI_LANGUAGE=zh-CN                 # 环境变量（也支持 FREEFALL_LANG）
# 或在 ~/.config/freefall/config.toml 中设置：
# ui_language = "zh-CN"                           # 可选："auto"、"en"、"zh-CN"
```

先为运行命令的终端授予“屏幕录制”“辅助功能”和“输入监控”权限，再检查环境。`doctor` 会展示权限状态、检测到的 API 密钥（仅显示变量名，绝不打印值）、所选模型及其密钥是否就绪，并用清晰的语言列出修复步骤及对应的系统设置页面：

```bash
freefall doctor
```

在你的真实屏幕上进行演练（Dry-run）：仅打印规划出的命令和对应的系统事件，不注入任何输入：

```bash
export OPENROUTER_API_KEY=...       # 以及用于决策模型的 OPENAI_API_KEY
freefall run --dry-run --text "在浏览器中搜索 Jev" \
  --provider openrouter:anthropic/claude-haiku-5.5 --decider openai:gpt-6-luna
```

确认演练无误后，再开启实操模式（`--live`）。Freefall 会先要求你确认。1 秒内 **连按两次 Esc** 停止一切；触碰鼠标或键盘会立即暂停智能体。

```bash
freefall run --live --text "在浏览器中搜索 Jev" \
  --provider openrouter:anthropic/claude-haiku-5.5 --decider openai:gpt-6-luna
```

使用语音代替打字：

```bash
freefall run --voice --provider gemini:gemini-3.1-flash-lite           # 麦克风实时收音
freefall run --voice-file hello.wav --provider gemini:gemini-3.1-flash-lite
freefall run --voice-file hello.wav --stt whisper-local --stt-language zh   # 语音留在本地 Mac（见下文）
freefall replay runs/                                                  # 查看最近一次运行的耗时统计表
```

### 语音保留在你的 Mac 上

`--stt whisper-local`（应用中位于“设置 > 语音 > 语音保留在这台 Mac 上”）通过运行在本机 Mac 的 Whisper 服务完成语音转文字。Freefall 只会向本机回环地址（127.0.0.1 或 ::1）发送音频，绝不跟随重定向，忽略代理设置，也不发送任何密钥。启用本选项时不允许开启 Live 模式（因为 Live 会将麦克风实时流式传给云端模型）。你的文字请求内容仍会发往所选规划模型。Freefall 不内置该服务，只需一次性自行编译启动（已基于 whisper.cpp v1.9.5 测试，commit `d1be6fde11ac6e0407606b4e42fe72d34add8037`）：

```bash
git clone --depth 1 --branch v1.9.5 https://github.com/ggml-org/whisper.cpp
cmake -S whisper.cpp -B whisper.cpp/build -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_SERVER=ON -DWHISPER_SDL2=OFF -DWHISPER_CURL=OFF
cmake --build whisper.cpp/build -j 8 --target whisper-server
curl -L --fail -o whisper.cpp/models/ggml-base.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-base.bin
shasum -a 256 whisper.cpp/models/ggml-base.bin   # 60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe
whisper.cpp/build/bin/whisper-server --host 127.0.0.1 --port 8178 \
  --inference-path /v1/audio/transcriptions -l auto -m whisper.cpp/models/ggml-base.bin
freefall doctor --stt whisper-local --stt-language zh   # 检查本地服务是否正常响应
```

中文及其他非英语语音请使用多语言模型（不要选 `.en` 后缀），并加上 `-l auto`（服务默认是英语）。如需自定义端口，设置 `FREEFALL_WHISPER_LOCAL_BASE_URL=http://127.0.0.1:PORT/v1`。`--stt-language` 接受 ISO 639-1 语言代码（`zh`、`es`、`fr`、`de`、`pt-BR`、`ar`、`hi`、`ja`、`ko`、`ru` 等）。

**应用专属备注（Per-app notes）** 是仅在特定应用中生效的指令。仅当该应用是目标应用或位于前台时才会随请求发送，绝不会发送给其他应用，也无法关闭风险确认。最多支持 10 个应用，每个应用最多 5 条备注，保存在 `~/.freefall/app-notes.json`。在应用中位于“设置 > 隐私 > 单个应用备注”，列表使用 macOS 显示的本地化应用名称（如中文系统下的“邮件”）。在配置文件中设置 `app_notes = false` 即可彻底禁用：

```bash
freefall notes add Mail "邮件末尾署名：祝好，小李"
freefall notes                                                         # 列出所有备注
freefall notes remove Mail                                             # 或：freefall notes clear
```

## Live 模式（预览）

Live 模式保持与单个实时多模态模型的长连接：它持续聆听你的语音、实时查看变化的屏幕画面（说话时约每秒 1 帧，空闲时更低），并在你说话的同时通过工具调用执行操作。它与命令行 `--live` 标志不同，后者仅用于关闭演练模式。

- **工具集。** `act` 执行命令、`find` 优先从目标应用的辅助功能树解析元素并回退到视觉定位模型、`check` 询问决策模型某步骤是否完成、`say` 在气泡中展示文字、`task` 将较长的多步骤任务交给常规规划器。
- **同样的安全保障。** 所有操作都经过与 Freefall 其余部分相同的安全闸门：发送、删除、支付与凭据输入需确认，遵守演练 / 后台 / 接管模式约束，以及连按两次 Esc 急停。原始坐标仅在 `find` 返回结果附近才会被接受。
- **隐私保护。** 开启 Live 时会将你的语音和整个屏幕持续流式发送给 Live 模型。在隐私模式下仅采集并读取你选定的单个应用：辅助功能仅查询该应用，其窗口以外的区域会被涂黑遮挡。无论哪种模式，都绝不读取密码输入框的值。
- **服务商。** 在 `freefall.toml` 中通过 `live_provider` 配置：`gemini-live:<model>`（默认）或 `openai-realtime:<model>`。`qwen:<model>`（Qwen Omni 实时模型）为实验性且未经充分测试：仅命令行可用，桌面应用不提供。`fake:fixture` 用于离线测试。

在应用弹出面板中点击 **Live** 开启，或在无头客户端中运行 `app/build/freefall-client connect --target-app FixtureApp --mode background --live`。`freefall bench live` 可在 `FixtureApp` 上对比 Live 模式与常规规划循环的运行次数、成功率、中位数和 p95 延迟，并将首次操作拆分为采集到模型响应、模型响应到输入下发、下发到结果返回三段耗时。加上 `--clients headless,overlay` 可同时测试带伴侣浮层的表现，所有结果都会写入 `results.json`。

Live 模式目前仍处于预览阶段，真实模型效果仍在评估中，OpenAI Realtime 后端尚未在真实线上 API 上完成验证。

## macOS 应用

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/freefall-app-popover-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/freefall-app-popover-light.png">
    <img src="assets/freefall-app-popover-light.png" alt="Freefall 菜单栏弹窗：输入框与 Control-Space 提示、演练/后台/接管模式切换，以及正在进行的任务步骤与停止按钮。" width="360">
  </picture>
  <img src="assets/freefall-app-onboarding-light.png" alt="Freefall 首次引导第 4/6 步：选择模型、输入模型名称、粘贴密钥到钥匙串，以及使用演示模型的入口。" width="440">
</p>

Freefall for Mac 是位于 `app/` 目录的原生菜单栏应用（Swift，支持 macOS 14 或更高版本）。它负责屏幕采集、将画面与语音流式发送给 Freefall 大脑并执行返回的命令。只需 Command Line Tools 即可构建，无需安装 Xcode。

```bash
make app                             # .venv 大脑 + app/build/Freefall.app（临时签名）
make app-debug                       # 更快的调试构建
```

每次临时签名（ad-hoc）构建都会生成新签名，而 macOS 会将屏幕录制、辅助功能、输入监控和麦克风权限与签名绑定，因此重新编译后原有权限会静默失效（系统设置里仍显示为勾选状态，但对应的是旧版本）。如果你经常从源码重新构建，请改用 `make app-stable`：首次运行时会在独立钥匙串中创建本地自签名证书（`app/scripts/local-identity.sh`），后续构建都使用同一证书签名，权限只需授予一次即可持久保留。从临时签名切换到 `make app-stable` 后需要最后重新授权一次。

**切换应用界面语言。** 应用默认自动跟随 macOS 系统语言（简体中文系统会自动显示中文界面）。你也可以随时在菜单栏打开 **设置 > 通用 > 界面语言**，在 **跟随系统**、**English** 和 **简体中文** 之间实时切换，无需重启应用。

当默认大脑地址（`ws://127.0.0.1:8765/v1/session`）没有响应时，应用会自动用当前仓库的 `.venv`（或 `uv run`）和你选择的模型启动大脑，并在退出应用时将其停止。你在引导或设置中粘贴的密钥会存储在登录钥匙串中，仅以环境变量的方式传给该大脑子进程：绝不经由网络传输，也绝不写入文件或日志。保存新密钥或切换模型时会自动重启大脑使其立即生效。大脑日志位于 `~/Library/Logs/Freefall/brain.log`。

如果你想自行启动大脑（更换端口、远程主机或使用自己的环境变量密钥），只需先启动大脑，应用会直接连接；或者在设置中关闭“自动启动大脑”。应用内保存的密钥不会发送给你手动启动的大脑，请先在终端导出环境变量再运行 `freefall serve`：

```bash
freefall serve --provider openrouter:anthropic/claude-haiku-5.5 --decider openai:gpt-6-luna
```

**按住说话：在任意应用中按住 ⌃Space**（Control + 空格），说完松开即可。如果 Mac 配置了多个输入法，默认快捷键会自动调整为 ⌃⇧Space（Control + Shift + 空格），避免与系统切换输入法冲突。你也可以直接在弹出面板中输入文字。当前快捷键会显示在引导最后一页、弹窗输入框下方以及“设置 > 快捷键”中。在还没配置 API 密钥之前，也可以在演练中直接试试“向下滚动”或“scroll down”等本地即时命令。

如果短语音片段容易被转写成错误的语言，请在 `~/.config/freefall/config.toml` 顶层添加 ISO 639-1 语言代码（中文为 `zh`）：

```toml
stt_language = "zh"
```

修改后需重启大脑（若由应用自动启动，退出并重新打开应用即可）。手动启动大脑时也可设置 `FREEFALL_STT_LANGUAGE=zh`。该配置会传递给语音转文字服务（OpenAI、Groq、兼容服务、whisper-local 或 Gemini）并告知规划模型你的语言；Live 模式会自动识别语言。留空或不设置则保持自动检测。

本地设备端 Canary 模型会在英语（`en`）、法语（`fr`）、德语（`de`）和西班牙语（`es`）下使用该配置；设为 `auto` 或其他语言时保持其默认偏好。本地 Parakeet 和 Whisper 始终自动检测语言。

**系统权限。** 首次引导会逐步说明每一项权限，并直接打开对应的系统设置页面。

| 权限 | 用途 |
|---|---|
| 屏幕录制 | 为模型采集屏幕画面 |
| 辅助功能 | 点击按钮、聚焦输入框与输入文本；下发输入事件；检测你是否触碰鼠标或键盘 |
| 麦克风 | 按住说话，仅在按住语音快捷键（默认 ⌃Space）时开启 |
| 输入监控 | 仅当 macOS 拒绝无此权限的只读输入监听时才需要 |

如果屏幕采集无法启动，屏幕浮层会直接说明原因。请在“系统设置 > 隐私与安全性 > 屏幕录制”中勾选 Freefall，授权后退出并重新打开应用（macOS 仅在重新启动后生效）。在隐私模式下，请选择一个目标应用并保持其窗口在当前桌面可见后再重连；隐私模式绝不会退回共享整个屏幕。

**四种工作模式。** 可在菜单栏弹出面板中一键切换。

<p align="center">
  <img src="assets/freefall-feature-modes.png" alt="工作模式示意：演练模式只展示计划不点击；后台模式在目标应用内操作且不移动你的光标；接管模式使用真实鼠标键盘且一碰即停；连按两次 Esc 停止一切。">
</p>

| 模式 | 行为 | 你的鼠标光标 | 当你触碰鼠标或键盘时 |
|---|---|---|---|
| 演练（Dry-run） | 规划操作并将伴侣移到目标位置，不发送任何真实输入 | 不受影响 | 立即停止当前命令 |
| 后台（Background，应用默认） | 通过辅助功能在目标应用内操作（点击、聚焦、填文本），或仅向该应用发送事件；你可以继续在前台使用其他应用 | 绝不移动 | 互不干扰：你可以继续在其他应用中工作 |
| 接管（Drive） | 像真人一样使用真实鼠标和键盘。需先在“设置”中开启“允许接管模式” | 会移动 | 你立刻接管：当前命令停止，所有按住的按键与鼠标键都会释放 |
| 指引（Guide） | 回答“怎么做……？”，将伴侣飞到对应位置并附上标签，还可以画圈、高亮或画箭头。绝不点击或输入：应用在此模式下会拒绝所有执行类命令 | 绝不移动 | 互不干扰：方便你跟着步骤自己操作 |

在接管和演练模式下，模型规划期间移动鼠标或按键也可能中断当前请求。当 Freefall 弹出确认提示时，照常点击确认或取消即可。

在任意模式下，1 秒内 **连按两次 Esc** 都会立即停止一切。需要你确认的敏感操作会显示带有“取消”和“立即执行”按钮的倒计时提示条：

<p align="center">
  <img src="assets/freefall-app-confirm-light.png" alt="确认提示条示例：30 秒后执行点击“搜索”，带有取消和立即执行按钮，伴侣停在搜索按钮上方等待确认。" width="600">
</p>

屏幕伴侣让你一眼看清 Freefall 的当前状态：

<p align="center">
  <img src="assets/freefall-app-states-dark.png" alt="Freefall 伴侣的七种状态：待机跟随光标、聆听随语音波动、思考微光闪烁、执行飞行并留轨迹、暂停呈琥珀色静止、出错轻晃并给出清晰提示、完成落地确认。">
</p>

在后台模式下，Freefall 会在替换文本内容前先确认 `Cmd+A` 确实选中了整个输入框。

后台模式已通过包内内置的测试应用 `FixtureApp` 进行端到端验证：Freefall 在搜索框输入内容并按下 Search，通过辅助功能读回“Results for Jev”，同时前台活跃应用始终未被切换。

面向脚本与 CI 的无头客户端（相同技术栈、无图形界面）：

```bash
app/build/freefall-client doctor           # 检查权限、显示器与键盘布局
app/build/freefall-client connect --brain ws://127.0.0.1:8765 --mode background --target-app FixtureApp
```

Swift 测试全程离线运行（不采集屏幕、不开麦克风、不发送真实输入；仅在 `.venv` 存在时有一项测试会在本地随机端口启动大脑）：

```bash
cd app && ./scripts/test.sh                # 仅安装 Command Line Tools 时请使用此脚本，而非直接运行 `swift test`
```

## 在其他 Agent 中使用（MCP）

`freefall mcp` 通过 stdio 提供 MCP 服务。若需使用 HTTP 模式，请用 `openssl rand -hex 32` 生成随机密钥并设置 `FREEFALL_MCP_TOKEN`，运行 `freefall mcp --http 127.0.0.1:8766`，并在发往 `http://127.0.0.1:8766/mcp` 的每个请求中携带 `Authorization: Bearer <token>`。请在启动服务的环境变量中放入所需的模型 API 密钥。如果客户端找不到 `freefall`，请改用 `command -v freefall` 返回的完整路径。

Claude Code：

```bash
claude mcp add freefall -- freefall mcp
```

Codex（`~/.codex/config.toml`）：

```toml
[mcp_servers.freefall]
command = "freefall"
args = ["mcp"]
```

Cursor（`.cursor/mcp.json`）：

```json
{ "mcpServers": { "freefall": { "command": "freefall", "args": ["mcp"] } } }
```

提供的 MCP 工具：

| 工具 | 功能 |
|---|---|
| `freefall_observe` | 获取最新屏幕画面、标签、模式与任务列表 |
| `freefall_run_task` | 启动任务（`text`、`mode`，可选 `provider` 与 `decider`），返回任务 ID |
| `freefall_task_status`, `freefall_tasks` | 查询单个任务状态或列出所有任务 |
| `freefall_act` | 发送命令文本，经校验与安全闸门后执行 |
| `freefall_decide` | 针对当前画面向决策模型提出结构化问题 |
| `freefall_point` | 将单步鼠标定位（如 `Click the "Apply" button`）交给可选指针通道 |
| `freefall_stop` | 停止规划器并取消待执行命令 |
| `freefall_set_mode` | 空闲时在 `dry-run`、`background`、`drive`、`guide` 间切换 |

同时运行 `freefall serve` 并连接桌面应用后，MCP 服务器会通过同一大脑驱动应用；若未连接应用，则自行截屏并仅以演练模式运行。

## 支持任意模型

| 服务商字符串 | 说明 |
|---|---|
| `openai:<model>` | OpenAI Responses API（流式） |
| `openai-realtime:<model>` | 基于 WebSocket 的 OpenAI Realtime |
| `anthropic:<model>` | Anthropic Messages API（流式） |
| `gemini:<model>` | Google Gemini（流式） |
| `gemini-live:<model>` | Gemini Live API（同时输入音频与画面） |
| `gemini-computer-use:<model>` | Gemini Computer Use，自动转换为标准命令 |
| `openrouter:<model id>` | OpenRouter 上的任意模型，例如 `openrouter:anthropic/claude-haiku-5.5` |
| `deepseek:<model>` | DeepSeek Chat Completions（关闭思考模式、流式输出），例如 `deepseek:deepseek-flash`（`deepseek-v4-pro` 不支持读取图像） |
| `ollama:<model>`, `lmstudio:<model>`, `vllm:<model>`, `openai-compatible:<model>` | 本地或自托管服务 |
| `chatgpt:` 或 `chatgpt:<model>` | 直接使用你的 ChatGPT 订阅计划，无需 API 密钥：通过你已安装并登录的 Codex CLI（`codex login`）以严格受限模式运行（无 shell、无应用、无联网搜索、无 MCP、只读、临时会话），仅开放一个返回命令的工具。应用中位于“设置 > 模型 > 使用我的 ChatGPT 计划” |

决策模型（`--decider`）：`openai:gpt-6-luna`（OpenAI Decisions API）、`structured:<provider string>`（使用上述任意服务商输出 JSON 判断）、`jev`（TypeSafe）、`jev:openrouter:typesafe/jev-1.14`（通过 OpenRouter Decisions API 调用 Jev，复用规划器的 OpenRouter 密钥）、`nemotron`（运行在你自己的 vLLM 或 SGLang 服务上的 NVIDIA Nemotron 3.5 Decision 8B，无需密钥，仅文本模式：不发送截图，安全闸门仍保留离线底线检查，遇到异常或空回复时改为询问确认，不支持 Live 的 `check` 工具和 MCP `decide`；通过 `FREEFALL_NEMOTRON_BASE_URL` 配置，默认 `http://127.0.0.1:8000/v1`）、`local`（离线启发式规则，未设置密钥时默认使用）。

使用 `run --voice` 时，如果语音转文字失败或决策模型无法判断你是否在和 Freefall 说话，它会继续监听；在等待首个请求期间，每种错误仅提示一次，并引导使用 `--stt` 或 `--decider`。

使用 `run --voice-file` 时，决策模型会判断语音是否发给 Freefall。若模型未给出结果，Freefall 会跳过该段语音继续监听。当音频结束且没有被接受的请求时，若发生过转写或决策失败则返回退出码 3，纯静音或背景语音则返回退出码 1。

按住说话的语音转文字后端（`--stt`）：默认为 `openai:gpt-4o-mini-transcribe`，另支持 `deepseek:asr`、`gemini:<model>`，以及下表中的本地离线模型（无需密钥）。当选用 DeepSeek 且未配置 OpenAI 密钥时，`freefall serve` 与应用会自动使用 `deepseek:asr`。

| 模型 | 下载体积 | 说明 |
|---|---|---|
| `parakeet:v3` | 670 MB | 推荐，支持 25 种欧洲语言 |
| `canary:180m-flash` | 580 MB | 支持英语、法语、德语、西班牙语，由 `stt_language` 或系统语言决定 |
| `whisper:small` | 250 MB | 支持 99 种语言（含中文），单词短语识别稍弱 |
| `whisper:turbo` | 1.1 GB | 支持 99 种语言（含中文），在 Intel Mac 上较慢 |

在应用中，可在“设置 > 语音”中直接下载并切换本地语音模型。命令行方式：`freefall speech-model install whisper:small`（或 `parakeet:v3`），然后运行 `freefall serve --stt whisper:small`。语音推理引擎（ONNX Runtime，约 121 MB）已随 Freefall.dmg 打包；源码安装在 Python 3.12 或 3.13 环境下也会自动安装（`make app` 或 `pip install -e '.[local-stt]'`）。运行期间不会再额外安装 Python 包，“设置 > 语音”仅下载模型权重。使用本地模型时，语音完全留在你的 Mac 上且 Live 模式保持关闭。模型从 Hugging Face 下载，固定版本并做 SHA-256 校验，若本地已有 Handy 下载过的副本会自动复用，之后即可完全离线转写。Parakeet 与 Canary 由 NVIDIA 发布（CC BY 4.0），Whisper 由 OpenAI 发布，ONNX 文件由 istupakov 与 onnx-community 提供。

删除已下载的语音模型：`freefall speech-model remove <model>`（如 `freefall speech-model remove whisper:small`）。如果 Windows 提示文件正被占用，请先关闭正在使用该模型的程序后重试。模型目录移除后会输出 `missing`。

API 密钥在调用时从环境变量读取（`OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`GEMINI_API_KEY`、`OPENROUTER_API_KEY`、`DEEPSEEK_API_KEY` 等），绝不写入磁盘。可通过 `--key-env anthropic=MY_CLAUDE_KEY` 指定自定义变量名。参见 `.env.example`。

指针定位通道（可选）：设置 `FREEFALL_POINTER=dexter` 与 `FREEFALL_DEXTER_URL=ws://host:port/ws` 指向运行中的 Dexter-1 服务后，规划器可以输出 `point "Click the \"Apply\" button"`，由专用小模型定位目标，返回的点击、滚动与拖拽仍会经过同一安全闸门与模式控制，且只接收当前目标应用的画面。在 M1 Pro（MLX）上单步约 0.95 秒，4090 级 GPU 约 0.13 秒。`freefall doctor` 会检查连通性。远程部署时请使用 `wss://` 或 SSH 隧道并配置 `DEXTER_SERVER_KEY`（服务端）与 `FREEFALL_DEXTER_KEY`（Freefall）；连向非本机主机的明文 `ws://` 默认被拒绝，除非显式设置 `FREEFALL_DEXTER_ALLOW_CLEARTEXT=1`。

## 为什么响应很快

- **持续屏幕流，而非逐轮截屏。** 屏幕一有变化就会流式送入，规划模型始终能看到最新画面，无需等待截屏往返。
- **逐行流式下发命令。** 模型刚写完第一行点击，执行器就已经开始动作，不必等整段回复生成完毕。
- **轻量决策模型处理快速判断。** 是/否和多选判断交给专用决策模型。单次截图下，5 项结构化判断在 OpenAI Decisions API 上耗时 736 ms，而 Responses API 仅到首个文本就需要 2,619 ms（单次实测，非正式基准）。
- **风险评估与流式输出重叠。** 每行命令一到达就立即评估风险，安全检查无需等待整段输出完成。

从语音结束到首帧反馈、首次动作与首次回复的离线实测数据见 [BENCHMARKS.md](BENCHMARKS.md)。该基准不依赖模型或网络（`make bench-speed`），页面内容直接由仓库中提交的原始数据渲染。

## 横向对比

<p align="center">
  <img src="assets/freefall-feature-compare.png" alt="Freefall 与同类产品在开源协议、模型选择、平台支持与价格上的对比：Freefall 采用 MIT 开源、支持任意模型、原生支持 macOS、仅按你自己的模型用量付费。">
</p>

| | Freefall | OpenAI Skydive | HeyClicky |
|---|---|---|---|
| 开源 | 是，MIT 协议 | 否 | 否（仅存在旧版 MIT 快照） |
| 模型 | 任意：OpenAI、Anthropic、Gemini、OpenRouter、本地模型 | 仅限 OpenAI | 由厂商指定 |
| 平台 | macOS；Windows 与 Linux 预览中 | macOS | macOS 与 Windows |
| 价格 | 免费，只需支付你自己的模型费用 | ChatGPT Pro，每月 $100 起 | 免费档，以及 $20 / $100 套餐 |

竞品信息截至 2026 年 12 月。

## 命令语法

```
move X Y            click X Y [left|right|middle] [xN]     double X Y
drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
press KEY[+KEY]     hold KEY | release KEY                  wait MS
hold mouse [left|right|middle] | release mouse
inspect X Y W H     say "short spoken reply"                done "summary"
task add "..." | task activate ID | task done ID | note "..."
point "Click the \"Apply\" button"   (指针通道，配置后可用)
press #N            type #N "text"      focus #N             (辅助功能元素 N)
open "Safari"       open "Downloads"                        (打开应用或文件夹)
open "https://example.com"   open "mailto:hello@example.com"  (Mac 应用、网页或邮件草稿)
point X Y ["label"] | point #N ["label"]                     (指引模式：只展示，不操作)
circle X Y R        arrow X1 Y1 X2 Y2   highlight X Y W H    clear   (屏幕浮层标注)
```

**本地即时命令。** 以下指令会跳过模型调用：大脑优先在本地匹配，并直接将对应命令送入相同的安全闸门与模式中执行。

| 说出或输入（支持中文 / 英文） | 执行效果 |
|---|---|
| 向下滚动 / 向上滚动 / 向下滚动3格 / 往下滚一点 / `scroll up` / `scroll down [N]` | 在光标位置（按住说话时）或屏幕中心执行 `scroll` |
| 下一页 / 上一页 / 向下翻页 / 向上翻半页 / 往下翻两页 / `page down` / `scroll down a page` | 按画面高度的 85% 翻页滚动 |
| 下一个标签页 / 上一个标签页 / `next tab` / `previous tab` | `press control+tab`、`press control+shift+tab` |
| 放大 / 缩小 / 放大页面 / `zoom in` / `zoom out` | `press cmd+=`、`press cmd+-`（Windows / Linux 为 `ctrl`） |
| 查找 / 后退 / 前进 / 刷新 / 新建标签页 / 撤销（及对应英文与西班牙语） | 在浏览器中映射为 `cmd+f`、`cmd+[`、`cmd+]`、`cmd+r`、`cmd+t`；`撤销` 为全局 `cmd+z`（非 macOS 自动适配快捷键） |
| `press cmd+t`, `press return` | `press ...` |
| 点击 / 双击 / 右键 / `click` / `double click` / `right click` | 松开语音快捷键（默认 ⌃Space）时在光标位置点击 |
| `type hello`, `type "see you at 5, ok"` | `type "..."`（像任务的句子加引号即可原样输入） |
| `open Safari`, `open the Downloads folder` | `open "..."`：后台模式静默打开不抢焦点，接管模式切到前台，演练模式仅校验名称 |
| `open example.com`, `open github.com/trending` | Mac 应用自动补全 `https://` 并在默认浏览器打开；隐私模式下需先共享该浏览器 |
| `open mailto:hello@example.com?subject=Hello%20there` | 在默认邮件应用中新建草稿（仅支持 `subject` 和 `body`；隐私模式拒绝邮件草稿） |
| 再来一次 / 继续滚动 / 再多一点 / 再翻一页 / `again` / `a little more` | 在 15 秒内重复上一次滚动（“再多一点”滚动一半距离） |

坐标以截图像素为单位，执行器会自动映射到屏幕逻辑坐标。当应用限定为单个目标应用时，每轮还会列出该应用的辅助功能元素 `#N`，模型可直接按编号操作而无需猜测坐标；应用在真正执行前会再次核对元素，若元素已变化则拒绝执行。

对于使用 0–1000 网格的模型，指引模式会将画笔或荧光笔轨迹的每个点缩放到截图尺寸，并将方框、高亮、椭圆和橡皮擦范围裁剪到画面内；如果直线或箭头的起点与终点重合，指引模式会拒绝绘制。

## 哪些数据会离开你的电脑

Freefall 运行时与其他屏幕智能体一样，会将你的屏幕画面流式发送给你选定的模型。首次运行前，应用会在发送任何画面之前明确提示：“Freefall 在运行时会将你的屏幕、语音和当前使用应用的文本发送给 <provider>。”你只需确认一次。连接后，菜单栏会持续提示数据流向：执行时显示“屏幕 → OpenAI”，空闲时显示“仅在提问时共享给 OpenAI”，经路由中转时显示“OpenRouter（Google 模型）”。

| 数据类型 | 整个屏幕（默认） | 隐私模式（仅单个应用） |
|---|---|---|
| 屏幕画面 | 当前显示器上的所有窗口 | 仅该应用的窗口，其余区域涂黑 |
| 语音 | 按住语音快捷键（默认 ⌃Space）时，或开启 Live 模式期间 | 相同 |
| 辅助功能文本 | 正在操作的应用；绝不含密码框 | 仅限该应用；绝不含密码框 |

| 接收方 | 内容 | 频率 |
|---|---|---|
| 你选择的模型（OpenRouter、OpenAI、Anthropic、Google、DeepSeek） | 最新画面、任务、辅助功能文本、当前应用的备注 | 每轮规划一次 |
| Live 模型（默认 Google，或 OpenAI） | 语音与屏幕画面 | Live 开启期间：说话时约每秒 1 帧 |
| DeepSeek（若选为模型、未保存 OpenAI 密钥且未选择本机语音模型） | 按住说话的音频 | 每次按住说话 |
| OpenAI（若已保存其密钥） | 按住说话的音频（未选本机语音模型时）；用于安全检查的操作与画面 | 每次按住说话；每次点击或输入文本 |

使用本地模型可将全部数据保留在你的 Mac 上。在“设置 > 隐私”中可随时切换“整个屏幕”与“隐私模式”。

## 安全机制

Freefall 替你操作但不越权，你随时拥有最高控制权：

- **应用默认运行在后台模式。** 它在目标应用内完成操作，你的光标原地不动。演练模式（仅规划不执行）和接管模式（使用真实鼠标键盘，需在设置中主动开启）均可一键切换。命令行默认保持演练模式，除非传入 `--live` 并再次确认。
- **只在不可撤销的操作前询问。** 发送消息或邮件、删除内容、下单与支付、输入账号密码前会先请求确认；其余常规操作直接执行。可在“设置 > 安全”中关闭确认提示。
- **连按两次 Esc 停止一切。** 1 秒内连按两次 Esc，所有按住的按键会立刻释放。如果 `--live` 无法注册全局急停监听，它会直接拒绝启动。
- **你的操作永远优先。** 在命令行以及应用的接管、演练模式下，只要你移动鼠标或敲击键盘，智能体就会立刻停止。后台模式下你可以在其他应用照常工作，连按两次 Esc 依然随时急停。使用手柄、头部指针或其他辅助指针设备时，可在“设置 > 安全 > 指针容差”中选择“辅助设备”，轻微漂移不会误触发接管，但刻意移动、点击或按键依然会立刻生效。
- **绝不触碰密码。** 密码框与安全输入框的值永远不会被读取或发送。
- **零遥测。** 耗时日志只保存在本机 `runs/` 目录下。画面只发往你选择的模型服务商；若不希望离开本机，请使用本地模型。
- **MCP 仅限本机访问。** HTTP 模式绑定在 `127.0.0.1` 且强制校验 Bearer Token。持有该 Token 的客户端可以访问同一大脑并查看屏幕画面，请仅分享给受信任的客户端。

安全漏洞请私下报告，详见 [SECURITY.md](SECURITY.md)。

## 常见问题

**必须要有 API 密钥吗？** 试用不需要：演示模式（Demo）基于内置脚本离线运行，通过 Ollama 运行本地模型也不需要密钥。日常实际使用时，一个 OpenRouter 密钥即可使用绝大多数模型；OpenAI、Anthropic 与 Gemini 密钥也都可以直连。

**我的密钥存在哪里？** 应用将密钥保存在你的登录钥匙串中，只在启动内置大脑时把当前所需的密钥（规划模型、Live 模型以及语音用的 OpenAI 密钥）以环境变量传给该单个进程。手动启动的大脑和命令行则直接读取你的终端环境变量。密钥绝不写入文件或日志；若服务商报错中回显了密钥，展示或写日志前也会自动脱敏擦除。

**哪些数据会离开我的 Mac？** Freefall 运行期间的整个屏幕（隐私模式下仅单个应用窗口）、按住语音快捷键（默认 ⌃Space）或开启 Live 时的语音，以及当前使用应用的界面文本，仅发送给你选定的服务商。详见[哪些数据会离开你的电脑](#哪些数据会离开你的电脑)。没有任何遥测。若要求数据完全不离开本机，请选择本地模型。

**它会抢我的鼠标吗？** 只有在你在“设置”中明确开启的“接管模式（Drive）”下才会移动真实鼠标。演练模式不发任何输入，后台模式只在目标应用内部操作且不移动光标。任何模式下连按两次 Esc 都能立即停止。

**`freefall models` 里的 `network (cache write failed)` 是什么意思？** 模型列表已经成功拉取到最新数据，但 Freefall 没能把缓存写入磁盘供离线使用。请检查配置中 `data_dir` 下的 `catalog` 目录是否可写，然后使用 `--refresh` 重试。

**需要安装 Xcode 吗？** 不需要。仅安装 Command Line Tools 即可完成全部构建与测试。

**应用提示找不到大脑怎么办？** 在 Freefall 仓库目录中运行一次 `make app`（它会记录大脑路径），然后点击重试。运行 `make doctor` 可以查看其他缺失项及修复建议。

**支持 Windows 或 Linux 吗？** 目前处于预览阶段。Freefall 原生支持 macOS 14 或更高版本，v0.2.0 起在 [Releases 页面](https://github.com/walidboulanouar/freefall/releases) 提供了 Windows 预览版（未签名的 MSI 安装包）和 Linux 预览版（支持 X11 与 Wayland 的 AppImage）。两者都还在持续打磨中，欢迎在真实设备上试用并反馈问题。

## 路线图

- 提供已签名并经公证的 macOS 安装包，无需自行从源码构建。
- MCP 服务器：支持更多工具与远程大脑。
- 支持更多模型服务商与决策后端。
- 公布跨模型的延迟基准测试数据。

## 参与贡献

欢迎提交 Pull Request！所有测试均可离线运行，无需网络与真实输入。请阅读 [CONTRIBUTING.md](CONTRIBUTING.md) 了解开发环境与安全规范，新增界面翻译请参考 [I18N.md](I18N.md)。

```bash
make test                     # 先运行 Python 测试，再运行 Swift 测试（macOS CI 执行相同命令）
```

## 开源协议

MIT，详见 [LICENSE](LICENSE)。

可选的指针定位通道对接 Steelman Labs 的 [Dexter-1 0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B)，其模型与[服务端代码](https://github.com/Steelman-Labs/dexter)采用 Apache 2.0 协议。Freefall 不内置该模型或服务，需由用户自行部署运行。
