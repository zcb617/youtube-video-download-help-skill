# YouTube Clipper Skill

> Claude Code 的 AI 智能视频剪辑工具。下载视频、生成语义章节、剪辑片段、翻译双语字幕并烧录字幕到视频。

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)

[English](README.md) | 简体中文

[功能特性](#功能特性) • [安装](#安装) • [使用方法](#使用方法) • [系统要求](#系统要求) • [配置](#配置) • [常见问题](#常见问题)

---

⚠️ **重要法律声明**

本工具使用 **PO Token** 绕过 YouTube 的反爬虫验证。**这违反了 YouTube 的服务条款**，并带来以下风险：

- **IP 封禁**：YouTube 可能临时或永久封禁你的 IP 地址
- **账号封禁**：关联的 Google 账号可能被暂停使用
- **法律风险**：大量下载可能导致 DMCA 通知或法律行动
- **违反 ToS**：绕过安全功能违反 [YouTube 服务条款](https://www.youtube.com/t/terms)

**使用本工具即表示你确认：**
1. 你对任何后果承担全部责任
2. 你不会将其用于商业再分发
3. 你理解这是持续的军备竞赛，可能随时失效

**本工具仅供教育/研究目的。使用风险自负。**

详见 [PO Token 风险](#po-token-风险与注意事项) 章节。

---

## 功能特性

- **AI 语义分析** - 通过理解视频内容生成精细章节（每个 2-5 分钟），而非机械按时间切分
- **精确剪辑** - 使用 FFmpeg 以帧精度提取视频片段
- **双语字幕** - 批量翻译字幕为中英双语，减少 95% 的 API 调用
- **字幕烧录** - 将双语字幕硬编码到视频中，支持自定义样式
- **内容总结** - 自动生成适合社交媒体的文案（小红书、抖音、微信公众号）

---

## 安装

### 方式 1: npx skills（推荐）

```bash
npx skills add https://github.com/zcb617/youtube-video-download-help-skill
```

该命令会自动将 skill 安装到 `~/.claude/skills/youtube-clipper/` 目录。

### 方式 2: 手动安装

```bash
git clone https://github.com/zcb617/youtube-video-download-help-skill.git
cd youtube-video-download-help-skill
bash install_as_skill.sh
```

安装脚本会：
- 复制文件到 `~/.claude/skills/youtube-clipper/`
- 安装 Python 依赖（yt-dlp、pysrt、python-dotenv）
- 检查系统依赖（Python、yt-dlp、FFmpeg）
- 创建 `.env` 配置文件

---

## 系统要求

### 系统依赖

| 依赖项 | 版本 | 用途 | 安装方法 |
|--------|------|------|----------|
| **Python** | 3.8+ | 脚本执行 | [python.org](https://www.python.org/downloads/) |
| **yt-dlp** | 最新版 | YouTube 视频下载 | `brew install yt-dlp` (macOS)<br>`sudo apt install yt-dlp` (Ubuntu)<br>`pip install yt-dlp` (pip) |
| **FFmpeg with libass** | 最新版 | 视频处理和字幕烧录 | `brew install ffmpeg-full` (macOS)<br>`sudo apt install ffmpeg libass-dev` (Ubuntu) |

### Python 包

安装脚本会自动安装以下包：
- `yt-dlp` - YouTube 下载器
- `pysrt` - SRT 字幕解析器
- `python-dotenv` - 环境变量管理

### 重要：FFmpeg libass 支持

**macOS 用户注意**：Homebrew 的标准 `ffmpeg` 包不包含 libass 支持（字幕烧录必需）。你必须安装 `ffmpeg-full`：

```bash
# 卸载标准 ffmpeg（如果已安装）
brew uninstall ffmpeg

# 安装 ffmpeg-full（包含 libass）
brew install ffmpeg-full
```

**验证 libass 支持**：
```bash
ffmpeg -filters 2>&1 | grep subtitles
# 应该输出：subtitles    V->V  (...)
```

---

## 使用方法

### 统一命令 ytd（Linux 开发版）

维护和打包前请先阅读 [跨平台版本规则与发布流程](VERSIONING.md)。功能变更见 [更新记录](CHANGELOG.md)，各平台交付计划见 [CLI 路线图](CLI_ROADMAP.md)。

在源码目录直接运行 `./ytd --help`。要从任意目录调用，可以给当前用户创建一个指向源码的链接，不需要管理员权限：

```bash
mkdir -p "$HOME/.local/bin"
ln -s "$PWD/ytd" "$HOME/.local/bin/ytd"
export PATH="$HOME/.local/bin:$PATH"   # 已在 PATH 中则跳过
ytd --version                        # 简短产品版本
ytd version                          # 查看接口版本、平台、打包修订和提交号
ytd version --json                   # 第三方程序读取 data.version 和 data.api_version
ytd doctor                           # 只检查，不安装
ytd setup                            # 预览缺失项和安装计划
ytd setup --yes                      # 确认后，仅用 pip 补齐 yt-dlp 和 python-dotenv
```

链接依赖原项目目录，卸载只需删除该链接。若系统限制 pip 安装，请先创建并激活 Python 虚拟环境，再运行上述命令。视频剪辑需安装 FFmpeg，烧录还需其支持 `subtitles` 滤镜。验证服务、语音识别组件和模型都不是查询的前置条件。

```bash
URL='https://www.youtube.com/watch?v=jNQXAC9IVRw'
ytd info "$URL"
ytd list 'https://www.youtube.com/@YouTube/videos' --limit 10
ytd download "$URL" -o ./downloads --json
ytd download "$URL" --no-subtitles                 # 只要视频
ytd download "$URL" --no-transcribe                # 视频 + 平台已有字幕，不做本地转写
ytd download "$URL" --auto-transcribe              # 缺字幕才按配置检查、下载模型并转写
ytd download "$URL" --auto-transcribe --model base # 本次指定模型，不改配置
ytd download "$URL" --auto-transcribe --local-only # 不下载模型，缺少本地模型则报错

# 以下文件名替换为实际路径。-o 对下载表示目录，对其他命令表示输出文件。
ytd clip input.mp4 --start 60 --end 00:03:00 -o clip.mp4
ytd subtitle extract input.vtt --start 60 --end 180 -o en.srt
# 先准备好与 en.srt 逐条对应的译文 zh.srt
ytd subtitle merge en.srt zh.srt -o bilingual.srt
ytd subtitle burn clip.mp4 bilingual.srt -o result.mp4

# 仅在需要转写时准备模型，确认前可省去 --yes 查看计划
ytd setup --model base --yes
ytd transcribe input.mp4 --model base -o input.vtt
```

- `info` 和 `download` 接受 yt-dlp 支持的单视频页面或直链，`list` 仅接受 YouTube 频道或播放列表。统一命令忽略本机 yt-dlp 配置，读取项目 `.env`，已有环境变量优先。
- `download` 返回 `video_path` 和首选 `subtitle_path`（绝对路径）。三个字幕选项互斥，命令行优先于 `.env` 中的 `AUTO_TRANSCRIBE=true/false`。未配置时默认获取现有字幕、不转写，缺字幕返回 `null`。`--no-subtitles` 不下载字幕、不转写，也不返回之前留下的字幕。
- 平台字幕目前只对 YouTube 获取中英文字幕（含平台自动生成的）。`--auto-transcribe` 在找不到字幕时才运行，对其他网站下载的视频也可启用。模型按 `--model` → `WHISPER_MODEL` → `large` 选择；本地缺失时自动下载，除非指定 `--local-only`。已下载的视频不会因转写失败而删除。
- 转写组件缺失时返回退出码 3，不自动安装软件；可用 `ytd setup --model base --yes` 准备。自动转写和单独的 `ytd transcribe` 均支持 `--language zh`、`--cpu`，单独转写始终只用本地模型。想跳过平台字幕、强制重新识别时，先用 `--no-subtitles` 下载，再执行 `ytd transcribe`。
- 剪辑和字幕提取均接受秒数或 `HH:MM:SS`，支持小数秒。提取时按片段起点重新计时。合并按顺序配对，条数不等时截断至较短一侧并发出警告。请使用新的输出文件名，已有目标文件可能被覆盖。
- 任何命令都可加 `--json`。标准输出只有一个对象：成功为 `{"ok":true,"data":{...}}`，失败为 `{"ok":false,"error":{"code":"...","message":"..."}}`。日志在标准错误，调用方不要合并两路输出。退出码：`0` 成功、`1` 执行失败、`2` 参数错误、`3` 缺少依赖。`doctor` 成功表示检查完成，按 `data.features` 判断具体功能，`setup` 的自动安装计划见 `data.plan`。

### 复用已有的语音模型

按模型名转写时，先查 Hugging Face，再查魔搭（ModelScope）。找到所需文件就直接读取，不复制到 ytd 目录。即使指定了下载源，也会先查两边。只需使用魔搭已有权重时，不必安装魔搭下载组件。

```bash
ytd doctor --model medium                         # 显示命中的平台和目录
ytd setup --model medium --source modelscope      # 只看计划，确认后加 --yes
ytd transcribe input.mp4 --model-path /data/faster-whisper-medium
ytd download "$URL" --auto-transcribe --model medium --source modelscope
```

- Hugging Face 使用标准缓存（通常为 `~/.cache/huggingface/hub`），支持 `HF_HOME` 和 `HF_HUB_CACHE`；魔搭使用 `MODELSCOPE_CACHE` 或默认的 `~/.cache/modelscope/hub`，兼容 `models/<发布者>/<仓库>` 和旧版 `<发布者>/<仓库>` 布局。打包版也应使用当前用户的公共缓存，不要随卸载清理。
- 自动查找名为 `faster-whisper-<规格>` 的模型仓库，`large` 与 `large-v3` 共用一份权重。需要适用于 faster-whisper 的 CTranslate2 格式，不能直接使用原始 Whisper 或 whisper.cpp 权重。其他目录可用 `--model-path` 指定；该选项与 `--model` 互斥，目录不完整时报错，不会下载替代模型。
- `doctor --json` 的 `data.checks.model` 返回命中来源 `source` 和目录 `path`。检查的是必要文件是否就绪，不代表模型一定能加载；转写功能还需要可用的 faster-whisper。
- `setup --model` 和 `download --auto-transcribe` 支持 `--source huggingface`（默认）或 `--source modelscope`。两个缓存都缺失才通过对应平台下载到标准缓存。首次从魔搭下载可用 `setup --model ... --source modelscope --yes` 准备依赖。仅本地模式不需要指定下载源。

### 旧脚本：按网址下载单个视频

```bash
python3 scripts/download_video.py "<视频网址>" [输出目录]
```

支持 `yt-dlp` 能识别的 HTTP/HTTPS 视频页面和视频直链，不限制网站。例如可传入 X 视频的 MP4 直链。非 YouTube 网址只下载视频，不自动下载字幕或启动 Whisper；YouTube 的原有字幕流程不变。

脚本每次下载一个视频；YouTube 频道或播放列表仍使用 `--limit` 枚举。X 长文网址本身能否解析取决于 `yt-dlp`，如果不能解析，需要提供长文中实际的视频地址。

### 旧脚本：转写模型准备

需要本地转写时，脚本先检查 `.env` 中 `WHISPER_MODEL` 指定的模型（默认 `large`）。缺少必要文件时自动下载，准备成功后才开始计算 600 秒转写时限。已有可用字幕时跳过这一步。

也可以提前准备模型：

```bash
python3 scripts/whisper_gpu.py --prepare-model
```

### 在 Claude Code 中使用

只需告诉 Claude 剪辑一个 YouTube 视频：

```
Clip this YouTube video: https://youtube.com/watch?v=VIDEO_ID
```

或者

```
剪辑这个 YouTube 视频：https://youtube.com/watch?v=VIDEO_ID
```

### 工作流程

1. **环境检测** - 验证 yt-dlp、FFmpeg 和 Python 依赖
2. **视频下载** - 下载视频（最高 1080p）和英文字幕
3. **AI 章节分析** - Claude 分析字幕生成语义章节（每个 2-5 分钟）
4. **用户选择** - 选择要剪辑的章节和处理选项
5. **处理** - 剪辑视频、翻译字幕、烧录字幕（如果需要）
6. **输出** - 组织文件到 `./youtube-clips/<时间戳>/`

### 输出文件

每个剪辑的章节包含：

```
./youtube-clips/20260122_143022/
└── 章节标题/
    ├── 章节标题_clip.mp4              # 原始剪辑（无字幕）
    ├── 章节标题_with_subtitles.mp4   # 带烧录字幕的视频
    ├── 章节标题_bilingual.srt        # 双语字幕文件
    └── 章节标题_summary.md           # 社交媒体文案
```

---

## 配置

本 skill 使用环境变量进行自定义配置。编辑 `~/.claude/skills/youtube-clipper/.env`：

### 主要设置

```bash
# FFmpeg 路径（留空则自动检测）
FFMPEG_PATH=

# 输出目录（默认：当前工作目录）
OUTPUT_DIR=./youtube-clips

# 视频质量限制（720、1080、1440、2160）
MAX_VIDEO_HEIGHT=1080

# 翻译批次大小（推荐 20-25）
TRANSLATION_BATCH_SIZE=20

# 目标翻译语言
TARGET_LANGUAGE=中文

# 目标章节时长（秒，推荐 180-300）
TARGET_CHAPTER_DURATION=180
```

完整配置选项请参见 [.env.example](.env.example)。

---

## 使用示例

### 示例 1：从技术访谈中提取精华

**输入**：
```
剪辑这个视频：https://youtube.com/watch?v=Ckt1cj0xjRM
```

**输出**（AI 生成的章节）：
```
1. [00:00 - 03:15] AGI 是指数曲线而非时间点
2. [03:15 - 06:30] 中国在 AI 领域的差距
3. [06:30 - 09:45] 芯片禁令的影响
...
```

**结果**：选择章节 → 获得带双语字幕的剪辑视频 + 社交媒体文案

### 示例 2：从课程视频创建短片

**输入**：
```
剪辑这个讲座视频并创建双语字幕：https://youtube.com/watch?v=LECTURE_ID
```

**选项**：
- 生成双语字幕：是
- 烧录字幕到视频：是
- 生成总结：是

**结果**：可直接在社交媒体平台分享的高质量剪辑视频

---

## 核心差异化功能

### AI 语义章节分析

与机械按时间切分不同，本 skill 使用 Claude AI 来：
- 理解内容语义
- 识别自然的主题转换点
- 生成有意义的章节标题和摘要
- 确保完整覆盖，无遗漏

**示例**：
```
❌ 机械切分：[0:00-30:00]、[30:00-60:00]
✅ AI 语义分析：
   - [00:00-03:15] AGI 定义
   - [03:15-07:30] 中国的 AI 格局
   - [07:30-12:00] 芯片禁令影响
```

### 批量翻译优化

一次翻译 20 条字幕，而非逐条翻译：
- 减少 95% 的 API 调用
- 速度提升 10 倍
- 更好的翻译一致性

### 双语字幕格式

生成的字幕文件同时包含英文和中文：

```srt
1
00:00:00,000 --> 00:00:03,500
This is the English subtitle
这是中文字幕

2
00:00:03,500 --> 00:00:07,000
Another English line
另一行中文
```

---

## 常见问题

### FFmpeg 字幕烧录失败

**错误**：`Option not found: subtitles` 或 `filter not found`

**解决方案**：安装 `ffmpeg-full`（macOS）或确保安装了 `libass-dev`（Ubuntu）：
```bash
# macOS
brew uninstall ffmpeg
brew install ffmpeg-full

# Ubuntu
sudo apt install ffmpeg libass-dev
```

### 视频下载速度慢

**解决方案**：在 `.env` 中设置代理：
```bash
YT_DLP_PROXY=http://proxy-server:port
# 或
YT_DLP_PROXY=socks5://proxy-server:port
```

### 字幕翻译失败

**原因**：API 限流或网络问题

**解决方案**：skill 会自动重试最多 3 次。如果持续失败，请检查：
- 网络连接
- Claude API 状态
- 减少 `.env` 中的 `TRANSLATION_BATCH_SIZE`

### 文件名包含特殊字符

**问题**：文件名中的 `:`、`/`、`?` 等可能导致错误

**解决方案**：skill 会自动清理文件名：
- 移除特殊字符：`/ \ : * ? " < > |`
- 将空格替换为下划线
- 限制长度为 100 字符

---

## 文档

- **[SKILL.md](SKILL.md)** - 完整工作流程和技术细节
- **[TECHNICAL_NOTES.md](TECHNICAL_NOTES.md)** - 实现笔记和设计决策
- **[FIXES_AND_IMPROVEMENTS.md](FIXES_AND_IMPROVEMENTS.md)** - 更新日志和 Bug 修复
- **[references/](references/)** - FFmpeg、yt-dlp 和字幕格式指南

---

## 贡献

欢迎贡献！请：
- 通过 [GitHub Issues](https://github.com/zcb617/youtube-video-download-help-skill/issues) 报告 Bug
- 提交功能请求
- 为改进提交 Pull Request

---

## 许可证

本项目采用 MIT 许可证 - 详见 [LICENSE](LICENSE) 文件。

---

## 致谢

- **[Claude Code](https://claude.ai/claude-code)** - AI 驱动的 CLI 工具
- **[yt-dlp](https://github.com/yt-dlp/yt-dlp)** - YouTube 下载引擎
- **[FFmpeg](https://ffmpeg.org/)** - 视频处理利器

---

<div align="center">

**Made with ❤️ by [zcb617](https://github.com/zcb617)**

如果这个 skill 对你有帮助，请给个 ⭐️

</div>
