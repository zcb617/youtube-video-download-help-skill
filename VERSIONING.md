# ytd 版本与打包

Linux、Windows、macOS 共用根目录的 [VERSION](VERSION)。**同一个包可以自己用，也可以直接上传到 GitHub。** 是否发布由使用者决定，不需要换版本、改文件名或重新打包。

## 打包

在项目根目录执行：

```bash
python3 tools/package_linux.py
```

默认同时生成 DEB 和 TAR.GZ，连同 `SHA256SUMS` 放到 `dist/linux/`。相同文件名会被覆盖。无需 Git 标签、干净工作区或更新日志。编译依赖见 [中文说明](README.zh-CN.md#linux-编译与打包依赖amd64)。

只构建某个包或指定打包修订号时，可使用 `--deb-revision 2` 或 `--tar-revision 2`，也可以同时指定。

## 推送标签自动发布

普通提交和分支推送不会触发打包。要发布时，先提交代码和 `VERSION`，再给要发布的提交打标签。例如，当前在 `main` 分支，`VERSION` 是 `0.1.0`：

```bash
git tag v0.1.0
git push origin main v0.1.0
```

如果代码已经推送，只需推送标签：`git push origin v0.1.0`。只在本地打标签不会触发发布。

[GitHub Actions](.github/workflows/release.yml) 使用标签指向的提交，核对标签是否为 `v` 加该提交的 `VERSION`，然后运行测试，调用同一个 Linux 打包脚本。校验通过后自动创建 GitHub Release，生成发布说明并附上 DEB、TAR.GZ 和 `SHA256SUMS`。无需手动启动工作流，不会自动改版本号。

## 版本号

- **产品版本**：`VERSION` 只写三段数字，例如 `0.1.0`。每段为 `0..65535`，没有多余前导零，按数字比较。打包不改版本号。可直接编辑文件，或用 `python3 tools/release.py bump patch` 将 `0.1.0` 改为 `0.1.1`。`minor` 和 `major` 分别递增中间或第一段，后面的数字归零。
- **接口版本**：由 [scripts/ytd_version.py](scripts/ytd_version.py) 的 `API_VERSION` 单独维护，供调用方判断接口兼容性。
- **打包修订号**：同一产品版本下，各系统、架构和包格式独立计数。源码为 `0`，打包默认 `1`，范围 `1..99`。例如只修改 DEB 的安装脚本时，可把 DEB 修订号改为 `2`，其他包不变。
- **第三方组件版本**：由 `setup` 和 `doctor` 管理，不参与产品版本或包名计算。

## 平台文件名

以产品版本 `0.1.0`、打包修订号 `1` 为例。命名规则集中在 [tools/release.py](tools/release.py) 的 `package_info()`，当前只交付 Linux amd64。Windows 和 macOS 打包暂缓，保留命名规则。

| 目标 | 文件名 | 系统版本 |
| --- | --- | --- |
| Debian / Ubuntu | `ytd_0.1.0-1_amd64.deb` | `0.1.0-1` |
| Linux 解压版 | `ytd-0.1.0-r1-linux-amd64.tar.gz` | 修订号写入文件名 |
| Windows 解压版 | `ytd-0.1.0-r1-windows-amd64.zip` | 文件版本第四段为修订号，即 `0.1.0.1` |
| macOS 解压版 | `ytd-0.1.0-r1-macos-arm64.tar.gz` | 修订号写入文件名 |
| macOS Homebrew | `ytd-0.1.0-r1-macos-homebrew-arm64.tar.gz` | 配方修订为 `revision - 1`，为 `0` 时省略 |

## 查询和检查

```bash
ytd --version                      # 产品版本
ytd version --json                 # 接口版本、打包修订、平台和提交号等
ytd doctor --json                  # 第三方组件
python3 tools/release.py check     # 可选：检查源码、Python 包和 CLI 版本是否一致
```

源码运行时 `distribution=source`。打包时自动生成 `build/metadata/<包名>/ytd-build.json`，放在包内 `ytd_version.py` 旁，不再打入源码 `VERSION`。提交号 `commit` 仅作参考，无法读取时为 `null`。单独生成打包信息可执行：

```bash
python3 tools/release.py metadata --platform linux --arch amd64 --distribution deb --revision 1
```
