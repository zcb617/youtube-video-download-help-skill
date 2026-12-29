# ytd 更新记录

记录面向用户和第三方调用者的改动。版本号和打包方式见 [版本规则](VERSIONING.md)。更早的脚本修复记录见 [FIXES_AND_IMPROVEMENTS.md](FIXES_AND_IMPROVEMENTS.md)。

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
