# YouTube Clipper Skill

> Claude Code 的 AI 智能视频剪辑工具。下载视频、生成语义章节、剪辑片段、翻译双语字幕并烧录字幕到视频。

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)

[English](README.md) | 简体中文 | [ytd 全功能清单与 AI 调用指南](YTD_AI.md)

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

### Linux 编译与打包依赖（amd64）

**仅从源码构建 ytd 时需要。** 使用已有的 DEB 或解压版可跳过此节。Ubuntu / Debian 构建机一次装齐：

```bash
sudo apt update
sudo apt install build-essential cmake python3 dpkg-dev \
  libcurl4-openssl-dev libarchive-dev libssl-dev pkg-config libjson-glib-dev
```

| 包名 | 用途 |
| --- | --- |
| `build-essential` | 提供支持 C++17 的编译器、Make 和基础构建工具 |
| `cmake`、`python3` | CMake 3.18+ 负责构建，Python 3.10+ 生成启动器资源并执行打包脚本 |
| `libcurl4-openssl-dev`、`libarchive-dev`、`libssl-dev` | 提供下载、解压、校验所需的头文件和链接库。仅安装运行库不够 |
| `pkg-config`、`libjson-glib-dev` | 编译启动器时定位并链接 JSON-GLib（1.6+），用于读取 GitHub 的版本与附件信息 |
| `dpkg-dev` | 制作 DEB 时用 `dpkg-shlibdeps` 生成系统库依赖；`dpkg-deb` 由系统的 `dpkg` 提供 |

在项目根目录执行，安装包、解压包及校验文件输出到 `dist/linux/`。打包只读取 `VERSION`，不要求 Git 标签。同名文件会被覆盖。

```bash
python3 tools/package_linux.py                   # 同时生成 DEB 和 TAR.GZ
python3 tools/package_linux.py --deb-revision 1  # 仅生成 DEB
python3 tools/package_linux.py --tar-revision 1  # 仅生成 TAR.GZ
```

**发布到 GitHub**：普通分支推送不打包。推送与 `VERSION` 对应的标签（如 `v0.1.0`）后，GitHub Actions 自动测试、打包并发布。见[发布命令](VERSIONING.md#推送标签自动发布)。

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

### Linux 安装版和解压版（amd64）

二选一，文件名以实际下载为准：

```bash
# DEB：APT 只为启动器安装运行库和证书，随后自动以当前用户身份执行 setup --yes
sudo apt install ./ytd_*.deb

# 解压版：无需管理员权限，进入解压后的目录执行
tar -xzf ytd-*-linux-amd64*.tar.gz
cd ytd-*-linux-amd64*/
./ytd setup --yes
```

若直接用 root 安装、其他用户要使用或自动配置失败，请以实际使用者身份运行 `ytd setup --yes`，不要加 `sudo`。

两种包都由 `ytd setup --yes` 复用或补装 Python、python-dotenv、yt-dlp、yt-dlp-ejs、FFmpeg（含 FFprobe）和 Node.js，共用当前用户的配置。已配置可直接调用，解压版用 `./ytd`。本地构建见 [Linux 编译与打包依赖](#linux-编译与打包依赖amd64)。

### 手动检查与更新（Linux amd64）

手动执行 `update` 随时查询 GitHub 最新发布，不依赖 Python 或 `setup`。解压版将下面的 `ytd` 换成 `./ytd`。

**[新版本提醒](CLI_ROADMAP.md#业务命令的新版本提醒)**：从 0.1.3 起，DEB 和解压版在执行业务命令时按本地日期每天最多自动联网检查一次，不等待网络，不自动下载安装包。检查结果保存在 `~/.cache/ytd/update.ini`。首次检查没有结果时，下次执行再提醒；有新版时每次都提醒，`--json` 不附加提醒。手动 `ytd update --check` 不受次数限制，成功后刷新缓存。

```bash
ytd update --check         # 只检查，不下载安装包
ytd update                 # 有新版时显示包名、大小，确认后安装
ytd update --yes           # 跳过 ytd 的确认；系统仍可能要求管理员密码
ytd update --check --json  # 供程序读取 available、current、latest 和修订号
```

按三段数字比较版本，相同时只比较同类型包的修订号，不降级。下载后用同一发布的 `SHA256SUMS` 校验，失败则停止。单独加 `--json` 时不交互、只检查；需安装时加 `--yes`，DEB 需要已具备免交互的管理员权限。

- **DEB**：以普通用户执行，只有安装步骤通过 `sudo` 调用 APT，沿用原有安装后配置流程。
- **解压版**：在实际安装目录备份并替换随包文件，保留软链接、用户文件、配置和模型缓存。目录不可写或新增文件与用户文件重名时停止，替换或启动验证失败时回退。更新时请先结束其他 ytd 任务。解压版需要系统已安装启动器运行库（包括 JSON-GLib，Ubuntu 包名 `libjson-glib-1.0-0`）。
- **源码版**：只提示在项目目录执行 `git pull`，不自行修改源码。

### 统一命令 ytd（Linux 源码运行）

版本号和包名见 [跨平台版本与打包](VERSIONING.md)。功能变更见 [更新记录](CHANGELOG.md)，各平台交付计划见 [CLI 路线图](CLI_ROADMAP.md)。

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
ytd setup --yes                      # 确认后，源码版用 pip 补齐 yt-dlp、yt-dlp-ejs 和 python-dotenv
```

链接依赖原项目目录，卸载只需删除该链接。若系统限制 pip 安装，请先创建并激活 Python 虚拟环境，再运行上述命令。视频剪辑需安装 FFmpeg，烧录还需其支持 `subtitles` 滤镜。验证服务、语音识别组件和模型都不是查询的前置条件。

```bash
URL='https://www.youtube.com/watch?v=jNQXAC9IVRw'
ytd info "$URL"
ytd channel 'https://www.youtube.com/@YouTube' --json
ytd list 'https://www.youtube.com/@YouTube/videos' --limit 10
ytd download "$URL" -o ./downloads --json
ytd download "$URL" --no-subtitles                 # 只要视频
ytd download "$URL" --no-transcribe                # 视频 + 平台已有字幕，不做本地转写
ytd download "$URL" --auto-transcribe              # 缺字幕才按配置检查、下载模型并转写
ytd download "$URL" --auto-transcribe --model base # 本次指定模型，不改配置
ytd download "$URL" --auto-transcribe --local-only # 不下载模型，缺少本地模型则报错
ytd download "$URL" --transcript-only -o ./notes --json # 只要原语言逐字稿，不下载画面

# X 受限下载：将示例地址替换为实际的 video.twimg.com 视频文件直链
ytd download-x 'https://video.twimg.com/example.mp4' -o ./downloads --max-bytes 10485760 --json

# 以下文件名替换为实际路径。-o 对下载表示目录，对剪辑、字幕和转写表示输出文件。
ytd clip input.mp4 --start 60 --end 00:03:00 -o clip.mp4
ytd subtitle extract input.vtt --start 60 --end 180 -o en.srt
# 先准备好与 en.srt 逐条对应的译文 zh.srt
ytd subtitle merge en.srt zh.srt -o bilingual.srt
ytd subtitle burn clip.mp4 bilingual.srt -o result.mp4

# 仅在需要转写时准备模型，确认前可省去 --yes 查看计划
ytd setup --model base --yes
ytd transcribe input.mp4 --model base -o input.vtt
```

- `info` 和 `download` 接受 yt-dlp 支持的单视频页面或直链；`channel` 查询 YouTube 频道或 B 站 UP 主资料，`list` 列出 YouTube 频道/播放列表或 B 站投稿/合集/系列。统一命令忽略本机 yt-dlp 配置，读取项目 `.env`，已有环境变量优先。
- 普通视频下载返回 `video_path` 和首选 `subtitle_path`（绝对路径）。`--no-subtitles`、`--no-transcribe`、`--auto-transcribe`、`--transcript-only` 互斥，命令行优先于 `.env` 中的 `AUTO_TRANSCRIBE=true/false`。未配置时默认获取现有字幕、不转写，缺字幕返回 `null`。`--no-subtitles` 不下载字幕、不转写，也不返回之前留下的字幕。
- `download-x` 是显式的 X 受限下载模式，只接受 `video.twimg.com` 的 HTTPS `.mp4` 或 `.webm` 文件直链，不跟随重定向。默认最多 32 MiB，`--max-bytes` 可调低；不使用代理、登录凭据，不下载字幕也不转写。成功返回 `video_path` 和 `file_size`，不会覆盖已有文件；失败清理临时文件。普通 `download` 和旧工作台调用不受影响。
- YouTube 和 B 站会尝试获取中英文字幕（含平台自动生成的），统一返回 VTT。`--auto-transcribe` 在找不到字幕时才运行，对其他网站下载的视频也可启用。模型按 `--model` → `WHISPER_MODEL` → `large` 选择；本地缺失时自动下载，除非指定 `--local-only`。已下载的视频不会因转写失败而删除。
- `--transcript-only` 支持 YouTube 普通视频和 B 站单视频（含指定分 P、BV/av 和安全解析的 b23.tv 短链）。YouTube 优先原语言人工、自动字幕；B 站优先中文、其次英文，同语言人工优先，弹幕不算字幕。字幕不可用才下载已确认的单轨纯音频转写，绝不下载画面或混合流。输出 TXT 全文及包含分段时间、语言、来源、视频信息的 JSON，不覆盖同名成果。转写只用本地模型；如果缺少所需模型，可先用 `ytd setup --model base --yes` 准备，再在逐字稿命令中加 `--model base`。
- 转写组件缺失时返回退出码 3，不自动安装软件；可用 `ytd setup --model base --yes` 准备。自动转写和单独的 `ytd transcribe` 均支持 `--language zh`、`--cpu`，单独转写始终只用本地模型。想跳过平台字幕、强制重新识别时，先用 `--no-subtitles` 下载，再执行 `ytd transcribe`。
- 剪辑和字幕提取均接受秒数或 `HH:MM:SS`，支持小数秒。提取时按片段起点重新计时。合并按顺序配对，条数不等时截断至较短一侧并发出警告。请使用新的输出文件名，已有目标文件可能被覆盖。
- 任何命令都可加 `--json`。标准输出只有一个对象：成功为 `{"ok":true,"data":{...}}`，失败为 `{"ok":false,"error":{"code":"...","message":"..."}}`。日志在标准错误，调用方不要合并两路输出。退出码：`0` 成功、`1` 执行失败、`2` 参数错误、`3` 缺少依赖、`130` 逐字稿已取消。`doctor` 成功表示检查完成，按 `data.features` 判断具体功能，`setup` 的自动安装计划见 `data.plan`。

### B 站：普通视频、分 P、UP 主、合集与系列

```bash
ytd info 'https://b23.tv/BV1xx411c7mD' --json
# VIDEO 换成允许你下载的 BV 或 av 稿件网址：同一稿件每次下载一个分 P
ytd download "$VIDEO" -o ./videos --no-transcribe --json
ytd channel 'https://space.bilibili.com/3985676' --json
ytd list 'https://space.bilibili.com/3985676/video' --limit 5 --json
ytd list 'https://space.bilibili.com/2142762/lists/3662502?type=season' --limit 5 --json
ytd list 'https://space.bilibili.com/1958703906/lists/547718?type=series' --limit 5 --json
```

- `ytd info URL --json` 新增 `part_count` 和完整分集目录 `parts`：B 站单 P 也返回总数 `1` 和一项目录，多 P 按序号升序返回全部分集。每项包含 `part`、自身 `title`（缺失/空白时回退稿件总标题）、`duration`（非负秒数，未知为 `null`）、规范 BV 分集 `url`。YouTube 和其他平台两字段为 `null`，既有字段仍对应当前 P。查询只取元数据，不逐集查询或下载媒体、图片、字幕；字段详情见 [YTD_AI.md](YTD_AI.md#32-info只查单个视频)。
- 视频默认取第 1 P；用带引号的 `…?p=2` 取第 2 P（需稿件确有该分 P）。无效或越界的分 P 报错，不回退；文件以实际 BV 号和分 P 区分。`b23.tv` 分享短链解析时不发送登录凭证，无法确认安全跳转目标时请贴完整网址。B 站短链、UP 主资料及 `info` 分 P 目录查询的辅助请求仅支持 HTTP(S) 代理，视频下载及列表的代理行为不变。
- 平台字幕优先中文，其次英文，同语言优先人工。弹幕不算字幕。B 站 SRT 转为 VTT 后可直接交给 `ytd subtitle analyze` 或 `ytd subtitle extract`。字幕缺失、需要登录或转换失败时会保留视频；需要本地识别再用 `--auto-transcribe`，例如加 `--gpu --local-only`。只要全文时用 `ytd download "B站视频网址" --transcript-only -m base -o ./notes --json`：平台字幕有效则不下载音视频、不加载模型或探测显卡；字幕不可用才仅下纯音频、校验轨道和时长并本地转写。此模式不自动下载模型或安装软件，不接受 `--language` 和 `--source`；缺本地模型返回退出码 3。第 1 P 的逐字稿 `videoId` 和文件主体为 `<BV号>`，第 N P（N>1）为 `<BV号>_p<N>`；规范网址保留 `?p=N`。未提供的可选信息返回 `null`，成功、失败和取消均清理临时音频/字幕，异常退出残留在下次任务时回收。
- 投稿页、合集和系列只列出视频，不批量下载；访问失败不当作空列表。清晰度以当前账号能访问的格式为准。B 站短链解析和 UP 主公开资料查询仅支持 HTTP(S) 代理，视频和列表仍使用 yt-dlp 的代理设置。

### YouTube 和 B 站登录凭证（Cookies）

`info`、`channel`、`list`、`download` 可临时指定浏览器导出的 Netscape 文本文件，例如 `ytd download "$URL" --cookies ./bilibili.txt`。长期使用可在 `~/.config/ytd/config.ini`（如设置了绝对路径 `XDG_CONFIG_HOME`，则为其下的 `ytd/config.ini`）中保留原配置并按平台添加：

```ini
[youtube]
cookies = youtube.txt

[bilibili]
cookies = bilibili.txt
```

优先级：`--cookies FILE` > 当前平台的配置 > 对应环境变量（`YOUTUBE_COOKIES_PATH` 或 `BILIBILI_COOKIES_PATH`）> 匿名访问。支持绝对路径和 `~`；配置中的相对路径以配置文件所在目录为准，命令行和环境变量中的相对路径以当前工作目录为准。指定文件不存在或不可读时直接报错，不回退；两平台不互用凭证。只填写路径，不要分享文件内容。

### 字幕分析、翻译准备与文案模板

以下命令只处理本地文件，不会调用翻译或写作服务。

```bash
ytd subtitle analyze input.vtt --target-duration 180 -o analysis.json
ytd subtitle prepare-translation original.srt --batch-size 20 -o to-translate.json
# 由人或 AI 实际翻译，把译文写入 translated.json 后再执行：
ytd subtitle bilingual translated.json -o bilingual.srt
ytd summary-template chapter.json -o draft.md
# 没有章节 JSON 时，也可手填：
ytd summary-template --create '章节标题' '00:00 - 03:15' '核心摘要' '主题,关键词' -o draft.md
```

- `analyze` 整理带时间的全文与原始分段，统计字幕条数及覆盖时长。目标章节时长默认 180 秒；章节数只是按时长估算，话题边界由阅读字幕的人或 AI 判断。
- `prepare-translation` 把原文 SRT 按顺序分批，默认每批 20 条。可用 `--target-language` 记录目标语言（默认中文），不会生成译文。前两条命令不加 `-o` 时也会输出结果。
- `bilingual` 接收 JSON 数组，每项包含 `start`、`end`（秒）、`text`（原文）和 `translation`（实际译文），沿用条目顺序和时间轴，拒绝空译文或待译占位符。`--translation-first` 把译文放在上面。已有两份 SRT 时仍可用 `subtitle merge`。
- `summary-template` 读取单个章节对象（如 `title`、`time_range`、`summary`、`keywords` 字符串数组），或用 `--create` 手填。输出 Markdown，默认 `summary.md`。核心观点及各平台文案保留待填位置，不是成稿。
- 脚本原有入口仍可用。供程序使用的返回字段见 [AI 调用指南](YTD_AI.md)。

### 构建和验证原生启动器（Linux / Windows x64）

源码的 `./ytd` 仍用于开发。下面构建的是第二阶段原生入口，不会生成安装包：

```bash
# Linux：先按上文“Linux 编译与打包依赖”安装构建工具。
cmake -S . -B build/native -DCMAKE_BUILD_TYPE=Release
cmake --build build/native --parallel
ctest --test-dir build/native --output-on-failure
build/native/runtime/ytd version --json
build/native/runtime/ytd setup        # 只看计划，不下载或写配置
build/native/runtime/ytd setup --yes  # 确认后，才在当前用户目录补齐基础依赖
```

Windows 在 x64 的 Visual Studio 构建环境中执行 `cmake -S . -B build/native -A x64`，再执行 `cmake --build build/native --config Release`。入口为 `build\native\runtime\ytd.exe`。移动开发产物时，保留 `runtime` 目录内的 `scripts/` 和 `VERSION` 与入口相邻。

- 构建后的入口查看帮助、版本和安装预览时不需要 Python。Linux 使用系统的 HTTPS 下载、解压和校验库（libcurl、libarchive、OpenSSL）；Windows 使用系统组件，独立 Python 解压需要 Windows 10 1803 或更新系统自带的 `tar.exe`。
- `setup --yes` 只优先复用当前命令搜索路径（`PATH`）中合格的工具。找不到时，优先复用之前已准备的自管组件，再下载缺失项。下载版本、来源和 SHA-256 校验值见 [依赖清单](native/dependencies.json)。基础安装不下载语音组件或模型。Linux 配置默认写到 `~/.config/ytd/config.ini`，Windows 写到 `%APPDATA%\ytd\config.ini`。
- 原生入口未完成配置时，业务命令直接提示 `ytd setup --yes` 并退出，退出码为 `3`。以后按已记录的路径直接运行，不重新检查或自动补装；可用 `ytd doctor --json` 诊断，或重新运行 `ytd setup --yes` 修复。详细规则见 [打包方案](PACKAGING.md#c-启动入口与-python-分工)。
- Linux 原生测试通过 CTest 使用临时用户目录、受控的 `PATH` 和本地安装源，不下载模型。另可运行 `python3 -m pytest -q` 和 `python3 tools/release.py check` 验证源码入口和版本规则。

### 单独维护下载工具 yt-dlp

```bash
ytd doctor                       # 超过 90 天才提醒，不安装、不升级
ytd upgrade-ytdlp                # 自管版：交互确认后才联网检查并升级
ytd upgrade-ytdlp --json         # 只显示维护方式，不联网
```

- `upgrade-ytdlp` 只维护下载工具，与更新 ytd 自身的 `ytd update` 不同。Linux 的 DEB 和解压版完成 `setup` 后，只升级可确认由 ytd 管理的那一份。系统版、自行安装和来源不明的工具都按原安装方式维护；不使用 `sudo`。
- 无终端交互时，只有显式加 `--yes` 才执行。确认后从官方稳定发布下载、核对校验值和版本，再替换原文件；检查或下载失败时保留旧版本，不改工具路径。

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

支持 `yt-dlp` 能识别的 HTTP/HTTPS 视频页面和视频直链，不限制网站。例如可传入 X 视频的 MP4 直链。除 YouTube 和 B 站外只下载视频，不自动下载字幕或启动 Whisper；YouTube 的原有字幕流程不变，B 站默认不转写。

脚本每次下载一个视频；YouTube 频道/播放列表和 B 站空间/合集/系列使用 `--limit` 枚举。X 长文网址本身能否解析取决于 `yt-dlp`，如果不能解析，需要提供长文中实际的视频地址。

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
