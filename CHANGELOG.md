# ytd 更新记录

记录面向用户和第三方调用者的改动。版本号和打包方式见 [版本规则](VERSIONING.md)。更早的脚本修复记录见 [FIXES_AND_IMPROVEMENTS.md](FIXES_AND_IMPROVEMENTS.md)。

## 0.3.6

- 优化更新体验

## 0.3.5

- 优化内容返回结构

## 0.3.4

- 优化采集

## 0.3.3

- 优化音频转文字

## 0.3.2

- 本地 Whisper 转写默认启用 VAD 静音过滤，并按音频总时长收敛分段时间戳，修复片尾静音误判、长音频时间戳漂移导致逐字稿校验失败的问题。

## 0.3.1

- 修复已知BUG

## 0.3.0

- `info`、`download` 支持 B 站 BV、av、分 P 视频和 b23.tv 短链接。B 站登录凭证可通过 `--cookies` 或配置文件的 `[bilibili]` 单独指定。
- B 站平台字幕自动转换为 VTT；没有可用字幕时，可用 `--auto-transcribe` 生成字幕。
- `channel` 支持查询 UP 主资料，`list` 支持列出投稿、合集和系列。匿名查询投稿可能受平台限制。

## 0.2.5

- YouTube 查询、下载和逐字稿支持 `--cookies FILE` 和 `config.ini` 的 `[youtube] cookies`。命令行优先于配置文件和环境变量，指定文件不可用时直接报错。

## 0.2.4

- 逐字稿、下载时自动转写和本地转写支持在 `config.ini` 的 `[whisper]` 段配置设备（`device`）和最低空闲显存（`min_memory`，单位 MB）。两项分别按命令行参数 > 配置文件 > 环境变量 > 默认值取值。
- `--gpu` 不带编号时自动选择空闲显存最多的显卡。`--gpu N` 从优先使用改为只用指定显卡。两种方式在没有符合要求的显卡时均报错，不再回退到 CPU。需要自动回退时，设置 `device=auto` 并省略设备参数。

## 0.2.3

- 新增 YouTube 频道资料查询功能。通过 `ytd channel` 或 Python 脚本的 `--channel-info` 参数，可获取频道 ID、名称、网址、博主头像、横幅、简介和订阅人数（如平台提供）。

## 0.2.2

- 新增 `ytd po-token` 子命令（`prepare`、`status`、`serve`），支持将 `bgutil-ytdlp-pot-provider` 插件与本地 Node 服务端准备缓存到 ytd 数据目录，并按需在前台托管运行（支持 `--port 0` 自动分配空闲端口、`--auto-prepare`、`--ready-file` 及终止信号清理）。
- 使用自定义 `PO_TOKEN_PROVIDER_URL` 时自动向 `yt-dlp` 传递 `youtubepot-bgutilhttp:base_url`；显式禁用 PO Token 时传递 `youtube:fetch_pot=never`，避免访问外部默认端口；本机 `/ping` 探测绕过系统 HTTP 代理。
- 原生启动器透传 `YTD_DATA_DIR`，保持打包版与源码版数据目录一致。

## 0.2.1

- 源码版和 Linux 打包版的 `ytd setup --yes` 会补装 YouTube 验证脚本组件 `yt-dlp-ejs`，或将低于 0.9.0 的版本升级。已配置的用户可重新运行该命令补齐组件。
- `ytd doctor` 新增 `yt-dlp-ejs` 版本和可用状态检查。

## 0.2.0

- 新增 `ytd download URL --transcript-only`：优先获取原语言字幕；不可用时只下载原声音频，用本地模型转写。输出 TXT 全文和带时间分段的 JSON，不下载画面。
- 新增 `ytd download-x`，按工作台的来源、格式和大小限制下载 X 视频直链。普通下载和原工作台接口保持可用。
- 新增 `subtitle analyze`、`subtitle prepare-translation`、`subtitle bilingual` 和 `summary-template`，用于字幕分析、翻译数据准备、双语字幕和文案模板生成。
- 转写支持指定显卡、最低空闲显存和识别报告；字幕烧录支持设置字号和底部边距。
- `doctor` 提醒超过 90 天的 yt-dlp 版本。`upgrade-ytdlp` 可在确认后升级 ytd 自管的下载工具，系统安装的版本仍由原渠道维护。
- Linux 安装版和解压版自动收集脚本，补齐遗漏的工作台与字幕处理模块。独立验证服务的安装与启动脚本更新至 2.0.2，需 Node.js 22 或更高版本，服务仍独立维护。

## 0.1.3

- Linux DEB 和解压版新增版本提醒。执行业务命令时，每个本地自然日最多自动查询一次 GitHub，不等待网络，也不自动下载或安装更新。
- 检查结果保存在用户缓存中。发现新版后，每次执行业务命令都会提醒；`--json` 模式不附加提醒。网络异常不影响业务。
- `ytd update --check` 可随时联网检查并刷新缓存。升级仍由用户执行 `ytd update`。

## 0.1.2

- `ytd --help` 和各级命令的 `-h`、`--help` 改为中文说明，补全必填参数、输入输出格式、默认值、可选值和参数使用限制。
- 每个命令都附带示例，可直接从终端查看下载、剪辑、字幕处理、转写、环境配置和在线更新的用法。

## 0.1.1

- 推送版本标签后，GitHub Actions 自动测试并发布 Linux amd64 的 DEB、TAR.GZ 和校验文件。
- 修复剪辑非关键帧起点时画面重复、可变帧率视频丢帧的问题。DEB 安装后加载普通用户的终端配置，复用已有工具。

- Linux 安装版和解压版新增手动更新：`ytd update --check` 检查 GitHub 发布，`ytd update` 确认升级，`--yes` 跳过确认。普通命令不检查更新。
- 转写优先复用 Hugging Face 和魔搭的共享模型缓存，支持 `--source` 指定缺失时的下载平台、`--model-path` 指定本地目录，`doctor` 显示命中来源和路径。
- 增加统一的 ytd 命令行入口，支持视频查询、列表、下载、剪辑、字幕处理、转写、环境检查和按需准备依赖。
- 下载时可选择不获取字幕、只获取已有字幕、缺字幕时转写，并可指定模型、语言和是否只用本地模型。
- 使用根目录 VERSION 统一 CLI 与 Python 包版本。增加 `ytd version --json`，提供接口版本、目标平台、打包修订和代码提交信息；保留原有简短版本查询格式。
- Linux 安装版和解压版共用 `VERSION` 的三段数字版本。打包不再区分发布渠道，`ytd version --json` 不再返回 `channel` 和 `development`。
