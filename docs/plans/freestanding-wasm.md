# 平台库、裸机与 WebAssembly 计划

CCX 先将系统库导入迁出目标描述，再用同一套构建入口生成 RV64 裸机 ELF 和 `.wasm`。裸机首个验收环境是 QEMU 的 RV64 `virt`，WebAssembly 首个目标是无宿主导入的 Core 1.0 模块。实施顺序和完成状态见 [待办清单](todo.md#平台库裸机与-webassembly)。

静态 Linux 自举程序通过 Linux 进程接口运行，默认入口调用 `main`。RV64 裸机 ELF 可使用项目提供的入口或 CCX 生成的 `virt` 启动桩。`wasm32-none` 使用 32 位指针并输出 Core 1.0 模块。[Linux 自举](../design/compiler.md#零依赖与自举) · [裸机 ELF](../design/compiler.md#裸机-elf) · [WebAssembly](../design/compiler.md#webassembly)

## 配置边界

| 输入 | 职责 |
| --- | --- |
| `.target` | 目标数据布局、ISA、ABI、对象格式、重定位及导入跳转桩的机器码规则。裸机可复用同架构的指令规则。 |
| 平台库模块及导入清单 | CCX 模块提供外部函数的签名、平台类型与封装。版本化导入清单记录动态库装载名及链接符号。 |
| 构建清单 | 选择运行时、附加库、启动实现和入口，并引用板级内存布局。单文件命令沿用目标的默认配置。 |
| 板级内存布局 | 声明可用内存区域、段所在区域及其对齐、权限与栈边界。选择不同板级布局时可继续复用同一 ISA 与 ABI。 |

RV64 `virt` 清单使用以下配置。源文件登记与模块依赖沿用 `module`、`source` 和 `link`。

```text
target targets/riscv64-none-lp64.target
runtime none
startup rv64.virt
entry-symbol _start
memory-layout boards/riscv64-virt.layout
```

`runtime none` 关闭默认平台运行时与隐式系统库。平台无关的编译器辅助函数在需要时由仓库内的实现或项目显式提供。`startup rv64.virt` 选择仓库内的板级启动实现，`startup none` 时入口由项目的源码或链接输入对象提供。`entry-symbol` 指定链接产物的入口符号，现有的 `entry 模块名` 继续选择提供 `main` 的模块。裸机目标通过 `target.os == "none"` 接入现有 `#config`，可在扫描导入阶段选择平台模块。[CCX 构建清单与目标配置](../reference/language.md#目标配置) · [Rust 裸机目标](https://doc.rust-lang.org/rustc/platform-support.html)

## 1. 拆分平台导入与对象兼容性

- 将两个 macOS 目标的 `libsystem` 符号合并到共享清单，迁入当前硬编码的库装载名。将 Windows 启动所需的 `KERNEL32.dll!ExitProcess` 作为默认启动依赖，其他 API 按运行时或项目需求选择。使用 `IsWindow` 的测试显式选择 USER32 清单。库清单由内置链接器直接读取，仓库输入包含锁定的版本。[Mach-O 导入（`libsystem_import`）](../../src/macho/resolve.ccx) · [PE 启动导入（`pe_image`）](../../src/pe.ccx)
- 迁移期间读取旧目标中的导入条目。未指定新配置的构建沿用当前目标的默认库与启动路径。库按稳定顺序解析，重复或冲突的符号映射报告库名和声明位置。保留普通对象定义的解析优先级，以及覆盖率运行时直接绑定系统符号的约定。
- 将对象兼容性和缓存摘要限定在影响编译结果的输入。迁移时保留可用于校验旧 Mach-O 对象的完整目标摘要。若只修改库清单，已有对象可复用，并以新清单重新链接。影响源码导入或 ABI 的改动继续使对应对象失效。[目标摘要实现（`target_parse`）](../../src/target/parse.ccx) · [构建缓存设计](evolution.md#依赖分析与构建性能)

**验收**。已有 Linux、macOS、Windows 的单源构建和清单构建均通过。核对 Mach-O 装载命令、签名和覆盖率运行时绑定，核对 PE 的 DLL 分组、IAT、普通调用及 `__imp_` 引用。移除实际使用的库映射时在链接阶段报告缺失符号。通过 `--stats` 和产物比较验证仅改库清单时复用对象，冷暖构建使用同一份新清单生成相同字节。

### 平台库拆分验收记录

在两个 macOS 目标上对比冷暖构建，替换库装载名后仍命中对象缓存，重链产物写入新装载名。删除 `write` 映射后链接器报告未定义符号。旧种子生成的 Mach-O 对象可用原目标描述重新链接并运行。Windows 的 `--import-library` 和清单的 `import-library` 生成相同的测试 EXE，普通模块程序只导入 KERNEL32。Linux 三平台交叉生成的 PE 导入回归产物与既有运行验收产物字节一致。[Mach-O 回归](../../tests/macho.sh) · [PE 回归](../../tests/pe.sh)

macOS 过渡种子使用当前编译器源码及 `c473151` 的目标描述。将该提交的 macOS 目标文件和对应 Linux 规则文件放在 `$legacy_dir`，令 `$profile` 为同架构目标 ID。Linux 旧种子沿用原目标描述，直接运行三代构建。

```sh
env PATH= "$old_seed" build bootstrap-macos.ccx --target-file="$legacy_dir/$profile.target" -o "$transition"
python3 tools/bootstrap_macos.py "$transition" "$out" --target "$profile"

seed="$old_seed"
for stage in 1 2 3; do
    strace -f -e trace=process -o "$out/process-$stage.log" env PATH= "$seed" \
        build bootstrap.ccx --target-file="targets/$profile.target" -o "$out/ccx-stage$stage"
    seed="$out/ccx-stage$stage"
done
cmp "$out/ccx-stage2" "$out/ccx-stage3"
```

过程追踪确认各代构建只有编译器入口执行。Linux 产物检查 ELF 程序头，macOS 产物检查 `libSystem` 依赖和签名。各目标的 Stage 2 与 Stage 3 字节一致，构建摘要如下。

| 目标 | 旧种子 SHA-256 | 过渡种子 SHA-256 | Stage 2、3 SHA-256 |
| --- | --- | --- | --- |
| Linux RV64 | `0dd536d2daa518ae9e92a3ec37811553859f7c2ed13671d654e7aa06699259d2` | | `e4b8aee76d6bdcf3eb4807a8ab8b0ed2e676b015ba33c4f86138932b0b7cc7ca` |
| Linux AArch64 | `a8d19c2beb6616fef0dd8327021086051d42be7b79e5569d0b66af0b5d0203c2` | | `d20f69bb48758830eccaa9655e715dcdffb7a4274e7598832f966573da55a8be` |
| Linux x86-64 | `a929c05cef8445984a636554ccc84123339c6d687c07f1219a900c1466afff8d` | | `a9ebe785cb23aba16422b5d14bb6b12779c674398c058b394f7e2ab630f31b4a` |
| macOS ARM64 | `96f9c525ca89e7a43a3578059e98398d0b2f2ae8cb2df53343faf00fe95df568` | `2b1aa75338d4324dcfda72cbbfac965221078bec3c20d5da3ff8d7baea0bdcdf` | `2b1aa75338d4324dcfda72cbbfac965221078bec3c20d5da3ff8d7baea0bdcdf` |
| macOS x86-64 | `c86258f4e1f9776c7b58e9ec24c99d6e821247b74574ff41ed7151fb7be78940` | `d14a50ba915edc8ace85066a6c6f42a6324e03d7e051098d4d3da6c8f6980b0d` | `d14a50ba915edc8ace85066a6c6f42a6324e03d7e051098d4d3da6c8f6980b0d` |

## 2. 内置 ELF 支持独立入口与内存布局

- 将 ELF 链接的入口和启动代码生成分开。保留 Linux 进程配置的默认 `_start`。裸机路径允许调用者提供入口，并将解析后的地址写入 ELF 入口字段。仅在已选择的运行时模式下验证和发射相应的启动、退出和系统调用规则。
- 先支持固定地址、静态链接的单块 RAM 布局。按权限生成可装载段，并为代码、只读数据、已初始化数据、BSS 和栈选择位置。对外提供启动代码所需的 BSS 边界与栈顶符号。首版数据的链接地址与装载地址相同，ROM 到 RAM 的复制布局留给后续板级用例。
- 校验区域和段的对齐、范围、重叠、权限、入口归属及重定位溢出。保留用于外部启动对象的 `--emit=obj`，完成镜像统一经过内置链接器。

**验收**。从 C 与文本 IR 生成对象，链接包含跨对象调用、全局数据和 BSS 的 ELF。核对入口、程序头、地址、权限和文件及内存大小。覆盖入口缺失或落入数据段、区域重叠、空间不足和未解析符号的诊断。已有三个 Linux 目标继续通过执行和静态对象互操作回归。

### 裸机 ELF 链接验收记录

`riscv64-none-lp64` 目标通过 `runtime none`、`startup none`、`entry-symbol` 和 `memory-layout` 生成静态 ELF。该模式由调用者提供入口。板级启动代码和 QEMU 系统执行验收见第 3 阶段。[裸机构建](../reference/language.md#裸机构建) · [布局约定](../design/compiler.md#裸机-elf)

- `sh tests/bare_elf.sh ./ccx` 校验 C、IR 和构建清单入口，检查入口地址、程序头、段权限、BSS 和栈顶符号及修补后的指令和指针。负例覆盖入口错误、地址重叠和越界、对齐及重定位溢出。模块缓存回归确认调整布局后复用对象。
- `sh tests/elf_interop.sh ./ccx` 额外检查外部 RV64 汇编入口对栈顶和 CCX 函数的重定位。与第 1 阶段编译器对比，三个 Linux 目标的 C 直接链接、对象生成、对象链接和模块构建产物逐字节相同。
- `ccx test tests/native/bare_elf.build --mutate --min-mutation-score=90` 的四项原生用例覆盖首个及非首个入口、缺失入口和 BSS 入口。十个变异体全部到达，检出九个。唯一存活项将入口范围判断从严格小于改为小于等于，对象读取阶段已排除入口等于代码段末尾的情况。

沿用第 1 阶段 `a5d72f1` 验收的五份 Stage 3 种子。Linux 在 ARM64 容器中运行，AArch64 原生执行，RV64 经 QEMU 用户态运行，x86-64 经 Docker 的 Rosetta 转译运行。macOS x86-64 也经 Rosetta 运行。各代使用相同源码、清单和目标包，采用默认 `-O0` 冷构建。

```sh
# Linux
compiler="$seed"
for stage in 1 2 3; do
    strace -f -e trace=process -o "$out/process-$stage.log" env PATH= "$compiler" \
        build bootstrap.ccx --target-file="targets/$profile.target" -o "$out/ccx-stage$stage"
    compiler="$out/ccx-stage$stage"
done
# macOS
python3 tools/bootstrap_macos.py "$seed" "$out" --target "$profile"
# 分别使用 Linux 或 macOS 的输出目录验证
cmp "$out/ccx-stage2" "$out/ccx-stage3"
for stage in 2 3; do
    sh tests/bare_elf.sh "$out/ccx-stage$stage"
    "$out/ccx-stage$stage" --target=riscv64-none-lp64 --emit=exe \
        --runtime=none --startup=none --entry-symbol=main \
        --memory-layout=tests/targets/bare_elf.layout tests/language/compile.ccx -o "$out/bare-$stage"
done
cmp "$out/bare-2" "$out/bare-3"
```

| 目标 | 种子 SHA-256 | 重建编译器 SHA-256 |
| --- | --- | --- |
| Linux RV64 | `e4b8aee76d6bdcf3eb4807a8ab8b0ed2e676b015ba33c4f86138932b0b7cc7ca` | `9d8d944c6247dac86d3e066350e18b447f4e4a469f0f41f21a10b9034c193c13` |
| Linux AArch64 | `d20f69bb48758830eccaa9655e715dcdffb7a4274e7598832f966573da55a8be` | `ace51bc3b759d9d066951bb1305b5791dd0988395bf3af186076accad46028c6` |
| Linux x86-64 | `a9ebe785cb23aba16422b5d14bb6b12779c674398c058b394f7e2ab630f31b4a` | `c70d0b814ba49db6ca5d2ed9fd0232bab5856981aeb7679c8cc6ac54b4425cac` |
| macOS ARM64 | `2b1aa75338d4324dcfda72cbbfac965221078bec3c20d5da3ff8d7baea0bdcdf` | `ed1ab824558f21bbc528508233ca80a00936d6d2aea544fab223690f22c0d428` |
| macOS x86-64 | `d14a50ba915edc8ace85066a6c6f42a6324e03d7e051098d4d3da6c8f6980b0d` | `1806f39066255633c7030c2654cba7870788c3abc80ebb354a16bb167e6f27b8` |

以上命令交叉生成的裸机 ELF 摘要为 `de5d5cbf295b510df16d572dd89292254705cddbb4a28cc1e90eb2566ca90ea0`。

## 3. 启动首个 RV64 裸机程序

- 基于 RV64IM/LP64 选择 QEMU `virt` 的单核、RAM 驻留环境。将内存范围和串口地址记录在仓库内的板级输入。复用指令编码器生成短启动代码，先建立栈、清零 BSS，再调用普通 CCX 模块中的入口函数。完成信号由板级测试运行时提供。
- 用 QEMU 系统模拟验证。约定通过通用装载器装入 ELF 并将首个 CPU 的 PC 指向 ELF 入口，在验收时记录 QEMU 版本、机器参数、装载方式和超时。QEMU 用于执行和验证，构建产物由 CCX 生成。[QEMU RV64 virt](https://www.qemu.org/docs/master/system/riscv/virt.html) · [QEMU 通用装载器](https://www.qemu.org/docs/master/system/generic-loader.html)

**验收**。启动程序读取已初始化的全局数据，验证 BSS 为零，完成一次跨模块调用并通过串口输出约定结果。正常、错误和超时路径可在测试报告中区分。镜像的 ELF 结构检查与 QEMU 执行同时通过。多核、特权级切换、中断、虚拟内存和其他板卡按实际系统项目立项。

### RV64 virt 启动验收记录

QEMU 8.2.2 使用单核、32 MiB RAM 和 TCG。通用装载器把 ELF 装入 RAM，并将 CPU 0 的 PC 设为 ELF 入口。板级布局使用 RAM 的前 1 MiB。启动桩清零 BSS 并调用 CCX 模块的 `ccx_boot`。测试应用通过串口输出结果，并使用 SiFive Test 设备返回状态。[QEMU 通用装载器](https://www.qemu.org/docs/master/system/generic-loader.html) · [QEMU 设备映射](https://github.com/qemu/qemu/blob/v8.2.2/hw/riscv/virt.c) · [测试设备实现](https://github.com/qemu/qemu/blob/v8.2.2/hw/misc/sifive_test.c)

```sh
./ccx build tests/virt/boot.build -o build/rv64-virt.elf
qemu-system-riscv64 -machine virt -accel tcg -cpu rv64 -smp 1 -m 32M \
    -bios none -display none -monitor none -serial stdio \
    -device loader,file=build/rv64-virt.elf,cpu-num=0
make check-rv64-virt
```

| 场景 | 串口 | 结果 |
| --- | --- | --- |
| 读取初始化数据并跨模块调用 | `rv64 virt: ok` | 退出 0 |
| 装载时预填充 13 字节非零 BSS | `rv64 virt: ok` | 启动桩清零 BSS，退出 0 |
| 改动镜像中的初始化数据 | `rv64 virt: failed` | 退出 7 |
| 空 BSS 且 `ccx_boot` 返回 | `rv64 virt: returned` | 停驻，3 秒超时 |

普通场景的超时为 10 秒。五项原生测试还核对生成的启动指令和修补后的地址，检出 12 个变异体中的 11 个。[原生测试](../../tests/native/bare_elf.ccx) · [系统执行测试](../../tests/virt/rv64_virt.py)

使用 `6c8c7d6` 验收的各目标 Stage 3 作为种子，沿用 [第 2 阶段的三代重建命令](#裸机-elf-链接验收记录)。分别用 Stage 2 和 Stage 3 执行 `ccx build tests/virt/boot.build -o virt.elf`。五个宿主生成的镜像字节一致，SHA-256 为 `336c09a6d3f162436b268c7036a3202ab68ee188c43f237afd2566cbd91ddc95`。

| 目标 | 重建种子 SHA-256 | Stage 2、3 SHA-256 |
| --- | --- | --- |
| Linux RV64 | `9d8d944c6247dac86d3e066350e18b447f4e4a469f0f41f21a10b9034c193c13` | `709355db593989d8a35b21a0a3b9e2647cb20e1480c571f73318b48e999e55eb` |
| Linux AArch64 | `ace51bc3b759d9d066951bb1305b5791dd0988395bf3af186076accad46028c6` | `193d68c5ce828df60b577598bc16ed7f796a657e217cddadf3030f85b767ea06` |
| Linux x86-64 | `c70d0b814ba49db6ca5d2ed9fd0232bab5856981aeb7679c8cc6ac54b4425cac` | `bdbd6429319b1582ee4da1a707348b9d2df7379eaee828a17aa68cc3c2c28515` |
| macOS ARM64 | `ed1ab824558f21bbc528508233ca80a00936d6d2aea544fab223690f22c0d428` | `a5bd32187c24858c6d79ec9e89ac024a5365fb9d3eaac3cd2e979b36393174fc` |
| macOS x86-64 | `1806f39066255633c7030c2654cba7870788c3abc80ebb354a16bb167e6f27b8` | `1e61fdf13ede1586662ed2ccf04cc3507165673c1887f3d0765ae5b069e05c15` |

## 4. 生成首个 WebAssembly 模块

- 定义 `wasm32-none` 的 ILP32 布局，指针和 `long` 均为 32 位。按目标传递指针宽度给前端、IR 验证、接口缓存和 ABI 标识。覆盖结构体布局、指针转换和常量初始化，并保持已有 LP64 与 LLP64 的布局与行为。
- 在现有 IR 验证与优化之后接入 Wasm 降低器。首批支持整数、直接调用、返回和结构化条件及循环。生成类型、函数、代码和导出等所需的二进制段。对后端尚未支持的 IR 操作和调用签名给出目标、函数和位置诊断。
- 让 `--emit=exe` 对 Wasm 目标输出完整 `.wasm`。构建清单显式登记对宿主的导出名称，例如拟议的 `wasm-export add app.math::add`。首版由宿主调用导出函数，实例化时无自动入口和宿主导入。CCX 模块内的 `export` 继续控制语言层可见性。[WebAssembly Core 1.0](https://www.w3.org/TR/wasm-core-1/) · [Rust 无宿主导入目标](https://doc.rust-lang.org/rustc/platform-support/wasm32v1-none.html)

**验收**。由 CCX 源码及文本 IR 生成的同语义模块通过独立验证器，并在 Wasm 运行器中返回相同结果。覆盖函数签名、整数边界、循环、缺失导出和未支持的 IR 操作及调用签名的诊断。核对无宿主导入和自动入口，验证冷构建的输出稳定。

### Wasm 首版验收记录

`make check-wasm` 使用 wasm-tools 1.246.2 的 Core 1.0 模式和 Node.js 24.10.0 执行。Clang 的 `wasm32-unknown-unknown` 目标接受同一份结构体布局断言。CCX 检查 4 字节指针重定位、32 位常量初始化和 64 位字段对齐，并拒绝不匹配的 IR 布局标识。C 直接编译和文本 IR 往返得到相同字节。测试还覆盖 64 位整数边界、循环中的并行参数赋值、限定名导出、未定义函数和需线性内存的代码。[Wasm 验收脚本](../../tests/wasm.sh)

原生 Wasm 套件运行 9 项测试并到达全部 52 个变异体，检出 50 个。存活项分别改变缓冲区增长策略和输出尺寸上限检查，现有测试未构造超过 4 MiB 的输出。[原生测试](../../tests/native/wasm.ccx)

使用 `010e512` 验收的各目标 Stage 3 作为种子，沿用 [三代重建命令](#裸机-elf-链接验收记录)。分别用 Stage 2、Stage 3 运行 `sh tests/wasm.sh COMPILER --compile-only OUTPUT_DIR`，比较生成的模块。C 输入生成的 `core.wasm` 的 SHA-256 为 `c7f5dd6384509f2f70c5e370b4caf4ea8930ed506456696f0bb0c14511fd902e`，CCX 模块清单生成的 `module.wasm` 的 SHA-256 为 `f01757566022116e807e3ca4dc01948f887ba29e8eebf201524734f758ec22b3`。

| 目标 | 重建种子 SHA-256 | Stage 2、3 SHA-256 |
| --- | --- | --- |
| Linux RV64 | `709355db593989d8a35b21a0a3b9e2647cb20e1480c571f73318b48e999e55eb` | `2605256d3575ac9d573006718b8a11ec4b5f5e96e49fbe4dcffd0d1f66059719` |
| Linux AArch64 | `193d68c5ce828df60b577598bc16ed7f796a657e217cddadf3030f85b767ea06` | `e37ccaa382e2ad71cbcb83635925ab7702d6e39e26402d9ef3753dfde41ad3ba` |
| Linux x86-64 | `bdbd6429319b1582ee4da1a707348b9d2df7379eaee828a17aa68cc3c2c28515` | `2ff268ce0328aae5d5e3ea2e93199cf2a433aef5ae4a96948202580bb80afbec` |
| macOS ARM64 | `a5bd32187c24858c6d79ec9e89ac024a5365fb9d3eaac3cd2e979b36393174fc` | `200c973aa0d5586533d46269282fcb5280507b0abe7d9b81eca4ae671ff2a536` |
| macOS x86-64 | `1e61fdf13ede1586662ed2ccf04cc3507165673c1887f3d0765ae5b069e05c15` | `9fdc61b3f6aee87a5bddda44efd4ee0b134e564d053b92e918c97049ec71a2a3` |

## 5. 补齐 Wasm 线性内存和跨模块链接

- 支持栈对象、全局存储、数据段和基于线性内存的指针访问。链接时稳定分配函数索引和数据地址，检查跨模块签名、重复或缺失符号及内存范围。首版内置链接器以完整 Wasm 模块为交付格式。外部 Wasm 可重定位对象互操作按需求另行排期。
- 对拍同一无平台依赖用例在 Wasm 和已有原生目标上的整数及内存语义。WASI 作为后续平台目标，由独立运行时库和导入清单明确声明宿主能力。浏览器绑定、线程及 Wasm 自举按具体用例排期。[Rust WASI 目标](https://doc.rust-lang.org/rustc/platform-support/wasm32-wasip1.html)

**验收**。两个 CCX 模块跨文件调用并读写线性内存，验证静态数据、未初始化数据、指针偏移和越界 trap。检查重复及缺失符号诊断、冷暖构建字节一致和固定宿主调用结果。

### Wasm 线性内存与链接验收记录

`make check-wasm` 用 wasm-tools 1.246.2 验证 Core 1.0 模块，用 Node.js 24.10.0 执行。两个 CCX 模块通过指针读写静态数据、BSS 和栈对象，验证宽度转换、递归及栈恢复。同一用例在 Linux RV64、AArch64 和 x86-64 上执行成功。回归还检查 Wasm 内存越界、栈耗尽、独立对象的私有符号和跨对象数据重定位，以及目标不匹配、签名冲突、重复和缺失定义的诊断。[Wasm 回归](../../tests/wasm.sh)

冷构建生成两个对象，暖构建复用两个对象，最终模块逐字节一致。修改静态初值时复用调用方对象，修改公开函数签名时重编调用方，改变目标的 `char` 符号规则时两个对象均重新生成。原生 Wasm 套件通过 18 个测试并到达全部 109 个变异体，检出 106 个。三个存活项分别改变缓冲区增长、超限保护和链接器文本缓冲区的分配长度。[原生测试](../../tests/native/wasm.ccx)

使用 `7be9691` 验收的 Stage 3 作为同架构种子，沿用 [三代重建命令](#裸机-elf-链接验收记录)。Stage 2 和 Stage 3 字节一致。两代编译器分别运行 `sh tests/wasm.sh COMPILER --compile-only OUTPUT_DIR`，生成的 Wasm 产物逐字节一致。`memory.wasm` 与 `objects.wasm` 在五种宿主上的 SHA-256 分别为 `c5cb811decd91d7f03ac5998a9856e61257e94ad9255ee8b3c39038e077e115c` 和 `772270ba92d5c65c693298604e882e6ff2aee783d93363522d8eb77662a18ae1`。

| 目标 | 重建种子 SHA-256 | Stage 2、3 SHA-256 |
| --- | --- | --- |
| Linux RV64 | `2605256d3575ac9d573006718b8a11ec4b5f5e96e49fbe4dcffd0d1f66059719` | `ecc6f96cadc8bd3c6f4d5d6beba760e269e41916cb66b6dd0f7bdaa9e8a7983b` |
| Linux AArch64 | `e37ccaa382e2ad71cbcb83635925ab7702d6e39e26402d9ef3753dfde41ad3ba` | `d30679a2417ae3aa2426d110994324674e6ddde1d9c060ff5957f86a48b3203b` |
| Linux x86-64 | `2ff268ce0328aae5d5e3ea2e93199cf2a433aef5ae4a96948202580bb80afbec` | `0deffda36f76e0c9afa52eb4847f869524eadad25a91e5167987885bbc8d74e1` |
| macOS ARM64 | `200c973aa0d5586533d46269282fcb5280507b0abe7d9b81eca4ae671ff2a536` | `74fd970f8ad6a85d0a8c11b7d3b67f5972c269ecade52cef79237600587758e5` |
| macOS x86-64 | `9fdc61b3f6aee87a5bddda44efd4ee0b134e564d053b92e918c97049ec71a2a3` | `511b4f5e64429bb1dbc40f18d99629bd083b79b8b6ec9b18975e57f35ed01e79` |

### 第 5 阶段终审修复

回归覆盖旧清单显式导出私有函数、仅改变导出项时复用已有对象，以及另一个对象对该私有函数的引用仍然报未定义。约 18 MB 的 CCX 对象可独立链接，所得模块与直接编译字节一致。相同数据通过模块清单构建时，暖构建复用对象。另验证对象读取和写入会拒绝超出 64 MiB 的输入或产物。原生套件通过 24 项测试，检出 112/115 个变异体，三个既有存活项继续登记。[Wasm 回归](../../tests/wasm.sh) · [原生测试](../../tests/native/wasm.ccx)

用上表 `2b9795b` 的 Stage 3 作为种子，沿用同一三代重建命令和 `-O0` 冷构建。各目标的 Stage 2 和 Stage 3 逐字节一致。

| 目标 | 修复后 Stage 2、3 SHA-256 |
| --- | --- |
| Linux RV64 | `f35304c1000cf63759043aa4a44d5368ed23cc742f9dc710da5658884ec5a062` |
| Linux AArch64 | `0fcab16dc36216ec4e1e11ba719d0d7dbe8f910bbd9cc1659ffb58182b8aaa0d` |
| Linux x86-64 | `1ee39efb6c639bde1ec8140a2c8e59d1b9a1e59816409d20d7fb2af270d5108b` |
| macOS ARM64 | `6e6aea50ce6eb2d0ff0185e9fdf88c6340104f7d89d3a039bd5e147a4304170f` |
| macOS x86-64 | `1f9d2244f0a6d82c9842f072666ebb23d315db43eefd5b6bce9b9172a7a113ea` |

### 裸机与 Wasm 审核回归

裸机 ELF 的 12 项原生测试检出 33/34 个变异体，覆盖地址范围、布局对齐和程序头。Wasm 的 30 项原生测试检出 173/176 个变异体，覆盖比较指令选择、访存对齐、栈帧、函数签名和导出优先级。两套用例都到达了所有变异体，已有存活项继续登记。[裸机私有函数测试](../../tests/native/private/elf.ccx) · [Wasm 私有函数测试](../../tests/native/private/wasm.ccx)

命令行回归检查裸机入口、启动配置和保留符号，以及 Wasm 导出选项、对象读取、对象写出和模块尺寸上限。PR #3 在 `3c3f986` 上的 Linux 作业已使用 WABT 1.0.34 校验并用 Node.js 22.23.5 执行 Wasm 用例。[GitHub CI 记录](https://github.com/chinayangxiaowei/ccx/actions/runs/47628696218)

用上表 `3c3f986` 的 Stage 3 作为同架构种子，沿用 [三代重建命令](#裸机-elf-链接验收记录)。各目标的 Stage 2 和 Stage 3 逐字节一致。

| 目标 | Stage 2、3 SHA-256 |
| --- | --- |
| Linux RV64 | `0ac646ffb9d9ec733255f97ac4384b14d1cf161957ef9d7aec3991e429c61b58` |
| Linux AArch64 | `41b30d5bcc82bb5dc00dedb29cc740448d3edb27972b14657fee96ab03b0d35b` |
| Linux x86-64 | `67bd9e374f1e85f7f2514e3edd66aa5d962ab6c30e0953bc1c5ddc3c8b9e9b70` |
| macOS ARM64 | `3c4334ccc7297edba691f89dba5cfa86cdc69ebfd029d20e764c48b31d621e47` |
| macOS x86-64 | `c7907b627f915bef417688acd1a3e459c490f3e9164a99ec68dd0e5c55bd8f53` |

## 提交与自举验收

每个阶段形成可独立评审的提交，并在提交前运行完整 `make quality`。新增解析、布局、重定位和指令编码逻辑用原生单测及变异测试覆盖。测试随修改模块补齐正反例，执行回归分别用 QEMU 系统模拟和独立 Wasm 运行器。CCX 直接读取仓库输入，完成 ELF 与 Wasm 的编译和链接。[提交门禁](../../AGENTS.md#提交门禁)

改动共用后端、数据布局或构建驱动时，保留已有目标回归和已验收 Linux、macOS 的三代自举，记录 Stage 2 与 Stage 3 字节比较和 SHA-256。旧种子读不懂新语法或新目标配置时，先建立并记录过渡种子。再用重建的编译器交叉生成裸机 ELF 和 Wasm，比较两代的生成结果，并在各自的运行环境复核语义。[自举流程](../../AGENTS.md#自举流程与迁移验收)
