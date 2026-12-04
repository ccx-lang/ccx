# 可自举、目标可描述的 C 编译器

编译器提供 C 和文本 IR 两个入口，共用同一套后端。后端将 IR 直接编码成机器码，写出 ELF 或 Mach-O 对象，并用内置链接器生成对应平台的可执行文件。目标包描述 ISA、选指规则、ABI 和平台约定。编译器与最小运行时采用可自编译的 C 子集实现。

首个运行平台假定为小端 Linux，首个目标为 RV64IM/LP64。RV64IM 限定输出指令集，实际执行环境还需满足 Linux 自身的硬件要求。随后用 AArch64 和 x86-64 验证可移植性。这里的 Arm 和 x86 分别指 AArch64 和 x86-64。32 位变体可使用独立目标包，初期验收覆盖上述三个 64 位目标。

## 数据流

```mermaid
flowchart LR
    C["C 源码"] --> FE["解析、类型检查"]
    FE --> IR["带类型的 IR 与验证器"]
    TXT["文本 IR"] --> IR
    IR --> OPT["按策略优化 IR"]
    OPT --> SEL["合法化、ABI 降低、选指"]
    SEL --> MIR["机器 IR、寄存器分配、栈帧"]
    MIR --> ENC["机器码编码、修补项"]
    ENC --> OBJ["ELF 对象"]
    OBJ --> LINK["内置静态链接器"]
    LINK --> EXE["ELF 可执行文件"]
    T["目标描述包"] --> FE
    T --> SEL
    T --> MIR
    T --> ENC
    T --> LINK
```

| 组件 | 职责 |
| --- | --- |
| 前端 | 实现 C 声明、类型检查、初始化、常量表达式。根据目标数据布局计算整数宽度、对齐和结构体字段偏移。成员调用在这一层解析为普通函数调用。 |
| IR | 带类型的控制流图。临时值用 SSA，局部可变对象首版通过栈槽、load 和 store 表达。支持全局变量、符号地址、直接与间接调用。 |
| 优化层 | 在 IR 验证器与后端之间按策略运行变换。 |
| 后端 | 将 IR 合法化为目标支持的形态，按 ABI 降低调用与返回，执行选指、寄存器分配和栈帧布局，最终生成字节与重定位。 |
| 对象与链接 | 自行读写 ELF64。静态链接阶段布局节、解析符号、应用重定位并写入可加载段。 |
| 运行时 | 随项目提供 Linux 启动代码、系统调用封装、文件与内存原语，以及生成代码需要的辅助函数。 |

## 结构体成员函数

成员函数适用于具有文件作用域 tag 的结构体。以下写法在结构体中声明方法，再于文件作用域以 `Tag::name` 定义。显式接收者 `self` 让函数签名直接对应 C 调用约定。模块还可以使用 [impl 块](#模块中的-impl-块)定义方法。

```c
struct Counter {
    int value;
    void add(struct Counter *self, int delta);
    int get(const struct Counter *self);
};

void Counter::add(struct Counter *self, int delta) {
    self->value += delta;
}

int Counter::get(const struct Counter *self) {
    return self->value;
}

struct Meter {
    struct Counter counter;
};

int main(void) {
    struct Meter m = {0};
    m.counter.add(42);
    return m.counter.get() == 42 ? 0 : 1;
}
```

- `obj.f(x)` 从 `obj` 的静态类型查找方法，以对象地址作为第一个实参。`ptr->f(x)` 直接传递指针。接收者只求值一次，与其他实参之间沿用 C 的求值顺序规则。
- 点调用要求接收者是可取地址的左值。因此 `make_counter().get()` 和以 `register` 声明的对象上的点调用会报错。接收者指针遵循常规 C 限定符转换，`const` 对象可以调用以上的 `get`。
- 方法和字段共享同一个成员命名空间，同名时报错。普通函数指针字段仍按 C 的字段读取与间接调用规则执行。每个方法名只有一个签名。方法定义必须与声明一致。
- 方法只加入类型的成员符号表。结构体布局、初始化和复制仅处理数据字段。嵌套字段可按值组合，也可通过指针引用其他对象。方法调用沿字段路径显式访问，类型系统只做普通结构体成员查找，因此没有继承、隐式转发或虚表。
- 每个方法在 IR 中是一个普通函数符号。跨翻译单元使用根据结构体 tag 和方法名生成的稳定符号，使用项目保留前缀与长度编码。多个 C 翻译单元可以提供一致的声明，具有外部链接的方法只定义一次。首版方法语法仅支持调用，回调用普通 C 包装函数表达。

前端按 C 的 tag 作用域绑定接收者类型。首版方法具有外部链接，因此参与方法定义和调用的 tag 在一个链接映像内标识同一个兼容类型。跨模块通过导出的结构体声明共享接收者类型。对象文件记录实际引用与定义的方法签名及接收者布局，内置链接器诊断同名方法的签名或布局不一致。方法符号编码示例为 `__ccx_m_7_Counter_3_add`，长度以字节计算。编译器为此保留 `__ccx_m_` 前缀。

解析时先用现有 C 声明符语法识别完整声明。结构体成员声明只有最外层类型为函数时才进入方法表，因此 `int (*callback)(int)` 仍是数据字段。文件作用域的 `Tag::name` 仅用于匹配此前声明的定义。调用降低时先为接收者生成一个地址值，再将其插入实参列表。下面两条表达式的第一实参分别来自字段地址和一次函数调用的结果。

```c
m.counter.add(42);         /* __ccx_m_7_Counter_3_add(&m.counter, 42) */
next_counter()->add(1);    /* __ccx_m_7_Counter_3_add(next_counter(), 1) */
```

语言以编译器自身构建所需的 C 子集为基线，包括整数、指针与函数指针、数组、结构体、枚举和多翻译单元。语言验收覆盖自举清单实际使用的源码、项目运行时模块，以及本节定义的结构体成员函数扩展。额外语言特性按具体需求提出并单独验收。

后续语言和编译器改进见 [待办清单](TODO.md)。

## IR 契约

每个模块记录 IR 版本、目标和数据布局标识。文本 IR 可直接输入，也可由 C 前端输出，用同一验证器检查 SSA 支配、块终结、类型、对齐、调用签名及符号引用。目标布局影响过的模块只能交给匹配的目标布局。更换 ABI 时从 C 或其他尚未固定布局的源输入重新降级。

```llvm
ir 1
target riscv64-linux-lp64

func @add1(%value: i32) -> i32 {
entry:
  %sum = add.wrap.i32 %value, 1
  ret %sum
}
```

示例是本项目的 IR 记法。整数类型采用固定宽度，符号性由比较、除法、右移和扩展操作表达。指针偏移以字节为单位，读写显式带类型、对齐和 volatile 属性。前端负责整数提升、短路求值和 C 对象语义，ABI 降低负责寄存器实参、栈实参和隐藏返回指针。ABI 降低后的机器 IR 显式记录固定寄存器、隐式读写、寄存器别名和调用破坏集合。首版后端可将多数临时值放入栈槽，再用保留的临时寄存器完成指令；调用、溢出槽与帧布局正确后再加入线性扫描分配。

IR 基础指令集包括整数运算与转换、对象地址与字节偏移、内存读写、基本块分支及函数调用。用块参数表示合流值，边上传递的实参数目和类型必须匹配块参数。例如 `br join(%sum)` 将 `%sum` 传给 `join(%result: i32)`。机器 IR 用边上的并行复制消解块参数，遇到环时借助临时位置。聚合值保留类型和布局描述供 ABI 分类，首版可用内存槽和定长复制承载。陷阱、环绕及有符号操作由各自的 IR 指令约定；前端只在 C 允许的范围内选择语义。例如普通有符号加法可以降级为环绕运算，因为 C 已将溢出输入定义为未定义行为。

## IR 优化策略

`-O0` 为默认策略，验证 IR 后直接进入既有输出路径。`-O1` 依次运行局部标量提升、SSA 常量传播与折叠、常量分支简化、不可达块与无用纯指令清理，随后重新验证 IR。策略在优化层定义为有序的函数级变换列表，供 C、文本 IR 和模块构建共用。[优化实现](src/optimize.ccx)

`-O1` 以明确的整数宽度处理环绕、位运算、比较、合法位移和整数转换。编译器保留可达的调用、具有内存副作用的访问与可能触发异常的整数除法或取余。删去不可达块时，仍被引用的栈对象移至入口，保留其大小与对齐。常量传播使用 SSA 指令产生的常量。

```sh
./ccx -O1 --emit=ir tests/compile.c -o build/optimized.ir
./ccx -O1 --emit=exe tests/compile.c -o build/optimized
./ccx build bootstrap.ccx -O1 -o build/ccx-optimized
```

`--emit=ir` 输出所选策略处理后的可重读 IR。`-O1` 用于有 IR 的入口，包括编译生成对象与可执行文件。纯对象链接和宿主 C 投影会拒绝 `-O1`。模块缓存键包含优化策略。Linux 覆盖率构建可同时启用 `-O1`。可达探针保留，映射继续记录原始插桩位置。[优化回归](tests/optimize.sh)

### 局部标量提升

优化器检查局部栈槽的所有可达用途。在同一类型的全宽 `i32`、`i64` 或指针读写中，若栈槽地址不会逃逸且所有载入路径都已写入，可用 SSA 值替换读写。活跃值来自不同写入位置时，以块参数合流，并在分支边上补充实参。循环不变的单一写入直接复用其值。遇到易失访问、部分读写、类型混用、可能未初始化读取，或块参数和 SSA 定义达到容量限制时，保留对应栈槽。现有后端仍按其栈槽和临时位置规则分配 SSA 值。[局部提升用例](tests/promote.ir) · [循环执行用例](tests/promote.c)

死代码清理使用独立数组重建保留的 IR 指令。macOS 运行的 CCX 用 libSystem 的 `memcpy` 批量复制指令，静态 Linux 运行的 CCX 保留内联结构体复制。AArch64 Linux 自举的对照中，调用当前逐字节实现的运行时 `memcpy` 增加了编译耗时。

### 自举性能基准

`tools/benchmark_bootstrap.py` 使用同一个编译器和固定源码对比 `-O0` 与 `-O1`。每档预热一次，随后交替构建，关闭模块缓存并校验同档产物的 SHA-256 一致。报告包含墙钟时间、构建分阶段耗时、机器码节大小和产物摘要。记录性能趋势时使用相同目标、运行环境和源码快照。

```sh
python3 tools/benchmark_bootstrap.py ./ccx build/benchmark --target aarch64-macos-lp64
```

RV64 等跨架构验证环境可用 `--runner=qemu-riscv64` 启动对应的静态编译器。比较不同编译器时，可针对同一个 `--source-root` 分别运行基准。[基准脚本](tools/benchmark_bootstrap.py)

## 目标描述文件

首版采用版本化的小型文本 DSL，手写词法和解析器。XML 可以作为同一数据模型的另一种输入格式。目标包由下列几类数据组成。

| 描述 | 必须表达的内容 |
| --- | --- |
| ISA | 寄存器、寄存器类、重叠与子寄存器写入效果、状态位、特性、立即数约束和指令编码。 |
| 选指与合法化 | 带类型的 IR 匹配、操作数绑定、优先级、特性检查、合法化展开，以及机器操作的寄存器约束。 |
| ABI | 整数和指针布局、聚合传递与返回分类、参数和返回位置、栈对齐及寄存器保存规则。 |
| 重定位与对象 | ELF 或 Mach-O 的机器号及格式属性，重定位号、表达式、PC 基准、缩放、范围检查、位域写回及配对规则。 |
| 平台 | 进程入口、Linux 系统调用寄存器及编号、程序装载约定、启动序列与运行时对象。 |

以下片段定义一条 RV64IM 指令及其用途。RV64 的 `addiw` 进行低 32 位加法并将结果符号扩展到 64 位，这里实现的是 IR 的 i32 环绕加法。后续转成 i64 时，按 IR 的扩展语义生成相应操作。[RISC-V RV64I 规范](https://docs.riscv.org/reference/isa/unpriv/rv64.html)

```text
isa rv64im schema 1 {
    endian little
    register_class gpr width 64 encodings 0..31

    instruction addiw(rd: gpr, rs1: gpr, imm: signed<12>) {
        word32 {
            [6:0]   = 0x1b
            [11:7]  = rd
            [14:12] = 0
            [19:15] = rs1
            [31:20] = bits(imm, 11, 0)
        }
    }

    select add.wrap.i32(x, const k) when fits_signed(k, 12) {
        emit addiw(result, x, k)
    }
}
```

例如，`addiw a0, a0, 1` 的编码字是 `0x0015051b`，输出的小端字节为 `1b 05 15 00`。[RISC-V 指令编码表](https://docs.riscv.org/reference/isa/v20260120/unpriv/rv-32-64g.html)

回退规则为常量物化和寄存器加法提供实现。 目标规则可声明一条指令或用花括号声明有界指令序列。参与当前定长修补的分支、调用和地址指令各自保留单指令规则。编码引擎提供位字段写入、字节追加、条件前缀、字节序和立即数/位移原语。x86-64 目标包通过显式指令长度和位字段表达 REX、ModR/M、SIB、条件码和位移。通用发射器按规则计算指令序列的实际字节长度，重定位按目标指定的字段位置修补。ABI 分类使用有界条件和字段遍历，重定位使用受限整数表达式。选指按稳定优先级执行，合法化必须降低阶段或规模，并有展开上限。描述加载时校验版本、字段范围、引用、规则冲突和要求支持的操作覆盖。输入大小和嵌套深度也有限制。描述文件只能调用内置原语，XML 入口如有实现则禁用 DTD 与外部实体。规则缺失时报告目标、IR 操作与操作数类型。[Intel 指令编码手册](https://www.intel.com/content/www/us/en/developer/articles/technical/intel-sdm.html)

**可扩展性验收**。位宽、编码、调用规则或重定位方式在现有原语表达范围内的目标，只需新增描述和平台运行时数据。若某架构需要新的机制，先增加可通用的原语，再由描述选择它。核心通过同一接口读取描述并执行规则。验收时用同一个宿主编译器二进制，切换 RISC-V、AArch64 和 x86-64 目标包，从 C 和 IR 生成各自的可执行文件。再用一个小型虚构 ISA 的编码用例验证仅新增描述文件即可接入。 门禁通过 [test-isa.target](tests/targets/test-isa.target) 加载一套具有独立寄存器编号和变长指令格式的虚构 ISA，再比对 C 和文本 IR 各自生成的机器码黄金字节。

目标加载器输出经过验证的 `Target`，供前端读取布局、后端匹配规则、链接器应用修补。目标包清单声明 ISA、ABI、平台和启用的特性。三者 ID 连同模式版本组成目标身份。调用分类输出按顺序排列的寄存器、栈或间接位置及必要扩展。选指匹配成功后生成机器 IR，分配完成后才用物理寄存器编号编码。

上面的 `add1` 函数可以作为三个目标的黄金用例，测试时给 IR 绑定相应目标。表中是省去栈帧后的对应指令和 ABI 位置。首个后端若仍生成栈帧，可先对分配后的机器 IR 分别测试编码器。表中每条指令的字节已用本地 LLVM 汇编器单独核对，工具只用于校验设计示例。

| 目标及 ABI | 实参与返回位置 | 指令序列 | 函数机器码 |
| --- | --- | --- | --- |
| RV64IM LP64 | `a0` → `a0` | `addiw a0, a0, 1`，`ret` | `1b 05 15 00 67 80 00 00` |
| AArch64 AAPCS64 | `w0` → `w0` | `add w0, w0, #1`，`ret` | `00 04 00 11 c0 03 5f d6` |
| x86-64 SysV | `edi` → `eax` | `lea eax, [rdi+1]`，`ret` | `8d 47 01 c3` |

## 从机器码到可执行文件

预先知道的指令操作数由编码器直接写入字节。对本地标签产生修补项，对尚未解析的符号产生 ELF 重定位。首版对距离尚未知的分支固定选用目标描述给出的保守长序列，布局后检查实际距离。后续再根据距离缩短编码。静态链接器校验代码模型范围，对超界目标报错。可执行文件以项目提供的 `_start` 为入口，由其从初始栈取出参数、调用 `main` 并退出。

第一版支持自产对象的多文件静态链接，处理全局和局部符号、未定义或重复定义、对齐、代码与只读数据、可写数据和 BSS。各目标实现 ELF 重定位和代码模型，例如 RISC-V PC 相对 HI/LO 配对、AArch64 页相对地址与页内偏移、x86-64 PC 相对位移及其加数。另可提供裸二进制输出，要求指定装载地址并在链接后解析全部重定位。动态加载、共享库、PIE、TLS、归档与通用外部对象互操作后续逐项增加。对不支持的对象特性给出明确错误。[RISC-V psABI](https://riscv-non-isa.github.io/riscv-elf-psabi-doc/) · [AArch64 ABI 与 ELF](https://github.com/ARM-software/abi-aa) · [x86-64 psABI](https://gitlab.com/x86-psABIs/x86-64-ABI)

Darwin ARM64 ABI、Mach-O 输出、运行时与自举的第一阶段实施顺序见 [macOS 原生输出与自举计划](MACOS_PLAN.md)。

目标描述用 `elf` 或 `macho` 声明对象格式。`macho` 记录 CPU 类型、子类型和部署版本。`rules.from 目标ID;` 从仓库的 `targets/` 读取同架构目标的指令与选指规则，当前描述继续提供自己的 ABI、平台和重定位。构建缓存纳入被引用描述的摘要。[macOS 目标包](targets/aarch64-macos-lp64.target)

`--target=aarch64-macos-lp64 --emit=obj` 从 C 或文本 IR 写出 ARM64 Mach-O 对象。模块清单通过 `--target-file=targets/aarch64-macos-lp64.target --emit=obj` 走同一输出路径。Darwin 的紧凑栈参数使用自然宽度和对齐。C 前端在 IR 参数位置保留 `i8s`、`i8u`、`i16s`、`i16u` 的传参宽度，函数体仍用 `i32` 进行整数运算。Mach-O 对象阶段使用 Apple `ld` 验证实际链接，覆盖跨对象调用和全局地址、紧凑栈参数、间接调用及聚合返回。[对象与 ABI 回归](tests/macho.sh)

macOS 目标的 `--emit=exe` 及模块构建通过内置链接器生成签名的 Mach-O。对象记录目标描述及共享规则的摘要，链接时校验兼容性。跨对象函数、全局数据、BSS 和带加数的指针重定位由内置链接器解析。目标包的 `libsystem` 声明提供动态导入名单。链接器生成调用桩、装载时绑定与重定位、确定性 UUID 和 SHA-256 ad hoc 签名。[Mach-O 后端](src/macho.ccx) · [对象与运行回归](tests/macho.sh)

ARM64 Mach-O 链接入口接受适用的外部 `MH_OBJECT`。可混合 Clang 与 CCX 对象，例如用 `clang -target arm64-apple-macos11.0 -c` 构建外部 C ABI 实现，再用 `ccx --target=aarch64-macos-lp64 --emit=exe` 链接。支持同目标版本下的整数、指针与聚合调用、普通代码和数据节、公共符号，以及分支、页地址、GOT 和指针重定位。基础链接路径忽略调试与展开元数据，并诊断超出支持范围的链接特性。[外部对象回归](tests/macho.sh)

macOS x86-64 由 `--target=x86-64-macos-lp64` 启用。目标包复用 Linux x86-64 的指令与 System V 整数调用规则，声明 Darwin 对象格式、RIP 相对重定位和 libSystem 导入。内部链接支持 x86-64 Clang 对象的常见分支、RIP 相对地址、GOT 和 64 位指针重定位。测试对拍 Apple `ld`、Clang `-O0` 与 `-O2`，在可用的 macOS 上执行生成的程序。[x86-64 目标包](targets/x86-64-macos-lp64.target) · [Mach-O 回归](tests/macho.sh)

三个静态 Linux 目标可链接 Clang 生成的小端 ELF64 `ET_REL` 对象。链接支持强符号、代码和普通数据节、BSS、函数指针与节内地址。每个目标包的 `.target.reloc` 文件声明外部重定位号及写回操作，原有 CCX 对象仍保留目标和 C ABI 签名检查。ELF 外部对象按符号名与约定匹配，普通 ELF 符号表没有函数签名。可用 `clang --target=目标 -fno-pic -fno-pie -c 源码` 生成对象，RV64 使用 `-march=rv64im -mabi=lp64 -mno-relax -mcmodel=medany`。支持范围为无 PIC、TLS、弱符号、公共符号或 COMDAT 的静态对象。调试与常规展开元数据不参与静态链接。归档 `.a` 按后续具体用例安排。[外部 ELF 回归](tests/elf_interop.sh)

## 零依赖与自举

静态 Linux 自举的依赖边界设在 Linux 进程接口。编译器、描述解析器、机器码编码器、静态链接器和最小运行时都在仓库内。构建驱动由编译器自身读取项目清单并编译、链接各翻译单元。自举和日常构建所需输入只有种子可执行文件、源码、目标描述和清单。运行时静态编入产物，提供文件操作、内存分配、字节操作和需要的软件算术辅助。各目标的启动和系统调用入口由同一编码器读取目标描述中的指令序列生成。

| 阶段 | 操作 |
| --- | --- |
| Seed | 首次用已有 C 工具链构建宿主版，以宿主平台能运行的编译器生成第一份静态 Linux 种子。随项目发布的是该静态种子，附源码版本、构建参数和摘要。发布用户可从种子直接启动，无需安装外部编译器。 |
| Stage 1 | 在目标 Linux 上运行种子，编译并链接仓库源码及运行时。 |
| Stage 2 | 运行 Stage 1，使用相同源码、描述和参数再构建一遍。 |
| Stage 3 | 运行 Stage 2 重建，比较 Stage 2 与 Stage 3 字节，并让两者跑同一语义及跨目标测试集。 |

初始种子由标准 C 子集实现，可通过项目内宿主适配层使用首次建种工具链的 I/O 和进程启动。当前自举源码使用支持模块和 `impl` 的 C 子集，静态种子调用项目自己的运行时。稳定符号与节排序，消除时间戳和绝对路径等随机输入。验收环境只提供 Linux、种子、源码和描述，核对构建期间没有启动外部编译器、汇编器或链接器，产物没有动态解释器或共享库依赖。字节一致性检验自举固定点，C 语义正确性另外验证。如果要求从更小的人工可审计种子开始，可另建一个最小 C 编译器或字节装载器，将它作为独立的启动链里程碑。

编译器主体只调用项目定义的宿主接口，由宿主版或 Linux 自带运行时实现。Linux 版在链接器处理入口和运行时辅助符号时生成系统调用入口所需的对象。这样首次建种时，宿主版可以交叉生成 Linux 静态种子，静态种子也能用相同流程生成下一代。构建清单记录模块、入口、目标包和输出，各阶段只改变负责执行构建的编译器文件。

`ccx build MANIFEST [--target-file=FILE] [-o OUTPUT]` 读取构建清单，在进程内编译源码并链接内存中的 ELF 对象。`target` 指定目标描述，`output` 指定默认输出。`-o` 和 `--target-file` 分别覆盖这两项。使用 `source` 可登记无预处理指令的 C 翻译单元。空行与以 `#` 开头的行被忽略，路径相对于运行目录。默认清单用 `module` 登记所有自举源码，用 `entry ccx.main` 指定编译器入口，并用 `link` 列出 C ABI 函数的实现模块。默认目标是 RV64，同一清单支持 AArch64 和 x86-64 目标覆写。[自举清单](bootstrap.ccx)

在仓库根目录准备种子。仅首次需要宿主 C 工具链。

```sh
make
mkdir -p build/bootstrap
./ccx build bootstrap.ccx -o build/bootstrap/ccx-seed
```

在 Linux RV64 上用种子逐代重建。

```sh
build/bootstrap/ccx-seed build bootstrap.ccx -o build/bootstrap/ccx-stage1
build/bootstrap/ccx-stage1 build bootstrap.ccx -o build/bootstrap/ccx-stage2
build/bootstrap/ccx-stage2 build bootstrap.ccx -o build/bootstrap/ccx-stage3
cmp build/bootstrap/ccx-stage2 build/bootstrap/ccx-stage3
```

已在 RV64 Linux 用户态模拟环境用同一清单生成种子与三个阶段，四份 ELF 字节一致。产物无动态解释器和动态段，自举系统调用跟踪没有发现创建或执行外部进程的调用。 为各阶段加上 `--target-file=targets/aarch64-linux-lp64.target` 或 `--target-file=targets/x86-64-linux-lp64.target` 可使用同一份清单自举另外两个目标。三种环境中的种子均与各自的三个阶段字节一致。

### macOS 自举

由支持 Mach-O 链接的 CCX 生成种子。之后只使用种子及仓库输入执行三个构建阶段。进程运行依赖 macOS 自带的 `dyld` 和 `libSystem`。

```sh
./ccx build bootstrap-macos.ccx -o build/ccx-macos-seed
python3 tools/bootstrap_macos.py build/ccx-macos-seed build/bootstrap-macos

./ccx build bootstrap-macos.ccx --target-file=targets/x86-64-macos-lp64.target -o build/ccx-macos-x86-seed
python3 tools/bootstrap_macos.py build/ccx-macos-x86-seed build/bootstrap-macos-x86 \
  --target x86-64-macos-lp64
```

自举验证工具在执行每代编译器前注册 Darwin 进程事件，记录执行、创建进程和退出，并检查原始字节一致性。签名、动态依赖及两代语义回归作为独立验收运行。已在 Apple Silicon 上的 macOS 15.7.2 验证 ARM64 原生运行及 x86-64 Rosetta 转译，两个目标的最低部署版本均为 11.0。[macOS 自举清单](bootstrap-macos.ccx) · [自举验证工具](tools/bootstrap_macos.py)

## 交付顺序与验收

现有宿主版支持 RV64 的整数与指针 IR、栈对象、内存读写、函数调用、块参数、分支及静态 ELF。文本 IR 以 `extern @name(%arg: i32) -> i32;` 声明其他对象提供的函数。对象输出记录 `R_RISCV_JAL` 调用重定位及函数签名，内置链接器检查目标、签名、重复定义和未定义引用。C 前端已经支持显式接收者、静态方法调用、字段组合、局部结构体、`const`、标量参数与返回值，以及基本控制流。C 和文本 IR 经过同一个验证器。

```sh
make check
./ccx --target=riscv64-linux-lp64 --emit=ir tests/members.c -o members.ir
./ccx --input=ir --emit=exe members.ir -o members
./ccx --input=ir --emit=obj caller.ir -o caller.o
./ccx --input=ir --emit=obj callee.ir -o callee.o
./ccx --target=riscv64-linux-lp64 --emit=exe caller.o callee.o -o demo
```

内存 IR 使用 `%p = alloc 8, 4` 定义字节大小及对齐，`%q = ptradd %p, 4` 计算字段地址，`store i32 %q, 42, align 4` 和 `%v = load i32 %q, align 4` 访问对象。 `align` 是调用方保证的最小字节对齐，手写 IR 省略时沿用访问宽度的对齐约定。写入 IR 的 C 前端按目标数据布局标注对齐。AArch64 和 x86-64 的目标描述允许对非对齐普通内存执行原宽度读写。RV64 将较低对齐的非 volatile 读写展开成字节操作，并拒绝无法保持访问宽度的非对齐 volatile 读写。参数可用 `i32`、`i64` 或 `ptr`，返回类型另外支持 `void`。成员函数的 IR 签名附加 `abi` 形状标识，保留跨文件检查所需的 C 签名和接收者布局信息。

可执行入口支持 `main() -> i32` 和 `main(i32, ptr) -> i32`。RV64 在带参数的入口通过目标包规则从初始栈加载 `argc` 和 `argv`，再跳转到 `main`，返回后由启动代码退出。[RISC-V Linux 启动代码](https://github.com/bminor/glibc/blob/master/sysdeps/riscv/start.S)

旧 C 预处理器和引导头文件归档于提交 `2548d4e`。当前 C 输入支持普通翻译单元，公共声明和平台选择可通过模块导入和 `#config` 表达。[宏迁移记录](EVOLUTION.md#平台配置与宏迁移)

文件作用域的 C 对象使用 `.data`、`.rodata` 或 `.bss`，可以用 `extern` 跨翻译单元引用。文本 IR 用 `global @count data 4, 4 = {42};` 声明大小、对齐和初始字节，用 `%p = addr @count` 取地址。RV64 对象用 `R_RISCV_PCREL_HI20` 和 `R_RISCV_PCREL_LO12_I` 成对重定位，链接器核对低位引用的局部锚点，再计算相对位移。[RISC-V psABI](https://riscv-non-isa.github.io/riscv-elf-psabi-doc/#pc-relative-symbol-addresses)

C 支持单层括号式函数指针声明，例如 `int (*callback)(int)`。普通字段、局部变量和参数可保存回调，调用按声明检查实参和返回类型。结构体回调字段使用普通 C 间接调用，成员方法调用继续传递显式声明的接收者。跨对象引用的函数可通过 `addr` 取地址。文本 IR 的 `%r = icall i32 %callback(i32 41)` 显式记录参数类型，RV64 目标包将其编码为带返回地址的间接跳转。

文件作用域的 `static` 函数和对象在文本 IR 中带 `local` 前缀，在 ELF 中使用 `STB_LOCAL`。链接器按输入对象和符号表索引解析这类引用，两份翻译单元可以各自定义同名的内部符号。 块作用域的 `static` 对象也落入静态存储，使用合成的局部符号并保留词法作用域。初始化在编译时完成，函数重复进入时保留该对象的值。

前端支持文件作用域和块作用域的 `typedef`、匿名结构体，以及有符号和无符号的字节与 LP64 整数。目标描述给出普通 `char` 的符号性，并将其纳入 IR 和 ELF 对象的数据布局校验。三个目标的 `_Bool` 使用一个字节存储，整数和指针转换产生 0 或 1。`short` 按 16 位存储并遵循整数提升，`long long` 在 LP64 上仍独立于 `long` 的转换级别。三个后端均按符号性降低半字载入、存储和窄化转换。`_Alignof`、`__builtin_offsetof` 和 `_Static_assert` 可在编译时查询或验证结构体布局。[RISC-V psABI 的 C 类型规则](https://riscv-non-isa.github.io/riscv-elf-psabi-doc/#cc-type-representations)

前端支持文件作用域枚举、整型常量界限的定长数组、多维下标、数组参数调整和列表初始化。结构体可以按值包含数组并整体复制。 联合体成员共享起始地址，整体大小按最大成员的大小与对齐计算。联合体支持初始化、赋值、按值传递和返回。数组、枚举和静态整数初始化共用常量表达式求值，检查除零、移位范围和有符号溢出。 外层数组长度可由初始化列表推导。字符数组支持相邻字符串和带花括号的字符串初始化，并按数组界限处理末尾的零字节。

RV64 的整数聚合实参通过 IR 的 `byval(大小, 对齐)` 保留布局。最多两个机器字的小聚合可使用寄存器或栈，只剩一个寄存器时也支持拆分传递。更大的聚合用指向调用者副本的地址传递。接收者可以修改自己的按值实参。ELF 链接时检查 `byval` 布局的一致性。目前支持对齐不超过 8 字节、大小不超过 4096 字节的聚合实参。 同样大小范围内的聚合体可以按值返回。IR 函数以 `-> byval(大小, 对齐)` 声明这种返回，调用用 `call byval(大小, 对齐) %dest, @f(...)` 指定独立的可写结果存储。RV64 用目标包声明的一或两个返回寄存器传递小聚合，用首个入参寄存器传递大聚合的隐藏返回地址。链接器识别包含聚合返回信息的类型记录，也能读取原有的标量返回对象。[RISC-V 整数调用约定](https://riscv-non-isa.github.io/riscv-elf-psabi-doc/#integer-calling-convention)

前端将 `volatile` 限定的对象读写表示为 `load volatile` 和 `store volatile`。访问聚合字段时保留外层限定符，丢弃标量表达式的值时仍会执行其中的 volatile 读取。隐式指针转换检查 `const` 和 `volatile` 两种限定符。

C 支持前缀和后缀自增自减，包括指针按元素大小移动。直接调用 `_Noreturn` 函数会终止当前 IR 块，目标描述为 `unreachable` 提供陷阱指令。

前端支持 `for`、`while`、`do while` 以及循环中的 `break` 和 `continue`，支持普通字符串、标量显式转换、指针差和整数除法。IR 支配检查按入口可达性处理控制流，允许不可达块存在。仓库自带的词法分析模块可由宿主版 `ccx` 编译为 RV64 对象，与项目运行时模块静态链接并运行测试。[词法分析模块](src/parse.ccx)固定源码和目标包下，已在 RV64 Linux 用户态模拟环境用自产编译器逐代重建 Stage 2 和 Stage 3，两代静态 ELF 字节一致。构建清单驱动可在单进程内完成同一流程。

AArch64 目标包已支持整数和指针 IR、C 成员函数、静态链接和自举。AAPCS64 的大聚合返回地址使用独立的 x8 寄存器，放不进剩余参数寄存器的小聚合完整进入栈。ELF 代码地址使用页相对高位和符号页内低位。同一个编译器二进制能在 RV64 和 AArch64 目标包之间切换。[AAPCS64](https://github.com/ARM-software/abi-aa/blob/main/aapcs64/aapcs64.rst) · [AAELF64](https://github.com/ARM-software/abi-aa/blob/main/aaelf64/aaelf64.rst)

x86-64 目标包实现 SysV 整数和指针调用约定，支持字节长度可变的指令、指令末尾相对分支、RIP 相对地址和绝对数据重定位。小整数聚合使用寄存器或完整栈实参，大聚合按值落栈。大聚合返回使用隐藏指针。Linux 运行时模块从目标包导入系统调用号。[x86-64 psABI](https://gitlab.com/x86-psABIs/x86-64-ABI)

运行时按位运算使用 `and.i32`、`or.i32`、`xor.i32` 及对应的 `i64` 规则。移位使用 `shl`、`shr.s`、`shr.u`，宽度由提升后的左操作数确定。RV64 的有符号右移扩展符号位，无符号右移补零。复合赋值只求值一次左操作数并将结果转换回左操作数的类型。

每个模块最多容纳 512 个函数和 2048 个全局对象，机器码区上限为 2 MiB。自动对象最大为 64 KiB，大聚合的零初始化通过 IR 循环完成。IR 按需扩展每个函数的 SSA、基本块和操作表，当前上限分别为 4096 条定义、256 个块和 4096 条操作。门禁将命令行入口 `src/main.ccx` 等实现模块编译为 RV64 对象，用实际编译器源码覆盖表容量。

前端支持整数 `switch`、`case` 和 `default`，按提升后的控制类型转换和去重。控制表达式只求值一次，分支沿源码顺序贯穿。`break` 退出最近的循环或选择语句，`continue` 作用于最近的循环。初版将分派降为 IR 比较链。前端支持函数作用域标签和 `goto`。IR 的定长 `alloc` 在函数入口分配栈空间，允许分支跨过对象声明。声明的初始化只在执行到该声明时发生。

RV64 的 Linux 运行时用内核接口提供文件读写、诊断、进程退出和内存分配。可执行链接遇到符合签名的 `__ccx_syscall6` 引用时，从目标规则生成系统调用入口。该入口把第七个 C 实参移入 Linux 系统调用号寄存器，再执行 `ecall`。门禁会构建运行时、词法分析器与 IR 验证器模块，在目标环境创建文件并读回验证，再用自产的 IR 解析器解析并验证文本 IR。[Linux RV64 系统调用约定](https://github.com/torvalds/linux/blob/master/tools/include/nolibc/arch-riscv.h) · [Linux 系统调用号](https://github.com/torvalds/linux/blob/v6.12/include/uapi/asm-generic/unistd.h)

静态指针初始值可以引用字符串、静态对象的直接地址、数组首元素或函数。文本 IR 用 `reloc @table, 0, @name;` 表示在对象中写入符号地址。RV64 目标包声明绝对重定位类型，ELF 对象用 `.rela.data` 和 `.rela.rodata` 保留这些引用，链接时检查范围、重叠和未定义符号。当前支持零加数的直接符号地址。[RISC-V ELF 重定位](https://riscv-non-isa.github.io/riscv-elf-psabi-doc/#relocations)

RV64 目标包用 `auipc` 与 `jalr` 编码直接调用。链接器按目标描述拆分 PC 相对偏移并检查范围与对齐。启动时传入 `argc` 和 `argv` 的跳转超过 `jal` 的范围时使用同一对指令完成尾跳转。旧对象里的 `R_RISCV_JAL` 调用仍可链接，保留其原编码范围。[RISC-V ELF 重定位](https://riscv-non-isa.github.io/riscv-elf-psabi-doc/#relocations)

| 里程碑 | 成果和验收 |
| --- | --- |
| 1. IR 到 RV64 机器码 | 手写 IR 经过描述生成已知机器码。在 Linux RV64 上运行含整数运算、控制流和调用的 ELF。覆盖立即数边界、跨对象调用与全局地址、超出寄存器数的实参、栈帧和错误输入。 |
| 2. C 与成员函数 | 编译示例、嵌套组合、带副作用的接收者、const、跨文件方法声明与定义、函数指针字段和 C 控制流。验证结构体布局与纯数据版本一致。 |
| 3. RV64 自举 | 预处理与 C 子集补齐到可以构建编译器本身。完成三阶段重建、字节比较和静态产物检查。 |
| 4. 目标描述移植 | AArch64 验证第二套定长 ISA 和聚合 ABI，x86-64 验证变长编码、重叠寄存器与标志位。先运行手写 IR，再运行同一 C 测试集。通过交叉编译产生目标本机编译器，并分别在目标 Linux 上自举。 |

建议 CLI 如下，实际实现时两个输入入口共享诊断和输出选项。

```sh
ccx --target=riscv64-linux-lp64 --emit=ir demo.c -o demo.ir
ccx --input=ir --emit=obj demo.ir -o demo.o
ccx --target=riscv64-linux-lp64 --emit=exe demo.o -o demo
ccx target check targets/riscv64-linux-lp64
ccx build bootstrap.manifest
```

## 模块构建

`ccx build` 的清单可以用 `module 名称 源码路径` 登记模块，并用 `entry 模块名称` 选择提供 `main` 的模块。模块源码以 `module 名称;` 开始，用 `import 名称 as 别名;` 显式声明依赖。驱动读取可达模块的开头以建立依赖图，再按依赖顺序分析各模块。导入方通过别名访问已分析的导出声明。可执行构建为含定义的模块依次生成 ELF 对象，并由内置链接器与清单中的普通 C 源码产物一起链接。模块清单也可用 `ccx build MANIFEST --emit=obj` 将可达模块写成单个 ELF 对象。跨构建复用模块接口与对象的设计及验收见 [自身迭代计划](EVOLUTION.md#依赖分析与构建性能)。

可执行构建可用 `--cache-dir=DIR` 保存已解析的模块接口及其 ELF 对象。缓存键包含格式版本、编译器可执行文件、目标描述、优化策略、模块源码、入口选择与已启用的直接导入接口摘要。校验通过的记录恢复类型、声明和链接信息，命中时省去源码语义分析与对象生成。缺失、校验失败或共享 C 链接声明的上下文变化时重新分析。多个构建可向同一目录原子发布各自的记录。用 `--stats=FILE` 记录分阶段纳秒耗时、实际扫描和分析的模块数，以及对象生成和复用情况。语义阶段耗时包括缓存校验和接口恢复。默认直接从源码构建。[Linux 通用系统调用](https://github.com/torvalds/linux/blob/v6.12/include/uapi/asm-generic/unistd.h) · [Linux x86-64 系统调用](https://github.com/torvalds/linux/blob/v6.12/arch/x86/entry/syscalls/syscall_64.tbl)

模块可用 `extern "C"` 声明或定义使用普通 C 链接名称的函数和对象。这个绑定在声明它的模块内可见，用于在迁移期与旧 C 单元及目标包提供的系统调用入口共用符号。声明接口可用 `export extern "C"` 公开某个绑定，使导入者用模块别名引用同一个 C 链接符号。公开范围按声明模块检查。[混合链接示例](tests/modules/abi_build.ccx)

目标包可声明 `platform OS ARCH ABI;` 和 `syscall NAME NUMBER;`。模块导入前的 `#config[条件]` 可读取目标的 OS、架构和 ABI。构建从 `entry` 指定的模块和 `link` 指定的链接根发现启用的依赖。模块可通过 `target.linux` 导入 syscall 编号，通过 `target.layout` 导入 `CHAR_BIT`、`CHAR_MIN` 和 `CHAR_MAX`。对应的例子见 [平台模块](tests/modules/platform.ccx)。

### 模块中的 `impl` 块

新模块可以用 `impl Tag { ... }` 定义结构体方法。每个方法的定义同时提供签名。`impl` 是上下文关键字，在普通声明和表达式中仍可作标识符。

```c
module util.counter;

export struct Counter {
    int value;
};

impl Counter {
    void add(int delta) {
        self->value = self->get() + delta;
    }

    int get(void) const {
        return self->value;
    }
}
```

- `impl` 位于模块文件作用域，目标必须是本模块已经定义的具名结构体。同一结构体可以有多个块，方法名与结构体字段及其他方法共享同一命名空间。
- 块内是实例方法定义，接收者隐式命名为 `self`，尾置 `const` 对应指向只读对象的指针。编译器先登记整个块的方法签名，再分析各方法体，因此同一块内可以调用在后面定义的方法。块与块之间按文件声明顺序查找。
- 方法沿用结构体的导出规则。导出完整结构体时，公开方法签名进入模块接口摘要。改动方法体可以复用导入方的缓存，改动公开签名会重新检查直接导入方。布局、调用规则和链接符号与原方法语法一致。
- 模块仍支持结构体内声明加 `Tag::name` 定义的写法，其中接收者可显式声明或省略。宿主 C 输出使用 `impl` 方法定义，方法签名中的类型应在签名之外定义。

[两模块示例](tests/modules/build.ccx)展示跨模块调用、隐式 `self`、尾置 `const` 和接收者单次求值。

## CCX 原生覆盖率

`--coverage-map=FILE` 为 Linux 可执行文件启用插桩，适用于单个 C 文件和 `ccx build` 清单。前端在 CCX IR 中为函数入口、可执行语句以及自动对象的运行时初始化插入计数调用。短路运算、条件表达式、条件跳转和 `switch` 的逐个 `case` 比较分别记录真假次数。聚合复制和清零等内部控制流以及 `sizeof` 的未求值操作数不参与分支统计。

生成的程序从 `main` 正常返回后，把计数写到调用者打开的文件描述符 3，并传递 `main` 的退出码。覆盖率文件包含对应映射的 SHA-256 和小端计数器，报告工具可合并多次运行，并拒绝来自其他映射的计数。行报告按文件与行号累加各插桩点，分支报告按源码位置给出真假计数。两项百分比都可以单独设定阈值。

```sh
./ccx --emit=exe --coverage-map=example.map example.c -o example
qemu-riscv64 ./example 3>example.profile
python3 tools/coverage.py example.map example.profile --min-lines=70 --min-branches=60
```

首版限可正常返回的单线程程序，使用常规文件存放计数。崩溃或直接结束进程的运行不会刷新数据。覆盖率构建使用整次构建分配的计数器编号，关闭模块缓存。该指标的分母按上述 CCX 插桩规则计算。

用支持 `--coverage-map` 的静态种子执行 `make coverage-native`，可重建带插桩的 CCX，并用它执行 `tests/check.sh`。例如在 AArch64 Linux 上运行以下命令。可通过 `QEMU_RISCV64`、`QEMU_AARCH64` 或 `QEMU_X86_64` 指定继承文件描述符的运行器。种子需要模拟时用 `COVERAGE_SEED_RUNNER` 指定对应的执行程序。

```sh
make coverage-native COVERAGE_SEED=./ccx-stage3 COVERAGE_TARGET=aarch64-linux-lp64
```

原始计数和 `coverage.json` 保存在 `build/native-quality/run.*`。用 `COVERAGE_MIN_LINES` 和 `COVERAGE_MIN_BRANCHES` 设置独立阈值。这条构建、运行和报告路径只使用 CCX 静态种子、目标运行环境与项目的 Python 报告工具。[报告工具](tools/coverage.py) · [自测驱动](tools/coverage_check.sh)

## 开发门禁

`ccx build MANIFEST --emit=host-c -o FILE` 提供开发验证使用的标准 C 输出。目前支持一个使用 C 链接声明的实现模块及其声明接口和目标常量导入。有源码接口时，清单用 `entry` 选择实现模块，构建器在 C 输出旁生成 `.deps.h`，供宿主编译器读取接口。构建先用模块前端检查源码，再生成带源码位置的 C。字节操作模块的宿主单元测试、LLVM 覆盖率、模糊测试和源码变异都使用该输出。目标运行回归直接编译同一个模块。宿主 `make` 从固定历史版本构建开发用 C 输出工具，生成编译器前端、目标描述、IR、机器码、ELF、构建驱动和命令行入口等模块的宿主 C。这些模块从共享模块导入类型和 C ABI 声明。仅提供源码快照的开发环境可通过 `HOST_VIEW_CCX` 指定对应的宿主工具。[字节操作模块](runtime/bytes.ccx)

宿主 C 输出依据前端已经解析的方法名和接收者类型，将 `impl` 中的方法表示为普通 C 函数。每个块先发出函数原型。定义和调用都使用同一个生成的函数名，接收者作为第一个参数。方法体保留原始源码行号，供 Clang 插桩和 LLVM 覆盖率报告使用。门禁用同一份用例生成宿主 C 与三个目标的 ELF，验证前向调用、`const`、函数指针字段和接收者单次求值。[宿主与目标共用的用例](tests/modules/impl_host.ccx)

宿主文件读写、诊断、缓存和系统 ABI 绑定均使用 CCX。宿主构建按自身平台选择 Linux 或 Darwin 绑定，macOS 自举清单选择相同的 Darwin 模块，并直接生成供 Apple `ld` 验证的编译器对象。Linux 静态自举清单继续链接系统调用运行时。编译器单元测试直接导入 CCX 类型与 ABI 模块，在宿主门禁中转成 C 执行。libFuzzer 驱动使用 C 的 `setjmp` 和 `longjmp`，从同一组 CCX 模块生成所需声明。[宿主运行时](runtime/host.ccx) · [平台绑定](runtime/host_platform.ccx) · [macOS 自举清单](bootstrap-macos.ccx) · [单元测试](tests/unit.ccx)

提交前运行 `make quality`。开发环境需要 Python 3.8+、一套含 `clang`、libFuzzer、ASan、UBSan、`llvm-cov`、`llvm-profdata` 和 `llvm-objcopy` 的 LLVM，以及 RV64 Linux 或能够运行 RV64 Linux ELF 的程序。把 LLVM 放进 `PATH` 时会选取对应工具，也可以显式指定工具目录。门禁会使用原生 RV64 Linux 或从 `PATH` 发现 `qemu-riscv64`。自定义运行器接收一个 ELF 路径并返回该程序的退出状态。

```sh
make quality
make quality QUALITY_ARGS='--llvm-bin /path/to/llvm/bin --rv64-runner /path/to/rv64-runner'
```

在使用 Homebrew LLVM 20.1.8 且 Xcode 链接器报 `invalid r_symbolnum` 的环境，可为本次门禁指定经典链接器。

```sh
LDFLAGS=-Wl,-ld_classic make quality \
  QUALITY_ARGS='--llvm-bin /opt/homebrew/opt/llvm/bin --rv64-runner /path/to/rv64-runner'
```

| 检查 | 通过条件 |
| --- | --- |
| CCX 单元测试 | 词法、指令编码边界、数据段对齐、IR 模型、指令覆盖和 SHA-256 测试通过。 |
| IR 指令回归 | 手写 IR 用例包含当前 15 类操作、整数转换及三个目标包的 `i32`/`i64` 二元算术和位运算。编译为各目标的 ELF 后检查执行结果，另核对 `unreachable` 的陷阱编码和指针操作的非法类型诊断。 |
| 编译和执行回归 | 已提交的正反例全部通过。C 和 IR 生成的 RV64 ELF 在对应 Linux 环境运行。普通 C 对拍用例与 Clang 原生编译结果相同。 |
| C 结构体布局 | 分别以 Clang 和本编译器针对 RV64、AArch64、x86-64 编译同一份普通 C 声明，比较大小、自然对齐、字段偏移、嵌套记录、联合体和数组步长。在本编译器的模块版本中加入成员函数，再与同一份 Clang 结果比较。 |
| LLVM 覆盖率 | 宿主版生产源码的行覆盖率至少 88%，分支覆盖率至少 70%。 |
| CCX 原生覆盖率回归 | 检查未执行行、短路和循环的精确计数、多次运行合并、阈值失败，以及拒绝与映射不匹配的计数。用两模块程序验证跨模块计数。 |
| libFuzzer + ASan/UBSan | 默认运行 20,000 次，起始语料覆盖目标描述、文本 IR、C 源码和 ELF 对象。进程正常退出。 |
| 源码变异 | 单独重编译三个预定义变异，单元测试分别识别整数边界、立即数上限和数据对齐错误。 |

每次运行生成独立的 `build/quality/run-*` 目录，包括测试日志、LLVM JSON 与 HTML 覆盖率、fuzz 语料及崩溃样本目录。门禁失败返回非零状态。覆盖率来自插桩宿主版。自举阶段保留无外部工具的编译路径。AArch64 和 x86-64 Linux 可执行对应目标的回归，其他宿主可通过 `--aarch64-runner` 或 `--x86-64-runner` 指定运行器。将 `--compiler-under-test ./ccx-stage2` 加入 `QUALITY_ARGS` 后，门禁会用指定的编译器重复编译与执行回归，记录在 `candidate.log`。
