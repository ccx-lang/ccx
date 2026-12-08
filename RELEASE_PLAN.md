# CCX 版本与发布计划

CCX 按版本发布各平台的编译器包。使用者下载解压，或运行一条安装命令后即可编译程序，包括交叉编译到全部目标，不需要仓库源码。版本号和 tag 遵循语义化版本。每个 PR 附带变更片段，发布时汇总为变更记录，按编译器的组成部分列出每项变更的内容、PR 编号和合并日期。[编译器设计](DESIGN.md) · [协作指南](AGENTS.md)

## 目标与范围

| 项目 | 内容 |
| --- | --- |
| 发布包 | 每个版本为 `aarch64-linux-lp64`、`x86-64-linux-lp64`、`riscv64-linux-lp64`、`aarch64-macos-lp64`、`x86-64-macos-lp64` 各发布一个目录包，内含编译器、全部目标描述和构建信息。包内编译器就是该版本 CI 自举出的 Stage 3。 |
| 一键安装 | README 给出 `curl … \| sh` 安装命令，从 GitHub Release 下载当前平台的包，校验 SHA-256 后安装。可指定版本和安装前缀。 |
| 版本与 tag | 版本号遵循 SemVer 2.0，tag 为 `vX.Y.Z`，规则见下文。`ccx --version` 输出版本号。 |
| 变更记录 | 每个 PR 在 `changes/` 下加一个片段，发布时汇总进 `CHANGELOG.md` 并删除片段。PR 编号和日期由工具从合并提交取得。 |

不做的事：

- 发布版不作为后续版本的种子，不定种子兼容规则，CI 也不检查"最新发布版能否构建 `main`"。项目迁移变化大时，这条链容易断开，自举仍按现有流程从宿主版生成种子。发布包附带源码提交、构建参数和摘要，以后需要时可据此复现。
- Windows 包和 PowerShell 安装脚本等 Windows 宿主运行时完成后再加。
- 不接入 Homebrew、apt 等包管理器，不做 macOS 公证。
- 1.0 之前不承诺兼容，规则见下文。

不可接受的结果：发布包内的编译器与 CI 验证过的 Stage 3 不是同一份字节；安装脚本在校验失败或下载不完整时仍然安装；已发布的 tag 或发布文件被移动、替换。

## 版本号

版本号格式为 `MAJOR.MINOR.PATCH`，预发布版本追加 `-rc.N`，例如 `0.2.0-rc.1`。

| 阶段 | 递增 MINOR | 递增 PATCH |
| --- | --- | --- |
| 1.0 之前 | 有不兼容变更或新增功能 | 只有修复 |
| 1.0 之后 | 新增功能，保持兼容（不兼容变更递增 MAJOR） | 只有修复 |

以下变化视为不兼容：已接受的源码被拒绝或含义改变，命令行选项、输出路径约定或退出状态改变，目标描述语法、构建清单格式、对象文件、模块缓存或 C ABI 数据布局改变，`ccx test` 的选项、结果分类或报告格式改变。只影响诊断措辞或性能的变化不计入。

版本号写在源码中，例如模块 `ccx.version` 导出的字符串常量。`main` 在两次发布之间使用 `X.Y.Z-dev`，其中 `X.Y.Z` 是预计的下一版本。发布 PR 去掉 `-dev`，发布后的第一个 PR 把版本改为下一个 MINOR 加 `-dev`。下一版只有修复时，发布 PR 可以改用 PATCH 版本号。`ccx --version` 输出 `ccx 0.2.0` 一行并以状态 0 退出。版本信息只来自源码，构建过程不读取 git，因此同一源码的各代编译器仍然逐字节相同。

首个版本为 `0.1.0`，由维护者决定发布时间。

## Tag 规则

- 格式为 `vX.Y.Z` 或 `vX.Y.Z-rc.N`，使用附注 tag，说明写 `CCX X.Y.Z`。
- tag 指向 `main` 上的发布提交，该提交须满足下表中对应的条件。
- tag 由维护者创建并推送。发布后不移动、不删除，发现问题时发布新的 PATCH 版本。
- `-rc.N` 发布为 GitHub 预发布，默认安装只选 latest 正式版。

| 发布提交的条件 | 正式版本 `vX.Y.Z` | 预发布 `vX.Y.Z-rc.N` |
| --- | --- | --- |
| 版本常量 | `X.Y.Z` | `X.Y.Z-rc.N` |
| `changes/` | 没有片段 | 可以有片段，保留到正式版本 |
| `CHANGELOG.md` | 有 `## vX.Y.Z` 小节 | 不为预发布设小节 |
| 发布说明 | 取自 `CHANGELOG.md` 的该小节 | 按 `changelog.py preview` 的格式生成，标题为 `## vX.Y.Z-rc.N` |

`python3 tools/changelog.py verify-release VERSION` 按上表核对当前源码，并输出发布说明。发布准备和发布 PR 的 `verify-release --base` 都检查本地及 `origin`，发现对应 tag 已存在时要求选择新版本。发布工作流在 tag 上运行不带 `--base` 的校验，失败后可在同一 tag 重试。Ruleset 要求 PR 分支与 `main` 同步后才能合并，因此发布 PR 生成变更记录后，若其他 PR 又合入了新片段，发布分支同步后 CI 会报错，需要重新汇总。重新运行 `release X.Y.Z` 保留已汇总的条目和手写概述，并把小节日期更新为当天。

## 发布流程

1. 从 `main` 创建分支 `release/vX.Y.Z` 或 `release/vX.Y.Z-rc.N`，运行 `python3 tools/changelog.py release X.Y.Z`。工具把 `changes/` 中的片段汇总为 `CHANGELOG.md` 的新小节，删除片段，并把版本常量改为 `X.Y.Z`。按片段中是否含"新增"或"不兼容"，工具提示该版本应递增 MINOR 还是 PATCH。需要时可在生成的小节开头手写一段概述，`0.1.0` 用它概括此前已有的能力，因为更早的 PR 没有片段。预发布使用 `release X.Y.Z-rc.N`，工具只改版本常量。提交后按常规 PR 合并，CI 对 `release/` 分支运行 `verify-release`，版本取自分支名。
2. 维护者在合并提交上创建并推送 tag：`git tag -a vX.Y.Z -m "CCX X.Y.Z" COMMIT && git push origin vX.Y.Z`。
3. 推送 tag 触发发布工作流 `.github/workflows/release.yml`：
   - 核对 tag 格式和 tag 提交位于 `main`，再运行 `verify-release`。
   - 以该提交调用可复用的自举工作流，各自举任务另外上传 Stage 3 编译器和 `bootstrap.log`。全部自举任务和 Compare outputs 通过后才继续。Compare outputs 已证明同一目标在各任务中的 Stage 3 相同，x86-64 macOS 取 Rosetta 任务的产物。
   - 打包五个目录包，生成 `SHA256SUMS`，用 `actions/attest-build-provenance` 为包生成构建来源证明。
   - 在对应平台验证最终归档：Linux x86-64 与 AArch64 runner、经 QEMU 运行的 RV64、macOS arm64 与 Intel runner 各取自己的包，在仓库之外解压，运行 `bin/ccx --version`，并用 `--target=` 为本机目标编译、运行一个示例。
   - 创建草稿 Release，上传五个包和 `SHA256SUMS`，再取回草稿的资源清单，核对文件齐全且摘要与 `SHA256SUMS` 一致，然后公开。公开步骤跨 tag 排队，每次按 SemVer 核对已经公开的正式版本。只有更高的正式版本可成为 latest。重跑失败的工作流时只处理该 tag 的草稿，同名 Release 已公开时直接停止，不做任何改动。
4. 发布后的第一个 PR 把版本常量改为下一个 MINOR 加 `-dev`。

PR 的 CI 复用通过自举的产物，演练打包和各平台验证。发布工作流合入默认分支后，可手动为指定提交完成自举、打包和各平台验证。演练只上传 Actions 产物。

首个预发布之前，维护者在仓库设置中启用不可变发布，并新增 Ruleset 保护 `refs/tags/v*`，禁止更新和删除，只允许维护者创建。启用后，公开的 Release 不能再增删资源，tag 也不能移动，因此工作流必须先在草稿中补齐并核对全部资源。[GitHub 不可变发布](https://docs.github.com/en/code-security/how-tos/secure-your-supply-chain/establish-provenance-and-integrity/prevent-release-changes)

## 发布包

资源文件名不含版本号，安装脚本因此可以直接使用 `releases/latest/download/` 地址，不必调用 GitHub API：

```text
ccx-aarch64-linux-lp64.tar.gz
ccx-x86-64-linux-lp64.tar.gz
ccx-riscv64-linux-lp64.tar.gz
ccx-aarch64-macos-lp64.tar.gz
ccx-x86-64-macos-lp64.tar.gz
SHA256SUMS
```

包内顶层目录带版本号：

```text
ccx-0.2.0-aarch64-linux-lp64/
  bin/ccx
  lib/ccx/targets/          全部 *.target、*.target.reloc 和 *.imports
  share/doc/ccx/            README.md、LICENSE、CHANGELOG.md
  BUILDINFO
```

打包工具显式写入归档中的文件属性：`bin/ccx` 为 0755，其他文件为 0644，目录为 0755，属主为 0。Actions 产物下载后普通文件会变成 0644，工具不沿用下载所得的权限。打包逻辑写在 `tools/package_release.py`，发布工作流和本地测试共用。

`BUILDINFO` 是文本文件，记录版本、源码提交、目标、构建清单、自举工具的实际命令行、种子与各阶段的 SHA-256，以及 `bin/ccx` 的 SHA-256。复建需要完整克隆仓库并检出 `BUILDINFO` 中的提交：`make` 构建宿主版时要取出固定的历史提交来生成宿主种子，GitHub 为 tag 生成的源码归档不含这些历史，不能单独用于复建。

## 编译器改动

**`--version`**：输出 `ccx X.Y.Z`，不读取其他参数。

**按安装位置查找目标描述**：`--target=ID` 依次查找：

1. 编译器可执行文件位于发布包的 `bin/`，即上一级目录有 `BUILDINFO` 时，查找 `../lib/ccx/targets/ID.target`；
2. 当前目录的 `targets/ID.target`，即现在的行为。

安装后的编译器优先使用自带的目标描述，因此和同版本的描述格式一致。仓库中的 `./ccx` 和自举输出的各代编译器不在带 `BUILDINFO` 的 `bin/` 中，即使旁边恰好有 `../lib/ccx` 也不读取，仍然使用当前目录的 `targets/`。`--target-file` 和构建清单中的 `target` 路径保持不变。重定位表和导入清单已经按目标描述所在目录查找，不需要改动。

可执行文件路径要解析符号链接，这样指向 `bin/ccx` 的链接也能找到同一个 `lib`。宿主运行时在 Linux 上读取 `/proc/self/exe` 的链接目标，在 macOS 上用 `_NSGetExecutablePath` 后再解析链接，需要时在 `libsystem.imports` 中增加符号。Linux 静态运行时用 `readlinkat` 读取 `/proc/self/exe`，三个 Linux 目标包增加 `SYS_READLINKAT`。取不到路径时直接使用第 2 项。

## 变更记录

每个 PR 在 `changes/` 下增加一个 Markdown 文件，文件名建议使用分支名并把 `/` 换成 `-`。每行一项变更：

```text
- 测试框架 | 修复 | 测试时限从测试程序写下启动记录时算起，新增 `--start-timeout-ms` 限制启动。
- 开发流程 | 改进 | 只改动 Markdown 文件的提交不再需要运行门禁。
```

格式为 `- 部分 | 类型 | 内容`。内容用中文写一句话，面向使用者说明改动后的行为，可以使用代码格式。一个 PR 可以写多行。

| 部分 | 范围 |
| --- | --- |
| 语言 | C 前端、模块、方法、类型检查与诊断 |
| IR 与优化 | 文本 IR、验证器、优化 |
| 代码生成 | 目标包、选指、指令编码、ABI |
| 对象与链接 | ELF、Mach-O、COFF/PE、Wasm 输出，内置链接器，导入清单 |
| 运行时 | 宿主运行时与 Linux 静态运行时 |
| 构建驱动 | 命令行、`ccx build`、缓存、发布包与安装 |
| 测试框架 | `ccx test`、断言、变异测试、覆盖率 |
| 自举 | 自举清单、种子、自举验证工具 |
| 开发流程 | 门禁、CI、开发工具、提交与 PR 规则 |
| 文档 | 只涉及文档的改动 |

| 类型 | 含义 |
| --- | --- |
| 新增 | 新的能力或选项 |
| 改进 | 已有能力的行为、性能或诊断更好 |
| 修复 | 纠正错误行为 |
| 移除 | 去掉能力或选项 |
| 不兼容 | 符合上文不兼容定义的变化 |

`CHANGELOG.md` 按版本倒序排列。每个版本下按上表顺序列出各部分，各项注明类型、PR 链接和合并日期：

```markdown
## v0.2.0（2026-12-20）

### 测试框架

- 修复：测试时限从测试程序写下启动记录时算起，新增 `--start-timeout-ms` 限制启动。（[#9](https://github.com/chinayangxiaowei/ccx/pull/9)，2026-12-07）
```

`tools/changelog.py` 提供三个命令：

| 命令 | 作用 |
| --- | --- |
| `check [--base REF \| --tree TREE]` | 校验所有片段的格式、部分和类型，忽略隐藏文件。给出 `--base` 时与当前分支和该提交的分叉点比较，要求保留已有片段，并至少新增一个片段。`--tree` 改为校验 Git tree 中的片段，供提交钩子检查暂存内容。 |
| `preview` | 按发布格式输出尚未发布的变更。 |
| `release VERSION` | 汇总片段、更新版本常量并删除片段。 |
| `verify-release VERSION [--base REF]` | 验证版本常量、片段和发布记录，并输出发布说明。有基线时，预发布保留片段，正式发布验证版本小节包含基线片段的变更。 |

工具从 `main` 的第一父提交历史中，找到把片段带入 `main` 的合并提交。标题为 `Merge pull request #N from …` 时取 `N`，压缩合并时取标题末尾的 `(#N)`。日期取合并提交的提交日期，按 UTC 计。PR 作者不用手填编号和日期。合并时使用 GitHub 的 merge commit 或 squash merge，保留标题中的 PR 编号。合并时改掉了编号的，工具用 GitHub CLI 查询以该提交合并的 PR，这时需要联网，并在本地登录 `gh` 或在工作流中提供 `GH_TOKEN`。

CI 增加 Change record 任务：在 PR 中运行 `check --base` 对比目标分支，在合并队列中只校验格式。`release/` 开头的分支不要求新增片段。由维护者将此任务加入 `main` 的必需检查，同时在仓库设置和 Ruleset 禁用 Rebase 合并。tests/CI.md 的测试矩阵列出该任务。本地门禁运行工具自身的测试，并校验现有片段的格式。

## 一键安装

README 提供：

```sh
curl -fsSL https://raw.githubusercontent.com/chinayangxiaowei/ccx/main/install.sh | sh
curl -fsSL https://raw.githubusercontent.com/chinayangxiaowei/ccx/main/install.sh | sh -s -- --version v0.2.0 --prefix /usr/local
```

`install.sh` 用 POSIX sh 编写：

- 选项为 `--version`（默认 latest）和 `--prefix`（默认 `$HOME/.local`），也可用环境变量 `CCX_VERSION`、`CCX_PREFIX` 指定。
- 按 `uname -s` 和 `uname -m` 选择目标。Apple Silicon 上经 Rosetta 运行的 shell 也选择 `aarch64-macos-lp64`。不支持的平台报错退出，并列出可用的包。
- 用 `curl` 或 `wget` 下载包和 `SHA256SUMS`，用 `sha256sum` 或 `shasum -a 256` 校验，不符时不改动安装目录。
- 每个版本完整安装在自己的目录 `PREFIX/lib/ccx/X.Y.Z/`，修复已有安装时可使用带 `.repair.*` 后缀的目录，内含该包的 `bin/`、`lib/`、`share/` 和 `BUILDINFO`。`PREFIX/bin/ccx` 是指向当前版本 `bin/ccx` 的符号链接，编译器解析链接后找到同一版本的目标描述。
- 安装新版本的顺序：
  1. 解压到 `PREFIX/lib/ccx/` 下的临时目录；
  2. 用临时目录中编译器的绝对路径运行 `--version`，确认输出该版本，再在同一临时目录中为本机目标编译并运行一个示例。系统临时目录可能禁止执行，下载以外的步骤都在安装前缀下进行；
  3. 把临时目录改名为 `PREFIX/lib/ccx/X.Y.Z/`；
  4. 在 `PREFIX/bin/` 中新建临时符号链接，再用 `mv -f` 改名覆盖 `PREFIX/bin/ccx`，切换是一次原子改名。

  任何一步失败都会删除临时目录并退出，`PREFIX/bin/ccx` 仍指向原来的版本，旧版本的目录也没有改动。
- 每个版本的可执行文件都是新路径上的新文件，从不在原位置覆盖，macOS 不会沿用旧文件的签名缓存。重装同一版本时先装入临时目录并重新验证，内容一致时复用原目录，安装受损时写入独立目录，原子切换前后均保留原目录。Linux 用 `flock`，macOS 用系统自带的 `perl` 调用 `flock(2)` 管理并发安装，因为 `lockf` 到 macOS 15 才接受文件描述符。进程退出后锁自动释放，安装中断后可直接重试。
- 切换成功后保留上一个版本供回退，删除更早的版本目录。`PREFIX/bin/ccx` 已存在且不是指向 `PREFIX/lib/ccx/` 的链接时，脚本报错退出，不覆盖其他程序。
- 安装后运行 `ccx --version` 确认可用。`PREFIX/bin` 不在 `PATH` 中时提示如何添加。
- 下载地址可由 `CCX_DOWNLOAD_URL` 覆盖，测试用 `file://` 地址安装本地生成的包。

用 `curl` 下载的文件没有隔离属性，macOS 会直接运行 CCX 自带签名的程序。浏览器下载的包需要先移除 `com.apple.quarantine` 属性，README 说明这一点。卸载时删除 `PREFIX/bin/ccx` 和 `PREFIX/lib/ccx/`。

## 与其他语言的取舍

| 项目 | 做法 | CCX 的选择 |
| --- | --- | --- |
| Zig | 每个目标一个归档，`lib/` 与可执行文件放在一起，按自身位置查找 | 采用相同的目录布局和查找方式 |
| Rust | 版本写在源码中，`rustc --version` 另附提交和日期 | 版本写在源码中。不嵌入提交，以免构建依赖 git |
| CPython | 每个改动在 `Misc/NEWS.d` 下按模块分类写片段，发布时由 blurb 汇总 | 采用片段方式，按编译器的组成部分分类 |
| towncrier、changesets | 片段文件避免多个 PR 同时修改同一文件 | 同上 |
| Keep a Changelog | 类型分为 Added、Changed、Fixed、Removed 等 | 类型改为新增、改进、修复、移除、不兼容 |
| rustup | `curl … \| sh` 安装脚本，校验后安装 | 采用，脚本只做下载、校验和安装 |

## 实施顺序与验收

在一个 PR 中按以下提交实施。编译器改动风险最高，先单独推送，等 CI 结果出来后再推送其余提交。

| 提交 | 内容 | 验收 |
| --- | --- | --- |
| 1. 版本号与目标查找 | 版本常量、`--version`，按安装位置查找目标描述，Linux 目标包增加 `SYS_READLINKAT`，LANGUAGE.md 的命令行说明 | 把编译器复制到临时前缀的 `bin/`、目标描述复制到 `lib/ccx/targets/`，在其他目录用 `--target=` 为全部八个目标生成产物，并经符号链接调用一次。CI 中三个 Linux 静态 Stage 3 和两个 macOS Stage 3 执行同一检查。 |
| 2. 变更片段与检查 | `tools/changelog.py`、`changes/`、Change record 任务、AGENTS.md 的 PR 规则、tests/CI.md | 测试在临时仓库中构造普通合并和压缩合并，核对 PR 编号、日期、分组和排序，以及缺少片段、部分或类型无效时的报错 |
| 3. 打包与发布工作流 | `tools/package_release.py`、自举工作流上传 Stage 3、`release.yml` 及演练模式，`release/` 分支 CI 运行 `verify-release` | 演练模式对分支提交生成五个包，包内 `bin/ccx` 的摘要与 `bootstrap.log` 中的 Stage 3 一致，`BUILDINFO` 和 `SHA256SUMS` 完整。各平台任务从仓库外解压最终归档，运行 `--version` 并编译、运行示例。`verify-release` 的测试覆盖正式版本和预发布的各项条件 |
| 4. 安装脚本与文档 | `install.sh`、README 安装说明、DESIGN.md「版本与发布」 | 测试用 `file://` 安装本地包，在其他目录运行 `ccx --version` 并编译示例。另测校验和不符、平台不支持、重装同一版本、`PREFIX/bin/ccx` 被其他程序占用，以及升级在验证或切换前失败后旧版本仍能编译 |

合并后，维护者启用不可变发布并保护 `v*` tag，再推送 `v0.1.0-rc.1` 验证真实发布，确认安装脚本能在 Linux 与 macOS 上安装该预发布版本，然后发布 `v0.1.0`。
