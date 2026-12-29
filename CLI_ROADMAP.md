# CLI 命令行工具实施规划

状态：第一阶段及统一版本管理已在 Linux 开发环境实现。入口为 `./ytd`，开发安装和调用示例见 [中文说明](README.zh-CN.md#使用方法)。第二、三阶段尚未实施。各平台统一遵守 [版本规则与发布流程](VERSIONING.md)。

目标：同一套命令供用户、Skill 和内容工作台调用。复用 `scripts/` 中已有的 Python 逻辑，保留现有脚本调用方式。**先做好命令和版本管理，再解决分发。**

## 第一阶段：统一命令和调用结果

先在现有 Linux 开发环境完成，不制作安装包。提供项目内可运行的入口，开发环境安装后可直接执行 `ytd`。

| 命令 | 功能 |
| --- | --- |
| `ytd info URL` | 查询单个视频信息，不下载视频 |
| `ytd list URL --limit 10` | 列出频道或播放列表前 10 条视频 |
| `ytd download URL -o ./downloads` | 由调用者选择只要视频（`--no-subtitles`）、获取已有字幕（`--no-transcribe`）或缺字幕时转写（`--auto-transcribe`），返回实际路径 |
| `ytd clip input.mp4 --start 60 --end 180 -o clip.mp4` | 按起止时间剪辑，支持秒数和 `HH:MM:SS` |
| `ytd subtitle extract` / `merge` / `burn` | 提取片段字幕、合并双语字幕、烧录字幕 |
| `ytd transcribe input.mp4` | 调用已有语音识别功能生成字幕 |
| `ytd doctor` | 按功能检查依赖、版本和可用性，不修改系统 |
| `ytd setup` | 列出缺失项，经确认后准备可自动安装的依赖；其余给出安装指引 |

### 调用约定

- 默认输出方便人阅读；提供 `--help`、`--version` 和子命令帮助。
- `--json` 模式下，标准输出只写一份 JSON，进度和日志写入标准错误。成功返回 `{"ok":true,"data":{}}`，失败返回 `{"ok":false,"error":{"code":"...","message":"..."}}`。
- 退出码：`0` 成功，`1` 执行失败，`2` 参数错误，`3` 缺少依赖。供调用方判断，不要求解析提示文字。
- 下载策略由调用者指定：命令行优先于 `AUTO_TRANSCRIBE`（未配置默认关闭）。自动转写按 `--model` → `WHISPER_MODEL` → `large` 选择模型，缺失时下载；`--local-only` 禁止下载模型。
- 依赖按功能检查：查询视频不要求安装语音识别工具；字幕烧录单独检查 FFmpeg 的字幕支持。验证服务、语音识别和大模型按需准备，不默认下载。普通业务命令不自动提权或修改系统。

### 验收标准

- 在项目目录外能运行已安装的 `ytd`。查询、列表、下载、剪辑、字幕和转写均有可执行示例及测试。
- 验证成功、参数错误、缺少依赖、下载失败时的 JSON 和退出码；无需人工交互即可由第三方程序调用。
- 现有脚本和工作台接口仍可用，原有测试通过。补充中文使用说明及 Skill 调用示例。

## 第一阶段补充：统一版本管理

- [VERSION](VERSION) 是产品版本唯一来源；接口版本、各平台打包修订号和依赖版本独立管理。改动记录见 [CHANGELOG.md](CHANGELOG.md)。
- `ytd --version` 保持简短输出，`ytd version --json` 提供第三方调用所需的版本、平台及提交信息。
- 开发检查执行 `python3 tools/release.py check`。发布前必须通过 `check --release`，使用 `metadata` 生成目标平台的打包信息，禁止自行拼接版本号。具体步骤和验收要求以 [VERSIONING.md](VERSIONING.md) 为准。

## 第二阶段：Linux、Windows 和 macOS 分发

Linux 同时提供 **`.deb` 和 `.tar.gz`**，不要求所有发行版采用同一种安装方式。

| 发布物 | 适用场景 | 交付要求 |
| --- | --- | --- |
| Linux `.deb` | Ubuntu、Debian | 用 `apt install ./文件名.deb` 安装，由系统处理可用依赖，支持卸载 |
| Linux `.tar.gz` | Fedora、Arch 等其他发行版，或无管理员权限的用户 | 解压后直接运行 `./ytd`，内置 Python 运行环境和核心 Python 库，不是源码包 |
| Windows `.zip` | Windows 用户 | 解压运行 `ytd.exe`，无需手动安装 Python |
| macOS `.tar.gz` | Apple Silicon / Intel 用户 | 按架构提供通用压缩包，解压运行 `./ytd`，无需手动安装 Python |

- Linux 优先支持 x86_64，随后按需求提供 ARM64。压缩包只是交付形式，不保证所有 Linux 都能运行。先验证常见发行版，公布最低系统库版本；Alpine 等使用不同系统库的环境另行验证。
- 目标是查询和基础下载开箱即用。打包前确定 FFmpeg 等外部工具哪些随包提供、哪些通过系统安装，并检查再分发许可。缺少可选项时由 `doctor` 和 `setup` 引导处理。
- 验收：在未预装 Python 的干净环境中验证安装或解压、版本一致性、升级顺序、查询、下载和卸载；记录各平台实际测试结果和随包依赖版本。

## 第三阶段：自动发布和升级

- 发布版本时自动构建各平台安装包，运行基本功能测试，生成校验文件并发布到 GitHub Releases。
- 增加版本检查和升级指引；系统安装包由系统包管理器升级，便携版单独处理。明确下载组件 yt-dlp 的独立更新方式。
- 在 macOS 通用压缩包基础上增加 Homebrew 安装方式。
