# ytd 第二阶段打包方案与验收标准

**状态：Linux 安装版和便携版已支持本地构建，Windows 和 macOS 打包均暂缓。** 进度和实施顺序见 [CLI 路线图](CLI_ROADMAP.md)。本文件规定交付内容和验收方法；版本、修订号和文件名统一以 [VERSIONING.md](VERSIONING.md) 为准。

## 1. 首批交付范围

**首要原则：安装包体积最小化。凡是能在安装时取得的组件，一律不随包分发，Python 也不例外。** 不打入离线安装文件、依赖缓存或模型。能复用的兼容组件不重复下载，非基础功能用到时再准备。用户不需要手动安装 Python、运行 pip 或逐个配置工具。

第二阶段仅交付和验收 Linux `amd64` 两种包。下文 Windows 方案仅保留供后续参考，不作为本阶段完成条件。Linux 安装版由 APT 准备启动器运行库和证书。**业务入口只读用户配置，只有 `setup_completed=1` 才放行，否则直接提示 `ytd setup --yes` 并退出。无论标记为何值，业务入口都不检查依赖。**

| 交付物 | 用户操作 | 升级和卸载 |
| --- | --- | --- |
| Linux 安装版 `.deb` | `sudo apt install ./文件名.deb` 由 APT 安装启动器运行库和证书。安装完成后自动以发起 sudo 的用户身份执行 `ytd setup --yes` | 用 `ytd update` 调用 APT 升级、`sudo apt remove ytd` 卸载 |
| Linux 便携版 `.tar.gz` | 解压后直接运行 `./ytd <业务命令>`，未配置时提示 `./ytd setup --yes`，无需管理员权限 | 用 `./ytd update` 原地更新；卸载时保留用户文件 |
| Windows 安装版 `*-setup.exe`（暂缓） | 安装向导支持选择目录和配置命令搜索路径（`PATH`），经确认后自动准备基础依赖，新终端可运行 `ytd` | 支持覆盖升级、从系统设置卸载；只移除安装器自己添加的路径 |
| Windows 便携版 `.zip`（暂缓） | 解压后直接运行 `.\ytd.exe <业务命令>`，未配置时提示 `.\ytd.exe setup --yes`，也可由工作台调用 | 与 Linux 便携版相同；不修改系统或用户 `PATH`，不写安装注册信息 |

Windows 安装程序和实际执行命令的 `ytd.exe` 是两个文件。安装程序拟采用 Inno Setup 制作。便携版的“便携”指程序目录可以移动，不代表用户配置、密钥和模型随包携带。

Windows、macOS、ARM64 和 Homebrew 暂缓，保留已有版本规则。自动构建发布、自动升级不在本阶段实施。

## 2. 随包内容与安装时机

各平台共用业务代码和依赖要求，不要求携带相同的运行环境。依赖清单记录用途、兼容版本、各平台来源和校验方式，不等于随包文件清单。每种交付物单独写入打包信息。

| 分类 | 内容 | 何时取得 |
| --- | --- | --- |
| 随包 | ytd 自身代码、必要的启动或安装入口、依赖声明、版本和许可信息 | 只放无法延后获取的文件；每个额外随包组件须说明原因和体积 |
| Python 运行环境 | 系统 Python 或独立运行环境 | 由 `setup` 优先复用系统 Python，缺少可用解释器时下载独立 Python |
| 基础依赖 | 业务所需的第三方 Python 库（如 `python-dotenv`、`yt-dlp-ejs`）、yt-dlp、兼容的 JavaScript 运行环境、FFmpeg、FFprobe | 不随包。由 `setup` 复用或补齐；DEB 和 Windows 安装版自动调用，便携版由用户运行 `ytd setup --yes` |
| 可选组件 | faster-whisper、魔搭下载组件、验证服务、显卡加速组件 | 不随包，不在基础安装时下载；仅在选择对应功能并确认后准备 |
| 模型权重 | 语音识别模型 | 不随包，不在基础安装时下载；按第 3 节复用公共缓存 |

### 各种包如何启动安装

- **Linux 安装版**：`.deb` 不内置 Python、第三方库或外部工具。`Depends` 只列 C++ 启动器链接的系统库和 `ca-certificates`，不加版本条件。APT 不检查发行版或工具版本。安装或升级到 `configure` 步骤时，[安装后脚本](tools/deb/postinst) 以发起 sudo 的普通用户身份自动执行 `/usr/bin/ytd setup --yes`，由它复用或补装 Python、`python-dotenv`、`yt-dlp-ejs`、yt-dlp、FFmpeg（含 FFprobe）和 Node.js。无法确定普通用户或配置失败时只提示用户自行执行 `ytd setup --yes`，不在 root 账户下配置，不影响 DEB 安装结果。
- **Windows 安装版**：安装向导本身不依赖 Python。经确认后以运行用户身份调用同一个 `ytd setup --yes`，不另写一套组件查找和安装逻辑。向导可将 ytd 自身的目录加入用户 `PATH`，不把 Python 和第三方工具目录加进去。
- **两种便携版**：轻量入口不依赖 Python。未配置时直接提示执行 `setup --yes`，不查找 Python；已配置时直接启动既定运行环境。即使没有 Python，也必须能独立执行 `setup --yes`。

### C++ 启动入口与 Python 分工

打包版只把根目录 [ytd](ytd) 的启动职责交给 C++，不重写 [Python CLI](scripts/ytd_cli.py)。Linux 的命令入口为 `ytd`（DEB 安装到 `/usr/bin/ytd`），Windows 为程序安装目录中的 `ytd.exe`。便携版入口位于解压目录。启动器按自身位置和打包布局定位业务脚本，不依赖调用者的工作目录。

| 调用 | C++ 启动器负责 | Python 负责 |
| --- | --- | --- |
| `setup` | 没有 Python 也能启动；选择或准备解释器，执行安装流程，成功后保存配置 | 解释器就绪后复用 [ytd_deps.py](scripts/ytd_deps.py) 准备其余组件，返回实际路径和结果 |
| `doctor` | 独立诊断；没有 Python 也能报告缺失，不安装 | 在可用的解释器下检查库、外部工具和功能 |
| 帮助、版本 | 未配置时也能显示，使用构建时生成的帮助和版本信息 | 构建时沿用现有命令定义和版本规则 |
| 业务命令 | 只判断配置标记，放行后启动已选定的 Python，透传参数、输出、错误和退出码 | 继续解析业务参数、校验输入、调度业务、生成文本或 JSON |

C++ 不维护业务命令和参数清单。新增 Python 业务命令不需要同步修改启动器。`setup()` 和 `check_environment()` 是两个独立函数；业务入口不调用 `setup()`，`setup()` 也不因完成标记为 `1` 而跳过实际检查。

### setup 如何查找和准备组件

**查找系统已有的可执行程序只认调用进程继承的 `PATH`。不在 `PATH` 中就视为未安装。** 这条规则同样适用于 Python、yt-dlp、FFmpeg、FFprobe 和 Node.js。不得查询注册表、调用 `py -0p` 枚举解释器、猜测常用安装目录或扫描磁盘。Python 库在选定的解释器中检查，不通过 `PATH` 查找；模型仍按第 3 节处理。

1. **查找系统程序**：读取当前 `PATH`，Linux 按 `:`、Windows 按 `;` 拆分。按目录顺序在每个目录中直接匹配下表中的文件名，不递归，不额外搜索当前工作目录。以候选文件的绝对路径执行验证，选第一个可运行且满足依赖清单要求的版本。候选不可用就继续看下一个；`PATH` 为空或没有合格项即判定系统未提供。

   | 组件 | Linux 文件名 | Windows 文件名 | 验证内容 |
   | --- | --- | --- | --- |
   | Python | `python3`、`python` | `python.exe`、`python3.exe` | 能运行脚本并报告兼容版本和实际解释器路径 `sys.executable` |
   | yt-dlp | `yt-dlp` | `yt-dlp.exe` | `--version` |
   | FFmpeg、FFprobe | `ffmpeg`、`ffprobe` | `ffmpeg.exe`、`ffprobe.exe` | 分别执行 `-version`，另验 FFmpeg 的字幕烧录能力 |
   | Node.js | `node` | `node.exe` | `--version` 与下载组件要求匹配 |

2. **准备 Python**：系统命中时复用，记为 `system`。未命中时由 C++ 按依赖清单选取对应平台和架构的独立 Python，下载、校验、解压到当前用户数据目录下的 `runtime/python/`，验证后记为 `managed`。重复执行时可直接验证上次安装记录中由 ytd 自己管理的文件并复用；这是已知安装记录，不是扩大系统搜索范围。不沿用已经不在 `PATH` 中的旧 `system` 路径。
3. **确定业务解释器**：系统 Python 已具备所需库时直接使用。需要单独安装 Python 库时，用选中的解释器在用户数据目录创建或复用 `venv/`，以该环境的 Python 执行 `-m pip`，不调用裸 `pip`，不修改系统 Python。`runtime.python` 始终记录**最终运行 CLI 的解释器**，不得把隔离环境的启动路径解析回基础解释器。
4. **准备其余组件**：用 `runtime.python` 调用 Python 安装逻辑。外部工具按步骤 1 查找；系统未提供时复用 ytd 自己已安装的兼容组件或下载安装缺失项。分别记录最终选择的绝对路径。可选组件只有显式选择才准备。`ytd setup` 不带 `--yes` 时只列计划，即使缺 Python 也不下载、不创建环境、不写配置。
5. **保存结果**：安装、验证均成功后才一次写入路径与完成标记。再次执行 `setup --yes` 可以更新已失效的路径，不要求先清除标记。

### 业务入口只读配置标记

各平台的查询、列表、下载、剪辑、字幕和转写命令共用一个入口。入口首先调用 `check_environment()`，只读第 3 节中当前用户 `config.ini` 的 `setup_completed`。**标记表示用户已完成配置，不保证依赖仍然存在。**

```text
如果 setup_completed 不是 1（含文件或属性不存在）：
    提示“请先执行 ytd setup --yes”并退出，退出码为 3
否则：
    Linux 安装版和解压版调用独立的 check_update()，读取版本提醒，不等待联网结果
    用 config.ini 中 runtime.python 的绝对路径启动现有 Python CLI，返回实际结果或错误信息
```

无论标记是什么值，入口和业务函数都不做依赖预检，不扫描已安装组件、不探测依赖版本、不调用 `doctor` 或 `setup`。实际转写时仍按第 3 节加载模型。

- **未配置**：文件或属性缺失、值为 `0` 或无效时，即使系统已装齐依赖也不进入业务。`--json` 沿用 `MISSING_DEPENDENCY`，将配置提示写入 `error.message`。
- **已配置**：例如 `setup_completed=1` 后用户删除了 FFmpeg，`ytd clip` 仍直接尝试剪辑。调用失败时返回实际错误，`--json` 将具体原因写入 `error.message`，不能用“请先执行 ytd setup --yes”替换。不得重新扫描、自动安装、重试或重置标记。

### 配置写入与运行时调用

以下为同一台 Windows 机器在两种情况下的写入示例。`python.source` 和 `python.executable` 说明基础解释器从哪里来；业务启动只使用 `runtime.python`，不再按来源做判断。

| 写入 `config.ini` 的键 | `PATH` 中已有可用 Python，另建隔离环境 | `PATH` 中没有可用 Python，下载独立运行环境并建隔离环境 |
| --- | --- | --- |
| `python.source` | `system` | `managed` |
| `python.executable` | `D:\Python312\python.exe` | `C:\Users\Li\AppData\Local\ytd\runtime\python\python.exe` |
| `runtime.python` | `C:\Users\Li\AppData\Local\ytd\venv\Scripts\python.exe` | `C:\Users\Li\AppData\Local\ytd\venv\Scripts\python.exe` |
| `setup.setup_completed` | `1` | `1` |

Linux DEB 直接使用系统解释器时，完整配置示例如下。示例路径是安装时的实际结果，不是查找目录或默认值。

```ini
[setup]
setup_completed=1

[python]
source=system
executable=/usr/bin/python3

[runtime]
python=/usr/bin/python3
yt_dlp=/usr/bin/yt-dlp
ffmpeg=/usr/bin/ffmpeg
ffprobe=/usr/bin/ffprobe
node=/usr/bin/node
```

- **写入**：`setup` 只修改当前用户的 `config.ini`，不保存整份 `PATH`，不改系统或用户的永久环境变量。保留无关配置，先写临时文件再原子替换；失败保留上次成功配置。
- **调用**：放行后，C++ 使用 `runtime.python` 和打包内 Python 入口脚本的绝对路径，逐项传递原始业务参数，不拼接命令字符串、不切换工作目录。Linux 使用 `execve`，Windows 使用 `CreateProcessW` 并处理参数引号。保留标准输出、标准错误、退出码，不二次封装 JSON。
- **子进程环境**：Python 和直接调用的外部工具使用保存的绝对路径。对工具内部按名字调用的程序，将已选工具的目录去重后放在本次继承的 `PATH` 前面，仅传给子进程，Linux 用 `:`、Windows 用 `;`。Python 再调用转写脚本时沿用 `sys.executable`。不需要激活隔离环境，不设置全局 `PYTHONHOME` 或 `PYTHONPATH`。

### 谁能写入完成标记

`setup`、`doctor`、帮助和版本查询不受标记拦截。`ytd setup --yes` 成功后才在当前用户的配置文件中写入 `setup_completed=1`，保留其他配置。即使无需安装任何组件，也要写入成功标记。安装向导如需完成用户配置，须以当前用户身份调用同一流程，不得仅凭安装成功代写标记。

`ytd setup` 仅预览，`ytd doctor` 仅诊断。预览、诊断、取消或失败均不改动标记。

### 共同要求

- **诊断和安装**：`doctor` 报告已配置路径的实际状态，不能以另一份工具正常运行掩盖原路径失效。诊断和安装需要发现系统组件时均遵守上述 `PATH` 规则。
- **准备依赖**：`doctor` 只检查，`setup` 默认只列计划，`setup --yes` 才执行。安装向导与命令行复用同一套检查和准备逻辑。系统依赖交给包管理器；其他组件从可信来源下载、校验后放到运行用户的组件目录，不修改系统 Python，不在管理员账户下替普通用户安装个人组件。
- **安装失败处理**：网络中断或校验失败时，保留已就绪组件，报告缺失项和重试命令。普通业务命令不安装软件或提权。
- **命令兼容**：保留命令参数、默认行为、退出码和 `--json` 单份输出。是否获取字幕、是否缺字幕时转写、用哪个模型或下载源，仍由调用者决定。

## 3. 程序、用户数据与共享模型分开

程序目录与用户数据分开。系统包管理器提供的运行环境和工具留在系统位置，不复制进程序目录。安装后按只读目录使用，不把用户配置、凭据、下载的视频或开发机 `.env` 打进包中。

| 数据 | Linux | Windows |
| --- | --- | --- |
| 用户配置文件 | `~/.config/ytd/config.ini`（设置了 `XDG_CONFIG_HOME` 时用其下的 `ytd/config.ini`） | `%APPDATA%\ytd\config.ini` |
| 用户级基础依赖及可选组件 | `~/.local/share/ytd/` | `%LOCALAPPDATA%\ytd\` 下的组件目录 |
| ytd 自身临时缓存 | `~/.cache/ytd/` | `%LOCALAPPDATA%\ytd\Cache\` |

Linux 尊重用户设置的配置、数据和缓存根目录。升级保留配置和兼容的扩展；扩展兼容性在升级或主动诊断时检查，不在每次启动时检查。以上目录**不存储模型权重**。

### 模型权重属于公共缓存

各平台统一复用 [模型查找实现](scripts/whisper_cache.py)，不得在启动器或安装器中另起一套下载逻辑。

1. 指定 `--model-path` 时只用该目录，缺失或不完整就报错，不改用其他模型。按名称查找时，先查 Hugging Face，再查魔搭（ModelScope），兼容魔搭新旧缓存布局。只复用与 faster-whisper 格式匹配且必要文件齐全的权重。
2. 沿用**运行用户**的 `HF_HOME`、`HF_HUB_CACHE`、`MODELSCOPE_CACHE` 和平台默认目录。不改写这些设置，不使用安装管理员的缓存，不私建模型目录，不复制权重。只读取魔搭缓存无需安装其下载组件。
3. `--source` 只选择下载平台，不限制本地查找。两边均未命中且调用者允许下载时，才由对应平台写入标准缓存，供其他软件复用。`doctor`、单独转写、`--local-only` 和未确认的 `setup` 不下载模型。
4. 安装、升级、卸载和删除便携版时，不得迁移或清理任何公共模型缓存。命令示例见 [中文说明](README.zh-CN.md#复用已有的语音模型)。

## 4. 构建与发布边界

Linux amd64 构建需要 CMake 3.18+、C++17、Python 3.10+、pkg-config 和 libcurl、libarchive、OpenSSL、JSON-GLib 1.6+ 开发文件；制作 DEB 还需 `dpkg-dev`。执行 `python3 tools/package_linux.py`，两个包及 `SHA256SUMS` 输出到 `dist/linux/`。单独构建可指定 `--deb-revision 1` 或 `--tar-revision 1`。同名文件会被覆盖。

- **Windows 打包（暂缓）**：当前 [发布工具](tools/release.py) 的 Windows 分发方式只支持 ZIP。恢复 Windows 打包时再更新版本规范、工具和测试，新增安装版映射（预期文件名示例 `ytd-1.2.3-r1-windows-amd64-setup.exe`）。安装版与 ZIP 共用产品版本、接口版本和 Windows 数字版本转换规则，但独立计打包修订号。
- **打包信息**：各平台共用 `VERSION`，自动生成各自的 `ytd-build.json` 并放在包内 `ytd_version.py` 同级。打包不要求 Git 标签、干净工作区或更新日志。

## 5. 交付验收

以下清单只针对 Linux amd64 的 DEB 和 TAR.GZ。已有启动器和脚本测试不代表成品包已全部验收。每种包单独记录系统版本、架构、打包修订号、依赖版本、实测结果和限制。

- [ ] 检查两种 Linux 包的实际文件，记录包体积、补齐基础依赖的额外下载量和安装后占用，三者分开统计。确认没有夹带第三方业务依赖的离线安装文件、转写组件或模型。
- [ ] 检查 `.deb` 文件列表和依赖声明，确认不含第三方运行环境。依赖只写包名，`apt install` 能安装即通过。另验自动 `setup` 使用普通用户身份，失败时提示重试且不影响 DEB 安装结果。
- [ ] 用受控的 `PATH` 验证：有多个版本时选首个兼容版本；只有 `PATH` 外存在 Python、FFmpeg 等工具时判定系统未提供，不搜索其他位置。分别验证 `system`、`managed` 的基础路径和最终业务路径；重复执行不重新下载已准备的兼容组件。
- [ ] 配置成功后更换 `PATH` 顺序，验证仍由记录的 `runtime.python` 启动，原始参数、工作目录、输出和退出码不变，父进程环境不变。删除已记录的解释器后直接返回启动错误，不回退到另一份 Python。模拟安装失败，确认原配置完整保留。
- [ ] 分别模拟配置文件不存在、属性缺失、值为 `0` 和无效值。即便已装齐依赖，每个业务命令也只提示 `ytd setup --yes` 并退出；依赖预检次数和业务函数调用次数均为 **0**。验证退出码和 JSON。
- [ ] `setup --yes` 成功写入 `setup_completed=1` 后，在新进程中验证各业务命令的依赖预检调用次数为 **0**。移除 FFmpeg 后执行 `ytd clip`，验证已进入剪辑流程，文本和 JSON 均返回实际错误而非未配置提示，无自动重扫或修复，标记仍为 `1`。
- [ ] 验证无标记时仍可使用帮助、版本、`doctor` 和 `setup`。预览、诊断、取消或失败不改变原标记；依赖已齐全时 `setup --yes` 也能成功写入 `1`。
- [ ] Linux 便携版在未预装 Python 的机器上验证启动入口可查看并执行准备计划。验证下载中断可重试，重复执行不重复下载，基础安装不拉取可选组件。
- [ ] 在没有开发环境的干净系统上安装或解压，从项目目录外启动。覆盖中文及带空格的目录，移动便携目录后仍可运行。Linux 便携版至少实测一种非 Debian 系发行版，注明最低系统库要求。
- [ ] 比对 `--version`、`version --json`、快照、文件名及 DEB 包信息。验证旧版到新版及同产品版本打包修订升级。
- [ ] 验证查询、列表、基础下载、剪辑、字幕提取、合并和烧录。由工作台或测试程序检查成功、参数错误、依赖缺失和执行失败时的 JSON 与退出码。
- [ ] 准备好转写组件后，分别只预置 Hugging Face、只预置魔搭、两边都有、第一份不完整和自定义缓存目录。断网检查 `doctor --json` 的 `checks.model` 来源和路径，并实际转写；不得复制权重或重复下载。
- [ ] 两边都缺失时，验证只用本地模型会报错且不下载；确认下载后，验证所选平台的标准缓存可由另一种交付物直接复用。已有字幕时不触发自动转写。
- [ ] 安装版验证升级、卸载、重装和命令路径清理；便携版验证替换和删除程序目录。检查原有配置、视频及共享权重未丢失，重装后仍能直接复用模型。
