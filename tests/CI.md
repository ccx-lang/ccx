# CI 测试矩阵

目标为 `main` 的 Pull Request 和合并队列会触发 [CI](../.github/workflows/ci.yml)。推送到 `main` 不触发 CI：Ruleset 要求分支与 `main` 同步后才能合并，且没有绕过者，合并后的树就是 PR 中测试过的树。关闭这项要求或增加绕过者时，恢复 `push` 触发。同一分支有新推送时，CI 取消旧的运行。CI 调用可复用的 [Bootstrap](../.github/workflows/bootstrap.yml) 工作流重建被测提交。[Bootstrap each commit](../.github/workflows/bootstrap-commits.yml) 需要手动运行 `gh workflow run bootstrap-commits.yml --ref BRANCH -f head=BRANCH`，`--ref` 让它使用分支上的工作流。它对分支相对 `main` 新增的 1 到 20 个提交逐一运行 Bootstrap 的五个任务。修改工作流、开发门禁或自举验证工具时，同步更新本文件。

`gh workflow run bootstrap-commits.yml --ref BRANCH -f head=BRANCH -f x86-allocation=true` 只运行原生 x86-64 Linux 的分配评估，以 `--ref` 对应的提交为固定输入。该入口用同一份源码和宿主编译器对照无分配、R13/R14 分配及附带目标专用直接复制规则的三档。它执行 SysV 互链与各档的 `-O1` 三代自举，分别对相邻的两档配置做整数负载配对计时，并上传代码节大小、原始样本与筛选理由。 [评估脚本](../tools/benchmark_x86_allocation.sh)

加上 `-f x86-allocation-platform=macos` 可在 Intel macOS 上执行三档评估。各档运行 SysV 探针并核对 `-O0` 产物，候选档分别和基准档双向互链。三档的 `-O1` 冷自举覆盖进程追踪、签名、依赖、两代正反例及种子对拍。常规 PR CI 继续运行完整的 Stage 3 回归。整数负载在同一 Intel 宿主上完成三组直接配对，无分配档分别与两个候选档对照，两个候选档再彼此对照。[macOS 自举脚本](../tools/bootstrap_macos.py)

加上 `-f x86-allocation-platform=windows` 会用同一份 CCX 交叉生成三档 Win64 COFF 和 PE，并在 Windows x64 上执行。各档核对 `-O0` 对象字节，用 Win64 调用和 `RtlVirtualUnwind` 探针验证保存寄存器、栈指针与返回地址，候选与基准双向互链。九个整数负载先与 `-O0` 校验值对照，再做三组直接配对，记录线程 CPU、进程 CPU、墙钟和峰值工作集。Windows 采样记录宿主 CPU 空闲比例和物理内存用量，剔除内存用量达到 90% 或缺少 CPU 计时的配对。[交叉构建](../tools/build_win64_allocation.sh) · [原生评估](../tools/benchmark_win64_allocation.py)

## 本机性能门禁

使用同一原生宿主和同一份仓库源码运行 11 个默认整数负载和 7 个固定扩展用例。默认负载包含 `sieve_heap` 和 `matmul_heap`。扩展用例覆盖连续循环的常量长度、运行时长度与单层形状，以及 `rare_inner`、单独编译的 `local_mm`、冷臂含调用的 `logged` 和冷臂含 volatile 写入的 `stored`。旧版与候选 CCX 都以 `-O1` 编译。固定用基线编译器投影同一套内核为 C，再用宿主 Clang `-O2` 构建参考产物。三份程序每轮交错执行并核对校验值。Linux 的 C 参考通过宿主 libc 分配内存，CCX 产物使用其静态运行时。受管用例由同一源码生成宿主 C，保留堆初始化和访问检查。报告保留两版相对 C 的比例和逐轮 CPU 时间、墙钟时间、机器负载、筛选理由及产物摘要。

```sh
make performance BASELINE_CCX=/path/to/baseline/ccx CANDIDATE_CCX=/path/to/candidate/ccx \
    PERF_OUTPUT=build/performance/changeset
```

默认每个用例采集 12 轮，预热轮单列，至少保留 7 对有效 CPU 时间样本。以每对候选时间除以旧版时间，用单侧符号检验在逐用例 5% 显著性水平上判定是否一致落在退化预算的一侧。默认预算为 5%，单项确认超出即失败。有 12 对有效样本时，至少 10 对严格超过预算才判退化，至少 10 对严格低于预算才判通过。实际退步接近阈值时，约 5%–7% 的变化在有波动的样本中往往判为无法判定。多次低于预算的小幅变化仍需用较快的历史基线复查。样本不足或无法分辨预算的一侧时返回无法判定，复测后再作判断。单次运行默认限时 60 秒，超时报告保留用例和程序，可用 `--timeout` 调节。底层工具返回 0、1、2 分别表示通过、退化或执行失败、无法判定，`make` 将任何非零结果视为失败。结果保存在新输出目录的 `report.json`。用 `PERF_ARGS='--case matmul=768'` 可先测指定规模。稳定场地可通过 `--max-slowdown-percent` 使用更紧的预算。

扩展用例可用已有的两份原生基准程序复查。若有同负载的 C 实现，将它的可执行文件通过 `--reference` 加入同轮对照。

```sh
python3 tools/benchmark_pair.py /path/to/before /path/to/after build/performance/local-mm \
    --case local_mm=6000 --runs 12 --min-sample-ms 1200 --max-slowdown-percent 5
```

原生计时由开发者在安静宿主上运行，`make check` 与 `make quality` 用固定样本检验逐项判定、C 校验值及样本不足的路径。机器码回归继续覆盖关键热环的指令和栈访存。[提交验收](../AGENTS.md#契约与回归防护)

## 测试目录

Shell 回归入口及共用的 `runner.sh` 位于 `tests/` 根目录。回归输入按被检验的契约放置。

| 目录 | 内容 |
| --- | --- |
| `language/`、`ir/` | 单文件模块回归、通用文本 IR 回归。 |
| `interop/` | ELF、Mach-O、COFF、PE 的 CCX 与外部 C 对照输入，含对象格式专用 IR。 |
| `coverage/`、`quality/` | 原生覆盖率夹具、libFuzzer 驱动和 Clang 结构体布局对照输入。 |
| `unit/`、`native/` | `unit/` 提供宿主版单测模块，`native/` 提供 `ccx test` 套件并可通过清单复用这些模块。 |
| `bootstrap/`、`tools/` | 编译器解析器和运行时的自举示例、仓库工具的 Python 单测。 |
| `modules/`、`targets/`、`virt/`、`wasm/` | 模块构建、测试目标描述、RV64 板级运行和 WebAssembly 用例。 |

输出语料扫描 `language/`、`coverage/` 和按格式分组的 `interop/` 下以 `module tests.<文件名>;` 开头的单文件模块，以及 `ir/` 和 `interop/` 下的文本 IR。其余语料在 [output_corpus.py](../tools/output_corpus.py) 中登记。

## 检查分类与放置

每项检查按它依赖的对象确定运行位置。只依赖源码和测试的检查运行一次。依赖某个编译器二进制、宿主系统或目标平台的检查，在每个对应的二进制、系统或平台上各运行一次。同一个编译器二进制不在同类 runner 上重复运行同一检查。

| 类别 | 依赖 | 检查 | CI 中的位置 | 本地门禁 |
| --- | --- | --- | --- | --- |
| 测试质量 | 源码与测试 | LLVM 行与分支覆盖率（排除测试源码及其 C 视图）、libFuzzer 与 ASan/UBSan、Clang 结构体布局对拍、预定义源码变异、自举与门禁工具的单元测试 | Linux quality | 运行 |
| 变更记录 | 源码与 PR 基线 | 变更片段的格式、保留已有片段及分支新增要求。汇总工具的测试使用临时 Git 仓库 | Change record 校验 PR，Linux quality 运行汇总、打包和安装工具测试 | 校验片段格式并运行工具测试。只改 Markdown 的提交由提交钩子校验暂存的片段 |
| 编译器回归 | 被测编译器二进制 | `make check` 的回归脚本，以及 RV64 `virt` 和 Wasm 回归。脚本为全部目标生成产物，核对黄金字节、诊断和运行结果，并在仓库外验证已安装编译器的目标查找 | 每种宿主版各一次：Linux quality 用 Linux 宿主版，macOS check 用 macOS 宿主版。每个 macOS 自举任务用各自的 Stage 3 运行 `make check` 中除 `build/unit` 外的脚本。x86-64 的 Intel 与 Rosetta 任务生成相同的 Stage 3，分别在原生和转译环境中运行这些脚本 | 本机宿主版 |
| 宿主系统行为 | 宿主操作系统 | 运行时模块的文件、内存和进程接口，`ccx test` 的进程隔离、超时、信号、并发和进程组清理 | Linux quality 覆盖 Linux，macOS check 覆盖 macOS。Stage 3 驱动原生单测时，同时覆盖由 CCX 编译的测试驱动 | 本机系统 |
| 目标执行 | 目标平台 | 生成的程序在目标平台或其模拟器上运行。完整原生单测含变异测试，每个目标运行一次 | 完整原生单测：aarch64 Linux 在 Linux quality，x86-64 Linux 在 x86-64 自举任务，RV64 Linux 在 RV64 原生单测任务（AArch64 Linux 经 QEMU），arm64 Mach-O 在 macOS check，x86-64 Mach-O 在 macOS x86-64 Intel 自举任务（原生运行）。经 Rosetta 运行的 x86-64 Mach-O 在 macOS check 中执行回归程序，并在 macOS x86-64 Rosetta 自举任务中运行原生单测的基线、测试框架行为和变异冒烟。程序执行：x64 PE 在 Windows 任务，RV64 `virt` 和 Wasm 在 Linux quality。其余编译器二进制驱动原生单测时，只运行基线、测试框架行为和变异冒烟 | 本机可用的运行器 |
| 自举 | 目标平台 | 三代重建，Stage 2、Stage 3 与种子逐字节一致，进程边界，产物格式、依赖或签名，两代示例与错误诊断 | 每个自举目标的 Bootstrap 任务。x86-64 macOS 在 Intel runner 和 Rosetta 上各自举一次，以发现原生运行与转译运行的差异 | 不运行 |
| 输出一致 | 宿主版与自举产物 | 同一 runner 上的宿主版与 Stage 3 为固定语料生成的产物和诊断逐字节一致，语料覆盖全部目标。各任务语料摘要相同 | 每个 Bootstrap 任务，以及汇总任务 | 不运行 |

每个编译器二进制都为全部目标交叉生成产物。编译器回归核对这些产物是否正确，输出一致检查证明各平台生成的字节相同。因此产物正确性只需核对一处，执行交给对应的目标平台。自举任务中只用于生成种子和语料基准的宿主版，由输出一致检查覆盖。

命令行兼容性用例随 `tests/check.sh` 验证各个编译器二进制。通用参数解析器的原生单测随 `native_test.sh` 运行，完整范围同时要求检出全部比较及分支变异。[参数解析用例](native/support/args.ccx)

macOS 的 `check.sh` 在可用的 ARM64 和 x86-64 运行架构上执行受管堆用例。每个架构对拍 CCX 原生程序与 Clang 编译的宿主 C，包括清理顺序、十万节点释放、越界信号、C 聚合 ABI 和函数地址。x86-64 同时核对整型除零信号。该脚本通过原有的 Clang 检查选项使用同一宿主编译器。

三个 Linux 目标在 `check.sh` 执行自定义分配器夹具。Linux 宿主也检查受管堆诊断的位置和 `foreach` 的地址解析，并用 Clang 执行共用的 C 聚合 ABI、函数地址、分配器及十万节点释放的宿主 C 投影。可运行 x86-64 产物时核对整型除零信号。Windows x64 PE 和 RV64 `virt` 使用同一夹具。WebAssembly 目标检查数组视图的 32 位布局与越界陷入。

AArch64 Linux 的叶函数和跨调用寄存器回归由 `check.sh` 调用。它们用 Clang 生成独立的 ELF 调用方和探针，在 AArch64 Linux 宿主或 QEMU 中执行，并核对两档优化的结果、传统对象互链及缓存。[叶函数回归](leaf_registers.sh) · [跨调用回归](call_registers.sh)

`check.sh` 还在 AArch64 Linux 上执行条件跳转夹具，通过 LLVM 反汇编验证使用 NZCV 的短跳，以及大于短跳范围时生成的跳转组合。[条件跳转回归](compare_branches.sh)

GitHub 的 `macos-15-intel` 是最后一个 x86-64 macOS 镜像，预计 2027 年 8 月退役。Bootstrap 的计划任务比较当天的 UTC 日期与 `INTEL_UNTIL`。到期后，计划任务不再安排 Intel 任务，并把 Rosetta 任务的原生单测改为完整范围，使 x86-64 Mach-O 的完整原生单测转到 Rosetta 上运行，同时在运行概要中给出警告。Intel 任务在启动前就被跳过，因此标签下线后不会一直排队。GitHub 公布停用演练日期后，把 `INTEL_UNTIL` 提前到第一次演练之前。到期后删除 Intel 任务的配置。Rosetta 任务平时运行自举、回归脚本和原生单测基线，与退役后的配置只差变异测试。

新增或调整检查时遵循以下规则：

1. 先确定检查依赖什么，再放进对应类别的脚本或任务。不依赖平台的检查放进 `make check` 或 `make quality` 调用的脚本，本地门禁随之运行。
2. 需要特定平台执行的检查用 [runner.sh](runner.sh) 选择运行器。本地缺少运行器时跳过，CI 对应任务用 `CCX_REQUIRE_RUNNERS` 要求运行。
3. 新增目标或输出格式时，加入输出一致语料，并为该目标指定完整原生单测和程序执行的位置。新增自举目标时，加入 Bootstrap 矩阵和汇总。
4. 同一编译器二进制的同一检查只放在一个任务中。在另一个二进制、系统或平台上重复运行时，按上表说明它依赖的对象。
5. 移动、合并或删除检查时，在提交说明中写明原有效果由哪项检查承接。

提交前运行的 `make quality` 覆盖测试质量、本机宿主版的编译器回归、本机系统行为，以及本机运行器可执行的目标。CI 补齐其他宿主系统、其他目标平台、自举和输出一致。日常的 `make check` 运行同样的回归脚本，原生单测只运行基线、测试框架行为和变异冒烟，设置 `CCX_NATIVE_SCOPE=full` 时也运行变异得分。`make quality` 不受 shell 中 `CCX_NATIVE_SCOPE` 和 `CCX_NATIVE_TARGET` 的影响，总是在宿主目标上运行完整范围。

## 当前任务矩阵

| 检查 | 工作流 | Runner | 平台与执行方式 | 内容 | 超时 | 上传产物 |
| --- | --- | --- | --- | --- | --- | --- |
| Change record | CI | `ubuntu-24.04` | 无 | 校验变更片段，普通 PR 保留旧片段并新增片段。发布分支名须为 `release/vX.Y.Z` 或 `release/vX.Y.Z-rc.N`，还核对同名 tag 是否已存在、源码版本和基线变更，合并标题缺少 PR 编号时经 GitHub API 查询。合并队列检查格式。`main` 要求同名检查通过并禁用 Rebase 合并 | 5 分钟 | 无 |
| Linux quality | CI | `ubuntu-24.04-arm` | AArch64 原生运行，RV64 和 x86-64 经 QEMU 用户态运行。要求 `riscv64 aarch64 x86_64 clang` 运行器 | 完整 `make quality`：CCX 单元测试、自举工具单元测试、原生单测与 IR 变异、RV64 Linux 执行回归、RV64 `virt` 的 QEMU 系统回归、Wasm 验证与执行、IR 指令回归、九个整数基准的校验值、线程计时和机器码回归、Clang 结构体布局对拍、LLVM 行与分支覆盖率、libFuzzer 与 ASan/UBSan 的 20,000 次输入、预定义源码变异。随后用 Clang 20 构建宿主版，交叉生成 Windows 回归程序 | 30 分钟 | `linux-quality`：门禁日志、覆盖率报告。`windows-x64-programs`：PE 程序 |
| macOS check | CI | `macos-15`，Xcode 26.1 | ARM64 原生运行，x86-64 经 Rosetta 运行。要求 `macos-arm64 macos-x86_64 clang` 运行器 | 先运行 macOS 安装器文件锁与中断恢复测试，再运行宿主版 `make check`：`build/unit`、`check.sh`、两个 Mach-O 目标的 `macho.sh`、`elf_interop.sh`、`coff.sh`、`pe.sh`、`optimize.sh`，`installed_targets.sh`，以及设 `CCX_NATIVE_SCOPE=full` 的完整 `native_test.sh` | 30 分钟 | `macos-check`：检查日志、变异日志 |
| Windows x64 PE execution | CI，在 Linux quality 之后运行 | `windows-2025` | x64 原生运行 | 运行 Linux quality 生成的 `imports`、`modules`、`mixed`、`dllimport`、`boolean`、`nullptr`、`empty_initializers`、`static_assertions`、`managed-heap` 和 `call-registers`，退出状态须为 42。`call-registers` 覆盖跨调用寄存器与 Windows 展开。`unreachable` 须以 `STATUS_ILLEGAL_INSTRUCTION` 终止 | 10 分钟 | 无 |
| Bootstrap / Plan macOS runners | Bootstrap | `ubuntu-24.04` | 无 | 按 `INTEL_UNTIL` 生成 macOS 任务矩阵和应有的语料列表，见上文 | 5 分钟 | 无 |
| Bootstrap / Linux x86-64-linux-lp64 | Bootstrap | `ubuntu-24.04` | 原生运行 | 宿主版交叉生成种子。[`bootstrap_linux.py`](../tools/bootstrap_linux.py) 在空 `PATH` 和 `strace` 下三代重建，只允许各代编译器运行。产物须为静态 ELF。Stage 2 与 Stage 3、种子逐字节一致。两代分别运行单文件模块、文本 IR、模块清单和错误输入诊断，以及 `bare_elf.sh`、`wasm.sh --compile-only` 和 `virt` 构建，两代的 `virt.elf` 与 `memory.wasm` 一致。[`output_corpus.py`](../tools/output_corpus.py) 要求宿主版与 Stage 3 的输出语料逐字节一致。Stage 3 也从仓库外验证安装布局，再以完整范围运行 `native_test.sh` | 30 分钟 | `corpus-ID-SHA`：语料清单与 Stage 3 摘要。`bootstrap-ID-SHA`：`bootstrap.log`、进程追踪、语料清单、变异日志 |
| Bootstrap / Linux aarch64-linux-lp64 | Bootstrap | `ubuntu-24.04-arm` | 原生运行 | 同 x86-64，Stage 3 以基线范围运行 `native_test.sh` | 30 分钟 | 同 x86-64 |
| Bootstrap / Linux riscv64-linux-lp64 | Bootstrap | `ubuntu-24.04-arm` | 各代编译器经 binfmt_misc 注册的 QEMU 运行 | 自举检查和输出语料及安装布局检查同 x86-64，不运行原生单测 | 45 分钟 | 同 x86-64 |
| Bootstrap / Linux riscv64-linux-lp64 native tests | Bootstrap | `ubuntu-24.04-arm` | 测试程序经 QEMU 用户态运行 | 宿主版以完整范围驱动 `native_test.sh`，与 RV64 自举并行 | 45 分钟 | `bootstrap-ID-SHA`：变异日志 |
| Bootstrap / macOS aarch64-macos-lp64 | Bootstrap | `macos-15` | 原生运行 | 宿主版交叉生成种子。[`bootstrap_macos.py`](../tools/bootstrap_macos.py) 用 kqueue 追踪三代重建，编译器不得创建或执行其他进程。检查 Mach-O 的 CPU 类型。Stage 2 与 Stage 3 逐字节一致。两代分别检查依赖仅有 `libSystem`、通过 `codesign --verify`，并运行单文件模块、文本 IR、模块清单和错误输入诊断。Stage 3 运行 `make check` 中除 `build/unit` 外的全部脚本，Bootstrap 另从仓库外验证安装布局，其中 `native_test.sh` 为基线范围。宿主版与 Stage 3 的输出语料逐字节一致 | 45 分钟 | `corpus-ID-SHA`：同 Linux。`bootstrap-ID-SHA`：`bootstrap.log`、语料清单、变异日志 |
| Bootstrap / macOS x86-64-macos-lp64 | Bootstrap | `macos-15` | 经 Rosetta 运行，工具先验证 Rosetta 转译 | 同 aarch64。`native_test.sh` 测试 x86-64 Mach-O 目标，Intel 任务退役前为基线范围，之后为完整范围 | 45 分钟 | 同 aarch64 |
| Bootstrap / macOS x86-64-macos-lp64 Intel | Bootstrap | `macos-15-intel` | x86-64 原生运行。要求 `macos-x86_64 clang` 运行器。此任务从通过 SHA-256 校验的 LLVM 20.1.7 官方 x86-64 macOS 包提取 Clang、`llvm-readobj`、`llvm-objdump` 和 `llvm-nm`。其余 macOS 任务使用 Homebrew 的 `llvm@20` | 同 aarch64，`native_test.sh` 为完整范围。由 Compare outputs 要求通过，本身不是必需检查。`INTEL_UNTIL` 之后不再运行 | 45 分钟 | 同 aarch64 |
| Bootstrap / Compare outputs | Bootstrap | `ubuntu-24.04` | 无 | 要求以上全部任务成功。下载各自举任务的语料，要求清单完全相同，且每个任务的 Stage 3 摘要等于清单中该目标编译器的摘要 | 10 分钟 | 无 |
| Release rehearsal / Pack Stage 3 | CI，在 Bootstrap 后运行。真实发布和手动演练复用 | `ubuntu-24.04` | 无 | 用自举日志核对五个 Stage 3 摘要，打包并生成 SHA256SUMS | 10 分钟 | `release-packages-SHA` |
| Release rehearsal / Test archive | CI，在打包后运行。真实发布和手动演练复用 | Linux x86-64、AArch64、经 QEMU 的 RV64、macOS ARM64 与 x86-64 | 对应目标执行，Intel 退役后 x86-64 在 Rosetta 上执行 | 从仓库外检查最终归档、运行版本命令并编译执行示例。正式版及预发布版在原生 runner 上另用本地归档验证安装脚本 | 10 分钟 | 无 |

CI 和发布工作流请求 Bootstrap 另外上传 `stage3-ID-SHA`，内含通过验证的编译器和自举日志。打包阶段等待 Compare outputs 通过，macOS x86-64 包使用 Rosetta 任务的产物。

每个 Bootstrap 任务在摘要页记录三代编译器的 SHA-256。提交中还没有 `tools/output_corpus.py` 时，Bootstrap 照常三代自举并运行原生单测，跳过语料比较和汇总。该提交的 `native_test.sh` 不接受 macOS 目标时，Rosetta 任务改测 runner 架构的目标。Ruleset 要求除 Plan macOS runners、Linux riscv64-linux-lp64 native tests 和 Intel 任务外的全部检查，这三项由 Compare outputs 要求通过。固定种子的迁移、过渡种子和独立重建记录不在 CI 中，按 [AGENTS.md](../AGENTS.md#自举流程与迁移验收) 在对应环境执行并记录。
