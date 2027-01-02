# ytd 接入 B 站设计方案

状态：阶段一、二已实现；阶段三的单视频 `--transcript-only` 已实现，待用户验收。弹幕导出、整套分 P/合集批量下载仍未实施。本次不改变版本号或发布。

## 1. 目标与现状

沿用 `info`、`download`、`channel`、`list`，根据网址自动识别平台。不增加 `ytd bilibili` 子命令或 `--platform` 参数，也不另写下载器。对调用方而言，换一个网址即可沿用原来的命令、参数和结果字段。

现有实现：`bilibili.py` 负责资源、安全短链、身份和公开图片校验，`download_video.py` 提供视频、分 P、资料与列表；平台凭证互相隔离。阶段三新增 `bilibili_transcript.py`，复用 YouTube 逐字稿的受控下载、临时目录、信号取消及本地 Whisper 流程，不重复实现下载器。

B 站解析器只有在请求字幕时才查询列表，实际 SRT 常以内联 `data` 返回；仅查询普通元数据会漏掉已有字幕。逐字稿查询启用字幕但保持 `--simulate`；字幕提取失败时重新取得不带字幕的单视频元数据，确认身份后尝试纯音频，不把登录限制误判为永久无字幕。

## 2. 命令和网址

```bash
VIDEO='https://www.bilibili.com/video/BV1xx411c7mD/'
SPACE='https://space.bilibili.com/123456'

ytd info "$VIDEO" --json
ytd download "$VIDEO" -o ./downloads
ytd download "$VIDEO" --cookies ./bilibili.txt --auto-transcribe --gpu
ytd download "$VIDEO" --transcript-only -m base --cpu -o ./notes --json
ytd download 'https://www.bilibili.com/video/BVxxxxxxxxxx/?p=2' --no-subtitles
ytd channel "$SPACE" --json
ytd list "$SPACE" --limit 20 --json
```

多 P 示例中的 BV 号和空间示例中的用户编号需替换为实际值。带查询参数的网址应加引号。

| 网址类型 | 允许的命令 | 约定 |
|---|---|---|
| B 站普通视频 `/video/BV…`、`/video/av…` | `info`、`download` | 每次只处理一个视频或一个分 P |
| 多 P 视频 `?p=N` | `info`、`download` | 不指定取第 1 P；指定则只取第 N P，非法或越界报错，不退回第 1 P |
| UP 主空间 `space.bilibili.com/用户编号` 及投稿页 | `channel`、`list` | 分别返回 UP 主资料和公开投稿 |
| B 站合集、系列页 | `list` | 只列条目，不批量下载；支持的具体网址以实测样例为准 |
| `b23.tv` 分享短链 | 按最终网址决定 | 先解析跳转，再按上述规则分派；无法确认目标时提示粘贴完整网址 |

只按解析后的主机名及路径判定平台和资源类型，不按网址中是否包含 `bilibili.com` 判断。短链解析不带登录凭证，限制跳转次数，逐跳校验目标，只接受已支持的 B 站域名和安全连接。无关网站保留原通用下载逻辑，不获得任何平台凭证。

## 3. 下载和字幕

沿用现有清晰度上限、音视频合并、输出目录、代理和限速规则。只选择当前账号可访问的格式，不承诺指定画质。单视频下载禁止展开整套分 P 或合集；`info` 仅枚举分 P 元数据目录，不逐 P 解析媒体。以实际解析的稿件编号和分 P 标识区分文件，确保同一稿件的不同分 P 不会互相覆盖或串用字幕。

| 下载选项 | B 站目标行为 |
|---|---|
| 不指定 | 尝试中英文平台字幕；默认不转写，沿用 `AUTO_TRANSCRIBE` 配置 |
| `--no-subtitles` | 只下载视频，不取、不生成、不返回字幕 |
| `--no-transcribe` | 获取平台字幕，没有则只保留视频 |
| `--auto-transcribe` | 仅在视频已下载且没有可用字幕时调用现有语音识别流程，支持 `--gpu`、`--cpu` 和本地模型等现有参数 |
| `--transcript-only` | 已支持 B 站单视频：有效平台字幕直接交付，否则仅下载一条确认的纯音频并本地转写，绝不下载视频画面；只用本地模型、不自动安装 |

字幕处理顺序：

1. 按 B 站实际返回的语言标识筛选人工和自动字幕，优先中文，其次英文；同语言优先人工。**弹幕不是字幕**，不参与选择，也不能阻止转写。
2. 只认本次任务、当前分 P 的有效字幕。将 SRT 统一转换为 UTF-8 VTT，保留起止时间、换行和文本；用现有分析、截取命令验证可读性。转换使用临时文件，成功后再写入目标路径。
3. 首选字幕路径写入 `subtitle_path`。无字幕、字幕需登录或转换失败时给出准确提示，保留已下载视频；按上表决定是否转写。已有可用字幕时不加载模型、不探测显卡。
4. 视频下载失败不转写。转写失败沿用现有错误处理，明确视频已保存及其路径。提示信息不得污染 `--json` 输出。

## 4. 登录凭证

`info`、`download`、`channel`、`list` 共用 `--cookies FILE`。配置文件仍为 `~/.config/ytd/config.ini`，沿用当前配置目录解析规则。

```ini
[youtube]
cookies = youtube.txt

[bilibili]
cookies = bilibili.txt
```

- 优先级：命令行 > 当前平台配置 > 当前平台环境变量 > 匿名访问。B 站新增 `BILIBILI_COOKIES_PATH`，YouTube 保持 `YOUTUBE_COOKIES_PATH`。
- 配置内相对路径以配置目录为准，命令行和环境变量以当前工作目录为准，支持 `~`。显式指定的文件不存在或不可读时直接报错，不回退到其他来源。
- 只读取当前平台的配置，不跨平台回退。B 站请求不使用 YouTube 专用令牌服务和播放器参数。日志、错误和 JSON 不输出凭证内容或带签名的媒体直链。
- 登录失效、权限不足、访问频繁和网络失败应按可识别的原因分别提示。只有字幕不可用时，不将已成功的视频下载判为失败。

## 5. 返回结果与兼容性

沿用 `YTD_AI.md` 定义的 JSON 外层结构、字段名、类型及退出码。平台未提供的可选值返回 `null`，不编造数据。

可识别的 B 站资源错误通过 `BilibiliError.code` 输出为 `error.detail`，外层仍为 `EXECUTION_FAILED`、退出码仍为 `1`：`video_unavailable` 对应 `-404`/`404`、不存在或已删除；`private_or_members_only` 对应 `-403`/`403`/`451` 或权限不足；`unsupported_video` 对应已确认的非普通投稿。`info` 利用已有 view 响应（不增加请求），非空 `redirect_url` 路径不是 `/video/` 时拒绝番剧、电影或课堂等内容；`is_upower_exclusive is True` 且无 `is_upower_play` 权限时拒绝充电专属，有完整观看权限则继续。接口只返回 `-404` 时仅报告不可用，不猜测是否为课堂。逐字稿元数据沿用前两项细分；仅登录失效或访问频繁拦截使用 `metadata_restricted`，其余保持 `metadata_failed`。其他未识别错误不新增细分码，提示仍脱敏；`list` 继续完全交由 yt-dlp，不自行爬取或过滤投稿。

| 命令 | 映射规则 |
|---|---|
| `info` | 现有标题、时长、`webpage_url` 仍对应当前 P，网址保留 `p`。新增只读 `part_count`（正整数）和完整升序 `parts`（长度严格等于总数），YouTube/其他平台二者为 `null`；多 P 文本显示 `分 P：共 N 集` |
| `download` | 保持 `video_path`、`subtitle_path`、`title`、`duration`、`file_size`、`video_id`；路径为绝对路径，无字幕返回 `null` |
| `channel` | 用户编号、昵称、空间网址、头像、头图、简介、粉丝数依次对应 `channelId`、`channelName`、`channelUrl`、`avatarUrl`、`bannerUrl`、`description`、`subscriberCount` |
| `list` | 保持 `url`、`count`、`entries` 和原条目结构；按平台顺序列出，遵守 `--limit`，`count` 为实际条数；条目网址可交给 `info` 或 `download`，但不保证是普通投稿或当前账号可访问 |

`parts` 每项包含 `part`（1 起正整数）、`title`（优先各 P 自身标题，缺失或空白时回退稿件总标题，仍不可用则报错）、`duration`（非负秒数，未知/无效为 `null`）、`url`（`https://www.bilibili.com/video/<实际BV号>?p=<part>`）。普通单 P 也返回 `part_count: 1` 和一项 `parts`。一次官方 view 元数据查询取得 BV、全部 pages，并验证 BV/av 身份、总数、序号完整性与请求 P 范围；仅另查当前 P 的既有元数据，不为其他 P 拉详情，不获取音视频流、封面或字幕文件。合法目录的越界 P 返回退出码 2（`INVALID_ARGUMENT`），目录畸形/身份不符返回执行错误，不伪装成单 P 成功。下载/逐字稿路径及其原有边界校验不变。

复用既有辅助请求的 Cookie 加载、错误分类与脱敏规则。B 站短链、UP 主资料及 `info` 分 P 目录查询仅支持 HTTP(S) 代理；视频下载和列表保持原有代理行为。

`channel` 先验证底层能否稳定取得 UP 主资料，不能把视频封面当头像，也不能拼接 YouTube 网址。若连用户身份都无法确认，明确报错；是否补充 B 站公开资料接口，待实测后决定。列表请求失败不能伪装成空列表。

## 6. 实施顺序

| 阶段 | 工作内容 | 主要文件 |
|---|---|---|
| 一：单视频闭环 | 平台和资源识别、分 P、短链、独立凭证、信息查询、下载、字幕转换、缺字幕转写 | `scripts/utils.py`、`scripts/ytd_cli.py`、`scripts/download_video.py`，新增 `scripts/bilibili.py` 存放 B 站特有逻辑 |
| 二：UP 主与合集 | 验证真实返回字段和网址形式，适配 `channel`、`list`，拆除这两条命令中写死的 YouTube 网址拼接 | `scripts/bilibili.py`、`scripts/download_video.py`、`scripts/ytd_cli.py` |
| 三：单视频逐字稿 | 已实现 `--transcript-only`；字幕优先，纯音频校验后本地转写，统一 TXT/JSON 与退出码 | `scripts/bilibili_transcript.py`、`scripts/youtube_transcript.py`、`scripts/whisper_gpu.py`、CLI 与测试；弹幕导出和批量下载不在本次范围 |

每阶段同步更新中文命令帮助、`YTD_AI.md`、`README.zh-CN.md` 及对应测试。复用现有 yt-dlp 和 FFmpeg，不改 C++ 启动器、安装流程和业务入口依赖检查规则。新增脚本需验证已进入安装包。

### 阶段三接口与边界

- 支持现有 BV/av、`?p=N`、安全分享短链；空间/合集/系列及非法、越界分 P 返回退出码 2。多 P 校验与普通下载共用逻辑，绝不偷偷改取第 1 P。
- 字幕优先中文、其次英文，同语言人工优先；支持内联或远程 SRT/VTT/JSON。弹幕、空文件、仅文件头、空正文、无效或越界时间轴均不能阻止纯音频兜底。有有效字幕时不下载音视频、不加载模型、不探测显卡。
- 只向下载器提交一条已确认 `vcodec=none` 且有音频编码的直连格式，不传网页或视频格式，不重新提取媒体。下载失败或不完整即报错；本地校验单音轨和时长后调用原有 Whisper，保留 VAD、尾部漏人声检查与时间戳收敛。
- 支持 `-o`、`-m/--model`、`--model-path`、`--cpu`、`--gpu`、`--min-memory`、`--local-only`、`--cookies`、`--json`。默认只用本地模型，不下载模型、不自动装软件；拒绝 `--language`、`--source`。凭证优先级和平台隔离与前述一致。
- 输出 `text`、`segments[{text,startMs,endMs}]`、`language`、`source=manual/automatic/whisper`、`transcript_path`、`transcript_json_path` 及视频/UP 主信息。UP 主 `channelId` 是数字 UID 字符串；缺失的可选字段为 `null`，不补零，封面走 `image_url` 校验。
- 第 1 P 的 `videoId` 与文件主体为 `<BV号>`，第 N P（N>1）为 `<BV号>_p<N>`；av 入口也转换为确认过的实际 BV 号。规范 `url` 始终保留实际 `?p=N`。TXT/JSON 用 UTF-8、不覆盖同名文件，JSON 文件等于成功外层的 `data`。
- 沿用退出码 0/1/2/3/130 和统一 JSON；错误细节如 `no_audio_only`、`audio_incomplete`、`transcription_failed`、`transcription_incomplete`、`model_unavailable`、`dependency_unavailable`、`metadata_restricted`。日志、错误、结果不回显凭证或签名媒体直链。
- 临时字幕/音频放在独立任务目录，成功、失败、SIGINT/SIGTERM 均清理；强制终止留下的同用户失活任务在后续执行时回收。产物写入也使用独立暂存目录，避免竞争覆盖。
- Linux 安装包通过 CMake 的 `scripts/*.py` 收集新增模块，DEB/TAR.GZ 共用此安装布局；未修改启动器、安装依赖策略、版本号或发布规则。实测和测试证据见 `BILIBILI_TRANSCRIPT_VALIDATION.md`。

## 7. 验收清单

自动化测试放在 `tests/test_ytd_cli.py`、`tests/test_download_video.py` 和新增的 `tests/test_bilibili.py`。用脱敏样例模拟平台响应，真实联网验证单独记录，不把账号凭证或受时效影响的直链提交到仓库。

- [ ] 普通 BV、av、分享短链可查询和下载；伪造域名、跨站跳转不会取得 B 站凭证。
- [ ] 同一多 P 稿件分别下载第 1、2 P，核对时长、文件名和字幕；非法分 P 不产生错误视频。
- [ ] 匿名及登录两种场景验证凭证优先级、路径规则、无效文件和平台隔离；B 站不调用 YouTube 令牌服务。
- [ ] 有人工字幕、只有自动字幕、只有弹幕、无字幕、字幕需登录、转换失败分别验证四种下载策略；转写只在需要时执行。
- [ ] 实际下载一段有权使用的视频，检查文件可播放、音视频轨道和时长；返回的 VTT 可直接用于 `subtitle analyze` 和 `subtitle extract`。
- [ ] UP 主资料、投稿、合集、系列分别验证字段、顺序、数量上限、空列表与访问失败；条目网址可二次使用。
- [ ] 回归 YouTube 下载、登录、逐字稿及其他网站通用下载；验证源码和 Linux 安装包中的命令行为一致。
