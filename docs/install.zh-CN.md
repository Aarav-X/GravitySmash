# Freefall 简体中文安装指南

[English README](../README.md) · [macOS](#macos) · [Windows](#windows) · [Linux](#linux) · [常见问题](#常见问题)

第一次使用 Freefall，建议先用示例画面试一试。这份指南带你从下载安装包走到完成第一次演示，全程无需 API 密钥，也不会在你的应用中实际点击或输入。

## 下载安装包

打开 [Freefall v0.2.0 发布页](https://github.com/walidboulanouar/freefall/releases/tag/v0.2.0)，展开页面底部的 **Assets**，下载与你的系统对应的文件和同一版本的 `SHA256SUMS`，放在同一个文件夹里。安装包已包含本地服务，无需另装 Python。

| 系统 | 下载文件 | 启动方式 |
| --- | --- | --- |
| [macOS 14 或更高版本，Apple 芯片](#macos) | `Freefall-macOS.dmg` | 菜单栏应用 |
| [Windows x64](#windows) | `Freefall-windows-x64.msi` | 命令行预览版 |
| [Linux x86_64](#linux) | `Freefall-linux-x86_64.AppImage` | 命令行预览版 |

本指南按 v0.2.0 编写。使用[其他版本](https://github.com/walidboulanouar/freefall/releases)时，请先看该版本的发布说明。

**如何核对下载文件？** 在存放安装包的文件夹中打开终端，运行下方对应系统的校验命令。用文本编辑器打开 `SHA256SUMS`，找到文件名相同的那一行，核对全部 64 位十六进制字符，忽略大小写。如果有任何一位不同，请停止安装。

## macOS

1. 在「终端」里校验下载的文件。

   ```bash
   shasum -a 256 Freefall-macOS.dmg
   ```

2. 双击磁盘映像，把 **Freefall** 拖进「应用程序」，再从「应用程序」打开它。v0.2.0 尚未使用 Apple 开发者 ID 签名。如果系统提示无法验证开发者，请先确认下载来源和校验结果。只有在信任该版本时，才前往「系统设置 → 隐私与安全性」，找到 Freefall 并选择「仍要打开」。
3. 在首次设置中点击 **Get started**。选择模型时，点击 **Just looking? Use the Demo model**，跳过密钥设置。如果已经选中 **Demo**，直接继续。
4. 阅读共享范围和接收方说明。建议选择 **Private mode: one app**，再选一个没有敏感内容的应用。这个应用的多个窗口都可能出现在共享画面中。按引导检查下表中的权限。
5. 在最后一步点击 **Show me**，观看 Freefall 在示例通讯录中搜索。看到 **Done. Your pointer never moved.** 就完成了演示。点击 **Done**，以后可从屏幕顶部的菜单栏打开 Freefall。

| 权限 | 用途 |
| --- | --- |
| 屏幕录制（Screen Recording） | 获取共享范围内的画面。授权后请完全退出并重新打开 Freefall。 |
| 辅助功能（Accessibility） | 识别和操作界面控件，检测你接管鼠标或键盘的动作。 |
| 麦克风（Microphone） | 接收语音指令。 |
| 输入监控（Input Monitoring） | 仅在系统要求额外权限才能监听停止按键时授予。 |

**注意**　同一页的 **Or try “scroll down” on your screen** 会读取真实画面。首次设置完成后，应用默认的 **Background** 模式可以实际操作其他应用。若只想预览，请先切换到 **Dry-run**。运行中可在一秒内连按两次 `Esc` 停止。

## Windows

在安装包所在的文件夹打开 PowerShell，运行以下命令，核对输出的校验值。

```powershell
(Get-FileHash .\Freefall-windows-x64.msi -Algorithm SHA256).Hash
```

双击 MSI 并按安装向导操作。v0.2.0 的安装包尚未签名，Windows 可能会显示 SmartScreen 提示。如果无法确认来源或校验结果，请停止安装。

安装后打开两个普通的 PowerShell 窗口。第一个窗口运行本地服务（brain），第二个窗口用客户端给它发送任务。以下命令使用默认安装路径。

**窗口 1**　用内置演示模型和本地安全检查器启动服务。看到 `brain listening on ws://127.0.0.1:8765/v1/session` 且没有报错后，保留这个窗口。

```powershell
& "$env:ProgramFiles\Freefall\freefall-brain.cmd" --provider fake:demo --decider local
```

**窗口 2**　用模拟屏幕试跑一次。

```powershell
& "$env:ProgramFiles\Freefall\bin\freefall-windows.exe" --fake --mode dry-run --text "show me a dry run"
```

看到 `session` 开头的连接信息和 `say:` 开头的演示回复，就说明客户端已连上服务并完成了演示。回到窗口 1，按 `Ctrl+C` 停止服务。

## Linux

在下载目录中校验文件。

```bash
sha256sum Freefall-linux-x86_64.AppImage
```

校验通过后，给 AppImage 添加执行权限。和 Windows 一样，演示需要两个终端，都在下载目录中打开。

**终端 1**　启动本地服务，看到 `brain listening` 且没有报错后保持运行。

```bash
chmod +x Freefall-linux-x86_64.AppImage
./Freefall-linux-x86_64.AppImage brain --provider fake:demo --decider local
```

**终端 2**　用模拟屏幕试跑一次。

```bash
./Freefall-linux-x86_64.AppImage client --fake --mode dry-run --text "show me a dry run"
```

看到 `session` 和 `say:` 开头的输出后，回到终端 1，按 `Ctrl+C` 停止服务。若要使用真实桌面，请先查看 [X11 和 Wayland 的权限与停止快捷键](../clients/README.md#linux-client)。

## 常见问题

### 为什么换了指令，演示回复还是一样？

`fake:demo` 使用预先写好的动作来验证安装。要处理自己的任务，请参考[模型配置](../README.md#use-any-model)选择实际模型，并在切换前查看[哪些数据会离开电脑](../README.md#what-leaves-your-computer)。

### 模拟运行会读取我的屏幕吗？

`dry-run` 只限制实际操作。Windows 和 Linux 示例额外使用了 `--fake`，所以只读取模拟画面。去掉这个参数后，客户端默认采集整个屏幕。可用 `--private` 限制到单个应用，详见 [Windows 客户端](../clients/windows/README.md)和 [Linux 客户端](../clients/README.md#linux-client)。

### 为什么本地模型还会用到云服务？

主模型、安全检查和语音识别可以分别配置。希望数据留在本机时，请使用本机模型和本地安全检查器（`--decider local`），关闭云端实时语音。需要语音时再配置本地转写。

### 连接失败或提示端口占用怎么办？

确认第一个窗口仍在运行，并检查有没有启动错误。如果提示 `port 8765 is already in use`，先停止自己之前启动的 Freefall 服务，再重新运行演示。不要连接来源不明的服务。
