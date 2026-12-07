# CI 测试矩阵

目标为 `main` 的 Pull Request、推送到 `main` 以及合并队列都会触发 [CI](../.github/workflows/ci.yml)。同一分支有新推送时，CI 取消旧的运行。CI 调用可复用的 [Bootstrap](../.github/workflows/bootstrap.yml) 工作流重建被测提交。[Bootstrap each commit](../.github/workflows/bootstrap-commits.yml) 需要手动运行 `gh workflow run bootstrap-commits.yml -f head=BRANCH`。它对分支相对 `main` 新增的 1 到 20 个提交逐一运行 Bootstrap 的五个任务。修改工作流、开发门禁或自举验证工具时，同步更新本表。

| 检查 | 工作流 | Runner | 平台与执行方式 | 内容 | 超时 | 上传产物 |
| --- | --- | --- | --- | --- | --- | --- |
| Linux quality | CI | `ubuntu-24.04-arm` | AArch64 原生运行，RV64 和 x86-64 经 QEMU 用户态运行。要求 `riscv64 aarch64 x86_64 clang` 运行器 | 完整 `make quality`：CCX 单元测试、自举工具单元测试、原生单测与 IR 变异、RV64 Linux 执行回归、RV64 `virt` 的 QEMU 系统回归、Wasm 验证与执行、IR 指令回归、Clang 结构体布局对拍、LLVM 行与分支覆盖率、libFuzzer 与 ASan/UBSan 的 20,000 次输入、预定义源码变异。随后用 Clang 20 构建宿主版，交叉生成 Windows 回归程序 | 30 分钟 | `linux-quality`：门禁日志、覆盖率报告。`windows-x64-programs`：PE 程序 |
| macOS check | CI | `macos-15`，Xcode 26.1 | ARM64 原生运行，x86-64 经 Rosetta 运行。要求 `macos-arm64 macos-x86_64 clang` 运行器 | 宿主版 `make check`：`build/unit`、`check.sh`、两个 Mach-O 目标的 `macho.sh`、`elf_interop.sh`、`coff.sh`、`pe.sh`、`optimize.sh`、`native_test.sh` | 30 分钟 | `macos-check`：检查日志、变异日志 |
| Windows x64 PE execution | CI，在 Linux quality 之后运行 | `windows-2025` | x64 原生运行 | 运行 Linux quality 生成的 `imports`、`modules`、`mixed`、`dllimport`，退出状态须为 42 | 10 分钟 | 无 |
| Bootstrap / Linux x86-64-linux-lp64 | Bootstrap | `ubuntu-24.04` | 原生运行 | 宿主版交叉生成种子。[`bootstrap_linux.py`](../tools/bootstrap_linux.py) 在空 `PATH` 和 `strace` 下三代重建，只允许各代编译器运行。产物须为静态 ELF。Stage 2 与 Stage 3、种子逐字节一致。两代分别运行 C、文本 IR、模块示例和错误输入诊断，以及 `bare_elf.sh`、`wasm.sh --compile-only` 和 `virt` 构建，两代的 `virt.elf` 与 `memory.wasm` 一致。随后 Stage 3 运行 `native_test.sh` | 30 分钟 | `bootstrap-TARGET-SHA`：`bootstrap.log`、进程追踪、变异日志 |
| Bootstrap / Linux aarch64-linux-lp64 | Bootstrap | `ubuntu-24.04-arm` | 原生运行 | 同 x86-64 | 30 分钟 | 同 x86-64 |
| Bootstrap / Linux riscv64-linux-lp64 | Bootstrap | `ubuntu-24.04-arm` | 各代编译器经 binfmt_misc 注册的 QEMU 运行 | 自举检查同 x86-64。宿主版驱动 `native_test.sh`，测试程序经 QEMU 运行 | 60 分钟 | 同 x86-64 |
| Bootstrap / macOS aarch64-macos-lp64 | Bootstrap | `macos-15` | 原生运行 | 宿主版交叉生成种子。[`bootstrap_macos.py`](../tools/bootstrap_macos.py) 用 kqueue 追踪三代重建，编译器不得创建或执行其他进程。检查 Mach-O 的 CPU 类型。Stage 2 与 Stage 3 逐字节一致。两代分别检查依赖仅有 `libSystem`、通过 `codesign --verify`，并运行 C、文本 IR、模块示例和错误输入诊断。Stage 3 运行 `make check` 中除 `build/unit` 外的全部脚本 | 45 分钟 | `bootstrap-TARGET-SHA`：`bootstrap.log`、变异日志 |
| Bootstrap / macOS x86-64-macos-lp64 | Bootstrap | `macos-15` | 经 Rosetta 运行，工具先验证 Rosetta 转译 | 同 aarch64 | 45 分钟 | 同 aarch64 |

每个 Bootstrap 任务在摘要页记录三代编译器的 SHA-256。固定种子的迁移、过渡种子和独立重建记录不在 CI 中，按 [AGENTS.md](../AGENTS.md#自举流程与迁移验收) 在对应环境执行并记录。
