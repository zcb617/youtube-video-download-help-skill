# ytd 版本规则与发布流程

**本文件是 Linux、Windows、macOS 共用的版本规范。** 任何新入口、安装包、升级程序和发布任务都必须遵守。涉及版本格式、接口兼容、平台映射或发布条件的变更，必须在同一次修改中更新本文件、实现和 [版本测试](tests/test_ytd_version.py)，不能在平台脚本里另定规则。

当前产品版本只看根目录 [VERSION](VERSION)，改动历史见 [CHANGELOG.md](CHANGELOG.md)。本文件中的 `1.2.3` 等均为示例，不代表已发布。

## 1. 先判断改哪个版本

| 发生的事 | 改什么 | 示例 |
| --- | --- | --- |
| 修复业务代码错误，不破坏现有调用 | 产品修订版本 `patch` | `1.2.3` → `1.2.4` |
| 新增兼容的命令、选项或返回字段 | 产品次版本 `minor`，后面归零 | `1.2.3` → `1.3.0` |
| 删除、重命名命令或参数，改变既有字段类型、语义、退出码等，导致调用方必须改代码 | 产品主版本 `major`，同时递增 `api_version` | `1.2.3` → `2.0.0`，接口 `1` → `2` |
| 只重新打包，例如 Windows 压缩包漏带依赖，产品源码不变 | 仅增加该交付物的打包修订 `revision` | Windows `r1` → `r2`，Linux、macOS 不动 |
| 用户单独升级系统中的 yt-dlp、FFmpeg 等工具 | 仅组件自身版本 | 用 `ytd doctor --json` 查看 |

- **产品版本**：同一次产品发布共用一个版本号和一份源码。只在 `VERSION` 中维护，不在 Python、安装脚本或工作流里另写一份。不用日期、提交次数或依赖版本代替产品版本。`0.x` 表示正式稳定承诺之前的开发阶段，仍执行接口兼容检查；首次稳定发布 `1.0.0` 由维护者决定，不随打包自动升级。
- **调用接口版本**：在 [scripts/ytd_version.py](scripts/ytd_version.py) 的 `API_VERSION` 单独维护，从 `1` 开始。只有不兼容时才增加；产品主版本变化不自动改变接口版本。第三方先判断接口版本，再判断具体新增功能是否可用，忽略不认识的附加字段。接口变更要写迁移说明。
- **打包修订**：按 `(产品版本, 目标系统, 架构, 分发方式)` 独立计数。源码固定 `0`，交付物从 `1` 起，范围 `1..99`。新产品版本从 `1` 重新开始。重打包仍从原产品标签构建；需要改动标签中的产品源码时发布新产品版本，禁止移动旧标签。发布前查已发布记录选择未用的下一个修订号，禁止覆盖旧文件。当前工具校验范围，不查询远端或自动分配修订号。
- **依赖版本**：yt-dlp、FFmpeg、Node.js、Whisper、验证服务等独立管理。随包组件变化而产品源码不变时升打包修订。第二阶段打包时另存随包依赖及版本清单，不把用户机器上 `doctor` 的检查结果当作构建清单。

## 2. 产品版本格式与排序

采用语义化版本的以下子集，确保每个平台都能表示：

```text
主版本.次版本.修订版本[-渠道.序号]
1.2.3-alpha.1 < 1.2.3-beta.1 < 1.2.3-rc.1 < 1.2.3 < 1.2.4-alpha.1
```

- `VERSION` 是 UTF-8 单行纯文本，不含 `v`、空格、注释或 `+构建信息`，可有一个末尾换行。三段均为十进制整数 `0..65535`，不得有多余前导零。
- 可选渠道依次为 `alpha`（内部测试）、`beta`（公开测试）、`rc`（发布候选），序号 `1..99`。不带后缀时 `channel` 为 `stable`，只表示不是预发布版，不代表已经打过标签或已到 `1.0.0`。
- 比较顺序：三段产品数字 → 渠道 → 渠道序号 → **同一交付目标内**的打包修订。数字按整数比较，不按字符串比较，例如 `1.10.0` 比 `1.9.0` 新。超出范围必须报错，禁止截断、取模或复用旧编号。
- Git 产品标签固定为 `v` 加完整产品版本，例如 `v1.2.3-rc.1`、`v1.2.3`。一个发布提交只能有一个产品版本标签。提交号用于定位源码，不用于比较版本。

## 3. 平台转换与文件名

平台统一用 `linux`、`windows`、`macos`；架构统一用 `amd64`（x86_64、AMD64）或 `arm64`（aarch64、Apple Silicon）。这些是目标名称，不表示均已完成构建验证。转换逻辑集中在 [tools/release.py](tools/release.py) 的 `package_info()`。

以产品 `1.2.3`、首次打包为例：

| 目标 | 文件名示例 | 系统版本规则 |
| --- | --- | --- |
| Debian / Ubuntu | `ytd_1.2.3-1_amd64.deb` | `deb_version` 为产品版本加 `-修订`；预发布的 `-` 改成 `~`，如 `1.2.3~rc.2-1`，保证早于正式版 |
| Linux 通用包 | `ytd-1.2.3-r1-linux-arm64.tar.gz` | 文件名携带修订号 |
| Windows 便携版 | `ytd-1.2.3-r1-windows-amd64.zip` | EXE 的产品版本文本保留 `1.2.3`，系统用于比较的四段数字文件版本为 `1.2.3.30001` |
| macOS 通用包 | `ytd-1.2.3-r1-macos-arm64.tar.gz` | 与 Linux 通用包同规则 |
| macOS Homebrew（后续阶段） | `ytd-1.2.3-r1-macos-homebrew-arm64.tar.gz` | 单独交付，配方修订 `homebrew_revision = revision - 1`，为 `0` 时省略 |

**Windows 为什么不是 `1.2.3.1`？** 如果正式版从 `1` 开始，就无法把多次测试版构建排在正式版之前。前三段保留产品数字，第四段按 `渠道基数 + 渠道序号 × 100 + 修订号` 生成：

| 渠道 | 基数 | 第一次打包示例 |
| --- | ---: | --- |
| `alpha` | 0 | `1.2.3-alpha.1` → `1.2.3.101` |
| `beta` | 10000 | `1.2.3-beta.1` → `1.2.3.10101` |
| `rc` | 20000 | `1.2.3-rc.1` → `1.2.3.20101` |
| `stable` | 30000 | 序号固定 `0`，`1.2.3` → `1.2.3.30001` |

同一正式版仅 Windows 重打包时，文件版本变为 `1.2.3.30002`，`ytd --version` 仍为 `ytd 1.2.3`。数字文件版本不作为用户可见的产品版本。

## 4. 用户和第三方程序如何查询

```bash
ytd --version          # 简短产品版本；原 --version --json 仍返回 data.text
ytd version            # 详细信息，方便反馈问题
ytd version --json     # 程序读取 data 下的字段，不解析展示文本
ytd doctor --json      # 另查第三方组件
```

`data` 公共字段：`name`、`version`、`channel`、`api_version`、`revision`、`platform`、`arch`、`distribution`、`commit`。源码运行时 `distribution=source`，系统和架构取本机值，`commit` 为当前 HEAD（不表示工作区干净），没有 Git 时为 `null`。打包版报告构建时记录的目标和提交，另含 `filename` 及适用的平台版本字段。分发方式表示构建类型，不猜测用户从哪里下载。

## 5. 维护和发布步骤

以下命令在项目根目录执行；Windows 可用 `py -3` 替代 `python3`。工具不会自动提交、打标签、推送或发布。

### 日常开发

```bash
python3 tools/release.py version
python3 tools/release.py check
python3 -m pytest -q
```

`check` 校验文件格式、Python 包版本、CLI 简短版本、详细 JSON 和接口版本；有当前产品标签时必须一致。无标签也可以做开发检查，**不等于可发布**。在已打标签的提交上改了版本，提交新版本后再检查。

Linux 开发试包用 `python3 tools/package_linux.py`，不要求标签。试包的快照放在 `build/dev-metadata/`，标记 `development=true`；DEB 修订后加 `~dev`，便携包扩展名前加 `-dev`，产物只写入 `build/linux-dev/`。正式构建用 `python3 tools/package_linux.py --release --deb-revision 1 --tar-revision 1`，仅构建指定目标，逐个执行与 `metadata` 相同的发布检查，输出到 `dist/linux/`，禁止覆盖正式包。

### 准备新产品版本

```bash
# 按改动选择一条，不是依次执行
python3 tools/release.py bump patch
python3 tools/release.py bump minor
python3 tools/release.py bump major
```

`bump` 只改 `VERSION`，按指定段加一、后续归零并去掉预发布后缀。创建、推进预发布版或将 `1.2.3-rc.1` 转为 `1.2.3` 时直接编辑 `VERSION`，不要用 `bump patch`。检查 `git diff`，补充 `CHANGELOG.md`，发布条目标题使用 `## [完整版本] - YYYY-MM-DD`，包括预发布版。在目标提交上运行开发检查和测试，通过后由维护者创建对应的 Git 标签。

### 发布前强制检查与生成打包信息

```bash
python3 tools/release.py check --release
python3 tools/release.py metadata --platform linux --arch amd64 --distribution deb --revision 1
python3 tools/release.py metadata --platform windows --arch amd64 --distribution zip --revision 1
python3 tools/release.py metadata --platform macos --arch arm64 --distribution tar.gz --revision 1
```

1. `check --release` 额外要求 Git 可用、当前提交有匹配的产品标签、工作区干净且更新记录有对应标题。`metadata` 自动执行相同检查，失败不得继续。不要为通过检查而伪造标签或写死版本。
2. `metadata` 只生成 `build/metadata/<交付文件名>/ytd-build.json`，**不制作安装包**。第二阶段构建程序必须使用该文件中的文件名和平台字段，将快照作为资源放在打包后的 `ytd_version.py` 同级位置，不再打入源码 `VERSION`。不要将快照放入源码 `scripts/` 或手工改写。打包版不读取 Git，也不要求用户保留源码。
3. 第二阶段每个目标都要在对应系统验收：比较 `ytd --version`、`ytd version --json`、快照、文件名、系统包信息或 EXE 文件属性，验证从旧版和预发布版升级。发布时记录各目标修订、随包依赖，生成 `SHA256SUMS` 校验文件。自动构建发布与升级检查属于第三阶段，见 [CLI_ROADMAP.md](CLI_ROADMAP.md)。
