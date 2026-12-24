# CCX

<img src="assets/ccx.svg" alt="CCX 标志" width="96" height="96" align="right">

CCX 是一个可自举的编译器，编译 CCX 模块和文本 IR。CCX 语言沿用 C 的声明、类型、表达式和语句，加入模块、结构体方法和目标配置。CCX 不编译 C 源码，C 编译器生成的对象可与 CCX 产物链接。目标包定义指令编码、选指、ABI 和平台约定。CCX 按目标直接生成机器码或 WebAssembly，并用内置链接器生成可执行产物。

| 输出平台 | 目标 |
| --- | --- |
| Linux 静态 ELF | `riscv64-linux-lp64`、`aarch64-linux-lp64`、`x86-64-linux-lp64` |
| macOS Mach-O | `aarch64-macos-lp64`、`x86-64-macos-lp64` |
| Windows x64 COFF 对象和 PE32+ 命令行程序 | `x86-64-windows-llp64` |
| RV64 裸机 ELF | `riscv64-none-lp64` |
| WebAssembly Core 1.0 | `wasm32-none` |

## 安装

发布后，可在 Linux x86-64、AArch64、RV64 或 macOS ARM64、x86-64 上安装。安装包包含上表全部目标的描述文件，可直接交叉编译。[GitHub Releases](https://github.com/chinayangxiaowei/ccx/releases)

```sh
curl -fsSL https://raw.githubusercontent.com/chinayangxiaowei/ccx/main/install.sh | sh
curl -fsSL https://raw.githubusercontent.com/chinayangxiaowei/ccx/main/install.sh | sh -s -- --version v0.1.0 --prefix /usr/local
```

默认安装最新正式版到 `$HOME/.local`。可用 `--version vX.Y.Z-rc.N` 选择预发布版，也可设置 `CCX_VERSION` 和 `CCX_PREFIX`。将安装前缀的 `bin/` 加入 `PATH` 后运行 `ccx --version`。安装脚本在 Linux 用 `flock` 加锁，在 macOS 用系统自带的 `perl` 加同样的 `flock(2)` 锁。安装中断后可直接重试。

手动下载时，先按 `SHA256SUMS` 校验所选归档，再解压并从包内启动 `bin/ccx`。macOS 浏览器下载的归档解压后若有隔离属性，可在校验摘要后对包目录运行 `xattr -dr com.apple.quarantine ccx-VERSION-TARGET`。卸载时删除安装前缀的 `bin/ccx` 链接及 `lib/ccx/` 目录。

各版本的变更见 [CHANGELOG.md](CHANGELOG.md)，版本号、tag 和发布流程见 [docs/release.md](docs/release.md)。

## 构建宿主版与交叉编译

在仓库根目录运行以下命令，构建宿主版并将单文件模块示例编译成 RV64 Linux 程序。

```sh
make
./ccx --target=riscv64-linux-lp64 --emit=exe tests/language/compile.ccx -o build/example-rv64
qemu-riscv64 build/example-rv64
```

示例返回 42。在 RV64 Linux 上可直接执行 `build/example-rv64`。在 Apple Silicon macOS 上改用 `--target=aarch64-macos-lp64` 生成原生程序。宿主版通过 `make` 使用宿主 C 工具链构建。从可运行的 CCX 种子开始，可由 CCX 自己编译和链接各代编译器。

从 macOS 或 Linux 交叉编译 Windows x64 命令行程序时可运行 `./ccx --target=x86-64-windows-llp64 --emit=exe tests/language/compile.ccx -o build/example.exe`。将 `--emit=exe` 改为 `--emit=obj` 可生成 COFF 对象。[Windows 对象与链接](docs/design/compiler.md#windows-x64-coff)

macOS 和 Windows 的平台库符号由独立的导入清单提供。链接额外平台库时可用 `--import-library=FILE`，也可在构建清单中用 `import-library` 指定。[平台库导入清单](docs/design/compiler.md#平台库导入清单)

Windows x64 链接时加上 `-g`，会在可执行文件旁生成匹配的 `.pdb`。调试器可用它按函数名和地址查询符号。将 `.exe` 和 `.pdb` 一起移到调试环境即可。[PE 调试符号](docs/design/compiler.md#windows-可执行文件与调试符号)

直接编译单文件模块时，为原生对象、裸码或 ELF、Mach-O、PE 可执行文件加上 `--meta-map=FILE` 可导出机器指令到源码行列的映射。[原生源码地址映射](docs/design/compiler.md#原生源码地址映射)

清单构建的原生可执行文件也支持 `ccx build MANIFEST --meta-map=FILE`。映射和对象一起写入模块缓存，重新链接时按实际放置计算各对象的基址。[清单地址映射](docs/design/compiler.md#原生源码地址映射)

已有对象链接时，可用 `--input-meta-map=N:FILE` 为第 `N` 个对象附上侧车，并用 `--meta-map=FILE` 导出链接后的地址映射。[对象链接地址映射](docs/design/compiler.md#原生源码地址映射)

## 受管堆示例

在 Apple Silicon macOS 上，从仓库根目录编译并运行 [完整示例](examples/managed_heap.ccx)。

```sh
make
./ccx build examples/managed_heap_macos.build -o build/managed-heap-example
./build/managed-heap-example
```

示例每完成一个场景输出一行 `passed`，全部成功时退出状态为 0。

- 从函数接收运行期长度的堆分配，检查零初始化和空分配，再用可写 `span` 切片更新原数组。
- 用花括号初始化只读的堆结构体数组并保留未写项的零值，外层 `foreach` 遍历记录，内层 `foreach` 遍历每条记录的读数。
- 用 `heap` 复制拥有型引用，用 `weak heap` 观察并重新取得拥有型引用，验证最后一份拥有型引用离开作用域后观察引用失效。
- 在堆数组的结构体字段里持有其他堆对象，离开作用域时递归释放这些对象。

在同一环境中可构建并运行独立的 [受管堆性能基准](benchmarks/managed_heap.ccx)。

```sh
./ccx build benchmarks/managed_heap_macos.build -O1 -o build/managed-heap-benchmark
./build/managed-heap-benchmark
```

基准以 TSV 输出 4 KiB 和 64 KiB 的分配、纯遍历、分配加遍历三组结果。遍历统一写入两个字段、读回并核对校验和，`malloc` 以实际分配长度限制下标。计入分配时，各组均清零并释放内存。每个用例预热一次，随后取五次总耗时的中位数，单位为毫秒。分配组的 `heap_for_ms` 列表示 `heap` 的分配、清零和释放时间。

[受管对象释放基准](benchmarks/heap_release.ccx) 分别计时构建和释放深度为 20 的二叉树，以及 20 万个各含三个拥有型字段的记录。每组预热一次，输出五轮构建和释放耗时的中位数，以及最短释放耗时，单位为毫秒。

```sh
./ccx build benchmarks/heap_release_macos.build -O1 -o build/heap-release-benchmark
./build/heap-release-benchmark
```

[句柄解析基准](benchmarks/heap_handles.ccx) 从 1 个到 2,097,152 个同时存活的句柄逐步增加表的规模。同一组分别测单句柄重复访问、顺序访问和固定种子打乱顺序后的访问。

```sh
./ccx build benchmarks/heap_handles_macos.build -O1 -o build/heap-handle-benchmark
./build/heap-handle-benchmark
```

每个用例执行 4,194,304 次解析，取五次总耗时的中位数，换算为每次解析的纳秒数。计时只包含查找、校验和取得载荷地址，分配和释放在计时区间之外。对 1,048,576 和 2,097,152 个活句柄的表，另测只访问前 4,096 个句柄，用于区分表的总规模与实际访问范围。

[句柄表缩容基准](benchmarks/heap_shrink.ccx) 先填满一张表，再按三种顺序释放到只剩 4,096 个句柄。`tail` 按槽号从尾部释放，`shuffled_tail` 打乱尾部的释放顺序并保留相同的前缀，`shuffled_all` 打乱全表的释放顺序。输出保留的最高槽号、缩容前后的容量和元数据字节数，以及批量释放、首次满足尾部缩容条件的单次释放和后续槽位复用耗时。单次释放的活句柄数记在 `trim_candidate_live_before`，没有符合条件的位置时该列为零。耗时以纳秒计，为五次测量的中位数。

`shuffled_all` 还会做 128 轮替换，每轮随机释放 512 个存活对象后补上 512 个新对象。`*_after_churn` 列记录替换后剩余的最高槽号、容量和元数据字节数，`churn_ns` 记录这些轮次的分配与释放耗时。`churn_lookup_ns_per_lookup` 在替换后随机解析剩余句柄 4,194,304 次，记录每次解析的纳秒数。

```sh
./ccx build benchmarks/heap_shrink_macos.build -O1 -o build/heap-shrink-benchmark
./build/heap-shrink-benchmark
```

## 标量循环性能基准

在 macOS ARM64 上构建 CCX 后，用同一组内核对比 `-O0`、`-O1`，以及 Clang `-O2` 的向量和标量档。Clang 编译 CCX 内核的 C 投影。加上 `--rustc rustc` 可用优化后的 Rust 内核作对照。

```sh
python3 tools/benchmark_loops.py ./ccx build/loop-baseline --rustc rustc
```

用两份 CCX 比较同一优化档时，按对交替执行，每个内核以线程 CPU 时钟计时。报告保留热身、接受和剔除的原始样本及筛选原因。可用 `--repetitions` 增加每侧的重复次数，并用 `--min-idle`、`--max-idle-delta`、`--max-swapins` 调整筛选条件。

```sh
python3 tools/benchmark_loops.py ./ccx-before build/loop-comparison --compare-compiler ./ccx-after --repetitions 3
```

每次运行请使用新的输出目录。默认每个用例处理 100 万项，独立运行九次，可用 `--elements` 和 `--runs` 调整。计时驱动在每个进程中先预热，再计时和校验裸指针求和、串行整数运算、循环内调用，以及 CCX 的 `heap[i]`、`span[i]` 和 `foreach`。分配、填充、释放和校验在计时区间之外。三个受管用例共用同一数组，`span` 在计时前绑定，`foreach` 的进入借用计入遍历时间。各档轮换运行顺序，输出中位数、最短和最长耗时及校验值。

输出目录保留对象和汇编。`report.json` 记录每轮数据、编译命令和耗时、编译器摘要及对象代码节大小。可用汇编核对热循环每次迭代的栈访问和调用次数。[分层优化计划](docs/plans/optimization.md#实施顺序)

### 九个整数内核

`benchmarks/integer.ccx` 来自同一工作区的 `cxx-test/src/ccx/bench.ccx`，原文件 SHA-256 为 `44767d49b5b5c39aa3d266174ec5ea5d31b668290fb8931e7af5ba32517b67c7`。程序接收内核名和规模，输出一个十进制校验值。`make check` 在 Darwin ARM64 和三个 Linux 目标上核对两档校验值。

```sh
./ccx build benchmarks/integer_macos.build -O1 -o build/integer-macos
build/integer-macos matmul 16
./ccx build benchmarks/integer_linux.build --target-file=targets/riscv64-linux-lp64.target -O1 -o build/integer-rv64
qemu-riscv64 build/integer-rv64 matmul 16
```

机器码回归核对八个循环区域和 `fib` 递归函数体的指令数与栈访存数。`make quality` 使用指定 LLVM 工具目录，`make check` 可通过 `CCX_LLVM_OBJDUMP` 指定反汇编器。

用 `--integer-target` 构建并配对执行九个内核。下面比较同一编译器的两个优化档，指定 `--compare-compiler` 可比较两份编译器。

```sh
python3 tools/benchmark_loops.py ./ccx build/integer-pairs \
  --integer-target aarch64-macos-lp64 --level O0 --compare-level O1 --runs 7
```

三个 Linux 目标在 Linux 上运行此工具。异构目标默认使用对应的 QEMU 用户态运行器，`--runner` 可指定路径。`--case matmul=192` 可选用例和规模。每个程序以 `--thread-cpu` 额外输出计时区间内的线程 CPU 纳秒数。报告保留每次执行的校验值、线程与进程 CPU 时间、墙钟时间、运行器摘要和剔除理由。采样批次默认至少持续 1200 ms（macOS）或 250 ms（Linux），可用 `--min-sample-ms` 调整。Linux 的异构运行数据用于同一目标和运行器内的对照。

### 指令路径周期估算

对能固定执行路径的优化，先比较动态指令数和固定 CPU 模型的周期，再运行有校验值的完整负载。macOS ARM64 上可用 LLDB 和 LLVM 的 `llvm-mca` 比较两份可执行文件。下面构建同一求和内核的两个优化档，各跟踪一次四元素调用。

```sh
mkdir -p build/cycle-kernels
for opt in O0 O1; do
    ./ccx build benchmarks/loop_kernels_macos.build --emit=obj "-$opt" \
        -o "build/cycle-kernels/$opt.o"
    clang -arch arm64 -mmacosx-version-min=11.0 -O2 benchmarks/loop_driver.c \
        "build/cycle-kernels/$opt.o" -o "build/cycle-kernels/$opt"
done
python3 tools/benchmark_cycles.py --cpu apple-m1 --symbol benchmark_sum \
    build/cycle-kernels/O0 build/cycle-kernels/O1 build/sum-cycles -- 4
```

`--` 后的参数原样传给两份程序。选取带符号、可由 LLDB 启动且在一次调用内完成的内核。跟踪从函数入口到首次返回，要求沿途留在该函数内。总指令数上限默认 4096，可用 `--max-instructions` 调整。若 LLVM 未加入 PATH，通过 `--llvm-mca /path/to/llvm-mca` 指定。

工具记录每条实际执行指令的地址偏移和原始编码，将其按执行顺序送入 `llvm-mca`，再逐条核对模型使用的编码。相对位移在模型输入中用占位符表示。路径、模型输入、完整报告、工具版本和二进制摘要保存在新的输出目录。固定机器码、输入、CPU 模型和工具版本即可复算周期。实测包含实际取指、缓存、分支预测以及多次调用之间的依赖。[LLVM 指令调度分析](https://llvm.org/docs/CommandGuide/llvm-mca.html)

本地工具验收用 `sh tests/benchmark_cycles.sh /path/to/llvm-mca`。

对于已编译的两个基准程序，可以按固定参数交替运行。每个程序接收用例名和规模，输出一个整数校验值。报告记录输入与程序的 SHA-256、每对的顺序、CPU 时间、墙钟时间和拒绝原因。CPU 空闲率或内存压力不符合条件时整对剔除，原始数据仍写入报告。对运行时间短的用例，可用 `--repetitions` 增加每侧执行次数。工具在整侧采集 CPU 计数，报告保留每次执行的数据并按单次执行给出平均耗时。

```sh
python3 tools/benchmark_pair.py build/before build/after build/workload-pairs \
  --case matmul=512 --case sieve=10000000 --case collatz=2000000 \
  --input path/to/bench.ccx
```

## 裸机 RV64

仓库内的示例为 QEMU RV64 `virt` 板生成裸机 ELF。CCX 生成的入口设置栈、清零 BSS，再调用应用的 `ccx_boot`。

```sh
./ccx build tests/virt/boot.build -o build/rv64-virt.elf
qemu-system-riscv64 -machine virt -accel tcg -cpu rv64 -smp 1 -m 32M \
    -bios none -display none -monitor none -serial stdio \
    -device loader,file=build/rv64-virt.elf,cpu-num=0
```

示例在串口输出 `rv64 virt: ok` 并退出。用 `make check-rv64-virt` 运行板级回归。应用也可通过 `startup none` 提供自己的入口，使用 `memory-layout` 指定板级内存布局。[裸机构建](docs/reference/language.md#裸机构建)

## WebAssembly

`wasm32-none` 使用 32 位指针，支持整数、控制流、直接调用、线性内存和 CCX 模块链接。生成的 Core 1.0 模块由宿主调用显式导出的函数。

```sh
./ccx --target=wasm32-none --emit=exe --wasm-export=sum=sum tests/wasm/core.ccx -o build/sum.wasm
node -e 'WebAssembly.instantiate(require("node:fs").readFileSync("build/sum.wasm")).then(({instance}) => console.log(instance.exports.sum(6)))'
```

示例输出 `21`。用 `make check-wasm` 验证和执行回归，需要 `wasm-tools` 或 `wasm-validate`、Node.js，以及支持 `wasm32` 的 Clang。WASI 和标准 Wasm 可重定位对象互操作列在后续计划中。[Wasm 用法与支持范围](docs/reference/language.md#webassembly)

## 文档

- [语言参考](docs/reference/language.md) 提供可运行的模块示例、语法、类型、方法、目标配置和 C ABI。
- [语言演进计划](docs/plans/language.md) 记录语言的发展方向，以及对齐 C23、收紧编译期检查和引入 `span` 的分阶段安排。
- [编译器设计](docs/design/compiler.md) 说明 IR、优化策略、目标描述、链接及各平台自举流程。
- [优化计划](docs/plans/optimization.md#审核后的实施顺序) 记录各阶段进度、依赖与验收。
- [meta 设计](docs/design/meta.md#当前实现边界) 说明各层的实现范围，以及[跨模块内联出处方案](docs/design/meta.md#43-跨模块内联出处)如何复用现有地址侧车。
- [张量与 GPU/NPU 设计](docs/plans/tensor-gpu.md) 是由维护者另行决定定位的领域扩展提案。
- [用 QEMU 测试](docs/design/compiler.md#用-qemu-运行-linux-目标测试) 说明如何运行 Linux 目标回归、原生变异测试和完整门禁，以及如何在 macOS 上准备容器。
- [迭代记录](docs/plans/evolution.md) 和 [macOS 计划](docs/history/macos.md) 记录语言迁移与原生输出的实施过程。
- [裸机与 WebAssembly 计划](docs/plans/freestanding-wasm.md) 记录平台库拆分、裸机启动和 Wasm 后端的实施与验收。
- [待办清单](docs/plans/todo.md) 记录后续能力。[协作指南](AGENTS.md) 说明验收和提交门禁。
- [GitHub 合并门禁](docs/design/compiler.md#github-合并门禁) 说明 Pull Request 审核和 CI 检查。

## 开源许可

Copyright 2026 The CCX Contributors.

本仓库采用 Apache License 2.0（`Apache-2.0`）。完整条款见 [LICENSE](LICENSE)。
