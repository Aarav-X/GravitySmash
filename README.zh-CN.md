# Freefall 简体中文版（社区汉化分支）

> Freefall 是一个开源的 macOS 语音 + 屏幕桌面智能体（OpenAI Skydive 的开源替代）：你说话或输入任务，它看着屏幕、移动鼠标、点击并打字，把事做完。
> 本分支在原版基础上做了三处面向中文用户的改动，便于直接使用和提交上游。

## 相比原版的改动

1. **简体中文界面（zh-Hans）**
   - 新增 `app/Resources/zh-Hans.lproj/Localizable.strings` 与 `InfoPlist.strings`，覆盖设置、新手引导、弹出面板、历史、菜单、权限提示等主要界面文案，以及模式名称等程序中拼出的字符串。
   - 界面语言**跟随系统**：系统首选语言为简体中文时自动显示中文；英文系统仍显示英文。想强制中文可执行：
     ```bash
     defaults write ai.freefall.app AppleLanguages -array zh-Hans
     ```
   - `app/scripts/bundle.sh` 会在打包 `Freefall.app` 时自动拷贝 `*.lproj` 资源。
2. **去掉 macOS 钥匙串，改用本机密钥文件**
   - API 密钥改存到 `~/.config/freefall/app-keys.json`（目录权限 `0700`，文件权限 `0600`，仅当前用户可读写），以原子写入方式更新，**不再调用 Security / Keychain**。
   - 应用仍只把所选模型的密钥作为子进程环境变量交给它自己启动的大脑（brain），不经过网络、不写入日志；界面里也不再回显密钥。
   - `freefall doctor` 改为读取该文件判断密钥是否存在；仍只检查名称，不读取或打印密钥值。
   - 测试可用 `FREEFALL_KEY_STORE_PATH` 指向临时文件，不碰真实密钥。
3. **默认使用 DeepSeek 直连**
   - 默认服务商改为 **DeepSeek**（模型 `deepseek-flash`），新手引导、设置页的模型选择与密钥输入框都以 DeepSeek 为首选；在引导页「手动配置」里直接粘贴 DeepSeek API Key 即可使用。
   - 只配置 DeepSeek 密钥时，语音转写自动回退到 `deepseek:asr`，无需再单独准备 OpenAI 密钥。
   - 其他服务商（OpenAI、Anthropic、Gemini、OpenRouter、Ollama 等）保持支持，随时可切换。

## 快速开始

```bash
# 1) 构建大脑（Python）+ macOS 应用
make app

# 2) 打开应用
open app/build/Freefall.app
```

首次打开后：
1. 在「选择你的 AI 代理」页展开 **手动配置**，服务商选 **DeepSeek**；
2. 将 DeepSeek API Key 粘贴进输入框，点击 **验证并保存**（会先发一次免费校验请求）；
3. 授予屏幕录制 / 辅助功能 / 麦克风权限，按引导完成即可开始用中文对它说话。

命令行直接调试（无需钥匙串，使用环境变量或本机密钥文件）：

```bash
export DEEPSEEK_API_KEY=sk-...        # 或由应用写入 ~/.config/freefall/app-keys.json
.venv/bin/python -m freefall.cli doctor
.venv/bin/python -m freefall.cli run --provider deepseek:deepseek-flash --text "帮我总结屏幕上的内容"
```

## 中文语音提示

如果语音识别不理想，可在 `~/.config/freefall/config.toml` 顶层写上：

```toml
stt_language = "zh"
```

并重启大脑/应用。语音转文字默认走 OpenAI 或 DeepSeek 的云端接口；如需完全离线，可在 设置 > 语音 里选择 Whisper 本机模型（`whisper:small` / `whisper:turbo`，Parakeet 与 Canary 不支持中文）。

## 密钥文件的取舍（请知悉）

- 去掉钥匙串是为了避免系统钥匙串弹窗/授权困扰，直接粘贴即可用；代价是密钥以**明文 JSON** 存放在本机用户目录（权限 0600）。
- 请确保你的 macOS 账户本身安全，不要把 `~/.config/freefall/app-keys.json` 提交到版本库或同步到不受信任的云盘；不需要时可随时删除该文件。
- 如果更看重系统级加密存储，仍可使用原版的 Keychain 方案，或只使用环境变量而不落盘。

## 许可

与原项目一致，MIT License。
