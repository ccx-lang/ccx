# CCX 编译器设计

CCX 接受 CCX 模块和文本 IR。C 源码由 C 编译器编译，其对象可与 CCX 产物链接。模块源码经前端生成 IR，与文本 IR 共用验证器、优化层和后端。后端读取目标包，直接编码机器码、生成对象并用内置链接器完成可执行文件。[CCX 语言参考](LANGUAGE.md) 定义源码语法与当前支持范围。

RV64IM、AArch64 和 x86-64 Linux，以及 ARM64 和 x86-64 macOS 均使用小端 LP64 并已通过自举验收。Linux 生成静态 ELF，macOS 生成依赖系统 `dyld` 和 `libSystem` 的 Mach-O。Windows x64 目标使用 LLP64，生成 COFF 对象和 PE32+ 命令行程序。

## 数据流

```mermaid
flowchart LR
    C["CCX 模块"] --> FE["解析、类型检查"]
    FE --> IR["带类型的 IR 与验证器"]
    TXT["文本 IR"] --> IR
    IR --> OPT["按策略优化 IR"]
    OPT --> SEL["栈帧布局、ABI 降低与选指"]
    SEL --> ENC["机器码编码与修补项"]
    ENC --> OBJ["ELF 或 Mach-O 对象"]
    ENC --> COFF["Windows COFF 对象"]
    OBJ --> LINK["内置链接器"]
    COFF --> LINK
    LINK --> EXE["静态 ELF 或 Mach-O 可执行文件"]
    LINK --> PE["Windows PE32+ 可执行文件"]
    T["目标描述包"] --> FE
    T --> SEL
    T --> ENC
    T --> LINK
```

| 组件 | 职责 |
| --- | --- |
| 前端 | 处理模块导入、C 声明、类型检查、初始化和常量表达式。根据目标数据布局确定类型大小、对齐和字段偏移，并把方法调用降低为普通函数调用。 |
| IR | 带类型的控制流图。临时值使用 SSA，局部可变对象以栈槽及显式读写表达。支持全局对象、符号地址、直接与间接调用。 |
| 优化层 | 在验证后按策略变换 IR，输出交给同一后端。 |
| 后端 | 分配栈槽，按 ABI 降低调用和返回，用目标包规则选指并编码为字节与重定位。 |
| 对象与链接 | 读写 ELF64 或 Mach-O。布局节、解析符号、应用重定位，写出 Linux 静态 ELF 或带系统库导入和签名的 Mach-O。 |
| 运行时 | 提供启动代码、文件和内存操作。Linux 使用系统调用，macOS 通过系统库实现宿主接口。 |

## 结构体成员函数

方法的声明、调用、接收者和可见性见 [CCX 语言参考](LANGUAGE.md#函数与结构体方法)。前端按静态结构体类型查找方法。点调用计算对象地址，箭头调用直接使用指针，并将该值作为普通 IR 函数调用的首个实参。函数返回的结构体本身就是新分配的临时对象。结构体类型的 `?:`、赋值和逗号结果仍指向原对象的存储，前端会在成员访问或方法调用前把它复制到新的栈槽。整体复制、按值传参和返回时直接读取原对象。

方法按所属结构体的类型身份与方法名生成稳定符号。类型身份带所属模块，例如 `example.counter` 模块中 `Counter::add` 的符号为 `__ccx_m_34_ccx.module.example.counter.Counter_3_add`，长度以字节计算。跨对象调用保留用于核对签名和接收者布局的 ABI 形状信息。数据字段参与布局，方法只登记在成员表中。

后续语言和编译器改进见 [待办清单](TODO.md)。

## IR 契约

每个模块记录 IR 版本、目标和数据布局标识。文本 IR 可直接输入，也可由模块前端输出，用同一验证器检查 SSA 支配、块终结、类型、对齐、调用签名及符号引用。目标布局影响过的模块只能交给匹配的目标布局。更换 ABI 时从模块源码等尚未固定布局的输入重新降级。

前端用当前定义数为形参、指令结果和块参数分配 `aN` 或 `vN`，直接追加唯一名称。推断表达式类型时可把定义数恢复到探测前的值，后续追加重用腾出的编号。文本 IR 和优化器提交名称后，验证重名再追加。两条追加路径共用类型检查、容量检查和定义初始化。[前端编号](src/c.ccx) · [IR 定义构造](src/ir.ccx)

SSA 查找可用前端生成的 `aN` 和 `vN` 名称定位候选定义，再核对完整名称。定义重排或候选查找失败时按定义顺序查找。块参数始终按定义顺序查找，标量提升期间暂存同名副本时仍取首项。[SSA 查找实现](src/ir.ccx)

IR 验证器每轮为函数和全局对象构建临时符号索引。表用完整名称核对冲突，同名时分别记录函数与数据的首个条目。数据重定位、跨命名空间冲突和函数体按原顺序验证。pass 改动符号后，下一轮从当前模块重新构建索引。[符号验证](src/ir.ccx)

验证支配关系时，按基本块与边的原顺序解析跳转目标，为每个目标串起入边。支配集合迭代只与可达前驱的集合求交，入口的集合固定为入口本身。自回边和重复边沿用同一交集规则，不可达块继续允许后续检查使用其原有的全位集合。[支配关系验证](src/ir.ccx)

前端在查找前将追加的函数和全局对象补入同一种索引。源文件声明和缓存接口恢复都保持符号编号。试探解析撤销临时全局对象时，若撤销范围已入表，则先丢弃索引，下一次查找从仍存活的名称重建。这样全局槽位可立即重用，声明合并和诊断继续取原有的符号编号。[前端查找](src/c.ccx)

清单构建在首个模块缓存未命中时为完整、已验证的 IR 建立同一种索引。待生成的各模块共用索引解析引用和数据重定位，按原顺序筛选本对象的函数、数据及重定位。对象视图中的私有符号改写只作用于本视图，整个生成阶段保持索引引用的名称和位置有效。[模块对象筛选](src/build.ccx)

```llvm
ir 1
target riscv64-linux-lp64

func @add1(%value: i32) -> i32 {
entry:
  %sum = add.wrap.i32 %value, 1
  ret %sum
}
```

示例是本项目的 IR 记法。整数类型采用固定宽度，符号性由比较、除法、右移和扩展操作表达。指针偏移以字节为单位，读写显式记录类型、对齐与 volatile 属性。ABI 降低负责寄存器实参、栈实参和隐藏返回指针。原生后端使用目标描述中的临时寄存器发射指令，默认以栈槽保存值。macOS ARM64 的 `-O1` 路径可为标量函数分配寄存器。

IR 基础指令包括整数运算与转换、对象地址与字节偏移、内存读写、基本块分支和调用。用块参数表示合流值，例如 `br join(%sum)` 将 `%sum` 传给 `join(%result: i32)`。块边实参的数目与类型须匹配目标块的参数。默认栈槽发射先暂存该边的全部实参，再填充目标块参数的位置。寄存器路径按位置依赖排定并行复制，遇到循环依赖时借用临时寄存器。聚合值保留布局供 ABI 分类，使用内存槽与定长复制承载。陷阱、环绕和有符号操作由具体 IR 指令定义。

## IR 优化策略

`ir_process` 调度模块级 IR 后处理。调用方提供有序的 `IRPass` 列表，每个步骤接收同一个可改写的 IR 模块、只读目标描述和由调用方持有的私有状态。调度器验证初始输入和每一步的产物。步骤生成的非法 IR 诊断带步骤名及失败位置。源码通过 `ir_prepare_source` 传入所有权，文本 IR 通过同一调度器验证与优化。[IR 后处理实现](src/ir.ccx) · [原生测试与变异计划](TESTING_PLAN.md)

`-O0` 为默认策略，验证 IR 后直接进入既有输出路径。`-O1` 先运行局部标量提升、SSA 值传播与折叠、分支简化和控制流清理，再沿控制流消除已证明的重复分支，然后进行循环规整与变换并重新验证 IR。控制流清理交替分析活跃性和转发块，收敛后删去不可达块和无用纯指令。策略在优化层定义为有序的函数级变换列表，供单文件模块、文本 IR 和模块清单构建共用。[优化实现](src/optimize.ccx)

`ccx build --stats=FILE` 在 `analyze_ns` 内单列 `source_analysis_ns`，计量自扫描结束到首次验证完整 IR 之前的分析。完整 IR 的准备阶段按 `pass <scope> <name> <runs> <ns>` 记录。`validation` 记录整模块验证，`function` 按登记顺序汇总有定义的函数，`module` 记录模块内联，`after-inline` 单列被改写调用方重新运行的函数步骤。每行的次数为执行该步骤的次数，耗时为对应各次的纳秒之和。模块内联耗时扣除了单列的调用方步骤。子步骤成本归入其所在的具名步骤，源码分析期间准备内联快照的时间计入 `source_analysis_ns`。从缓存恢复的声明不计入函数步骤的执行次数。仅请求统计时读取这些计时点。[登记与执行](src/optimize.ccx) · [统计输出](src/build.ccx)

`-O1` 以明确的整数宽度处理环绕、位运算、比较、合法位移和整数转换。标量恒等式和零字节指针偏移可复用现有 SSA 值，已知结果也可直接传播为常量。标量简化保留可达的调用、具有内存副作用的访问与可能触发异常的整数除法或取余。删去不可达块时，仍被引用的栈对象移至入口，保留其大小与对齐。[标量值回归](tests/ir/scalar_values.ir)

源码 `-O1` 在函数级优化后，对同一源模块的私有直接调用做一轮内联。候选须为带普通返回的单块叶函数，返回前至多有六条标量或内存操作，并使用可直接映射的 ABI 实参。克隆复用已经求值的实参，保留访存顺序、对齐和 `volatile` 属性，再对受影响的调用方重跑函数级优化。每个调用方至多展开八处，临时指令净增至多 24 条，同时检查指令与 SSA 定义容量。候选的原定义仍可供其他调用和取地址使用。[源码内联回归](tests/language/module_local_inline.ccx)

普通 `-O1` 清单构建也可内联直接导入模块的小函数。提供方从自己定义的普通 CCX 导出函数中选择候选。候选在简化前须为单块，至多有 32 条指令，且不含调用或符号地址。简化结果须满足同源内联的单块、操作数目和 ABI 约束。构建使用相同的文本 IR 快照处理新分析的提供方和来自缓存的提供方。内联前重新验证快照，并核对其签名与构建中的声明。跨模块与同源内联共用调用方预算，继续发射提供方的原定义。[跨模块内联回归](tests/import_inlining.sh)

SSA 值传播也可在基本块内复用先前计算的纯表达式。查找使用常量折叠和别名传播后的操作数，核对操作、类型和完整操作数。支持交换操作数的环绕加法与乘法、按位运算、相等与不等比较可以复用换位后的计算。查找范围限于同块内位于当前指令之前的指令。哈希冲突时，每次查找最多探测 16 项，达到上限时可替换表中的记录。内存访问、调用、栈分配和可能触发陷阱的算术保留独立求值。[局部冗余回归](tests/ir/local_redundancy.ir)

已知的整数位宽、掩码、合法的无符号右移、整数扩展与窄化，以及比较结果可提供上下界。优化器沿支配关系传播这些范围，在所有可能的操作数上结果相同时折叠比较。无符号比较按操作数位宽解释高位，跨过有符号零点的区间按完整无符号范围处理。未知的块参数和运算结果使用类型本身的范围。[范围回归](tests/ir/value_ranges.ir)

分支折叠按比较类型、谓词和全部操作数归并重复条件。比较产生的布尔结果可剥去最多八层与 `0` 或 `1` 的相等或不等判断，累计其真假方向。函数入口允许真假两种值，同组分支在每条边上传递其可能值，合流取并集。动态 SSA 操作数的定义支配使用它的同组比较，首次到达定义块的路径保留两种可能。回边重新执行定义时，分析仍从两种可能出发。各组基于原控制流完成分析后，统一折叠结果唯一的分支，再清理不可达块。[条件事实 IR 回归](tests/ir/guard_facts.ir) · [span 下标回归](tests/language/span_guard.ccx)

循环规整从深度优先遍历的回边筛出候选头块。绕开候选头块遍历可达块，将能从函数入口到达的前驱归为循环外入边。由头块支配的前驱形成自然回边。规整复用唯一的无条件外部前驱，或新增前置块汇集外部入边，按原类型和顺序转发块参数。函数入口也是循环头时，首次进入函数经新入口进入循环。控制流清理可穿透空入口的显式入边，调用者仍从第一块进入函数。规整所需的块、指令或参数超出容量时沿用原有入边。[循环 IR 回归](tests/ir/loop_normalization.ir) · [源码回归](tests/language/loop_normalization.ccx)

循环不变量外提沿自然回边逆向收集由头块支配的循环成员，按先外后内的顺序分析嵌套循环。操作数来自循环外或已经选中的外提定义时，环绕算术、按位运算、位移量为合法常量的移位、比较、转换及纯地址运算可移入前置块。外提允许在零次迭代的路径上计算这些值。访存、调用、除法、取余、栈分配和直接依赖栈分配地址的运算留在原块。有合成前置块时，块参数先于搬移的操作定义。已有前置块可在 IR 容量用满时接收等量搬移。外提如果留下新的空转发块，重新简化受影响的函数并规整剩余循环。[循环不变量 IR 回归](tests/ir/loop_invariants.ir) · [源码回归](tests/language/loop_invariants.ccx)

完全展开识别带独立前置块的条件循环头和沿单入边无条件链返回头块的路径。头块的整数参数从常量开始，回边按同一位宽对它加减常量，优化器逐次验证比较结果能否在八次循环体之后或更早退出。展开将每轮头块和循环体的指令按原顺序复制到前置块，并行转发块参数。最后一次头块求值仍在原头块执行，供退出边和循环外使用。含栈槽分配、超过 48 条复制指令或超出 IR 容量的循环沿用常规路径。每轮循环优化至多展开四个循环。[展开 IR 回归](tests/ir/unroll_fixed.ir) · [源码回归](tests/language/unroll_fixed.ccx)

受管循环可以在前置块读取局部强所有者的载荷地址与长度。前端为独立局部 `heap` 的下标保留元素步长与栈槽读取信息。堆访问和清理的来源标记独立于显式源码运算标记，生成的运行时调用不参与源码调用变异。优化器要求初始化写入支配前置块，并检查槽地址的全部用途。循环成员不能重绑定或释放该所有者，槽地址不能被复制或交给其他函数。循环内的调用可以搬迁句柄表，活跃所有者保护的载荷地址与长度保持有效。空句柄查询得到零长度和空地址，零次迭代及跳过访问的路径可以执行入口查询。每次下标仍在原位置按无符号长度比较并在越界时陷入。通过检查后计算同一元素地址，再交给地址递推。文本 IR、覆盖率构建和缺少所需指令规则的目标沿用既有访问路径。[堆循环回归](tests/language/heap_loop_hoist.ccx)

地址递推把规整循环内的 `base + i * stride` 改写为头块的指针参数。基址须在循环外可用，`i` 须为 i64 头块参数，字节步长为常量，乘积只供该地址使用。前置块根据入边实参初始化地址。回边根据该边原有的下标递增或递减量更新指针，按 64 位环绕计算增量。沿同一个分支的相同增量共用一次更新。变换保留原下标实参和退出条件，并在必要时清理新形成的空转发块。非零更新要求该回边原先经过地址计算。原生目标还须能直接编码更新的加法立即数。更新需要的指令、定义和边实参按 IR 容量预留。[地址递推 IR 回归](tests/ir/address_recurrence.ir) · [源码回归](tests/language/address_recurrence.ccx)

地址递推后，`-O1` 可给含越界检查的单入口循环生成两个版本。循环头与陷阱分支使用同一个 `i64` 无符号下标，前者检查 `i < N`，后者检查 `i < L`，两个上界均在前置块可用。前置块比较 `L < N`。该条件成立时执行原循环，保留首次越界前的操作和陷阱。否则执行紧跟分发点的副本，其中每次进入循环体都已证明 `i < L`。两条路径各自保留回边实参和地址递推。正常出口已有实参照常转发，原先直接读取的环内值改为由两条路径传入的出口参数。

一次优化中，每个函数在初轮和内联后重跑合计最多生成三个副本，每个副本至多八块和 48 条原指令。循环形状、栈槽身份、退出边或 IR 容量超出适用范围时保留原有检查。再次优化时识别已有分发条件，避免为同一检查重复生成副本。源码降低产生的堆外提检查有内部标记，保留已调优的堆循环布局。文本 IR 保留源程序的检查语义，并按可见的控制流和操作数决定是否版本化。[循环边界回归](tests/span_loop_versioning.sh)

出口规整按每条边离开的最内层自然循环给入边分组。若目标的入边属于同一退出组，直接使用原目标。若不同循环或旁路共用目标，每个离开循环的组先进入各自的出口块。出口块按原目标的类型和顺序转发实参，函数的隐式入口始终使用规整前的首块。每个混合目标一次预留全部分组所需的块、指令和定义，容量不足时保留该目标的原有入边。接近 IR 上限时，再次优化可把穿透空出口块释放的容量优先用于前置块，因而产生不同的分块。[循环出口 IR 回归](tests/ir/loop_exits.ir) · [源码回归](tests/language/loop_exits.ccx)

```sh
./ccx -O1 --emit=ir tests/language/compile.ccx -o build/optimized.ir
./ccx -O1 --emit=exe tests/language/compile.ccx -o build/optimized
./ccx build bootstrap.ccx -O1 -o build/ccx-optimized
```

`--emit=ir` 输出所选策略处理后的可重读 IR。`-O1` 用于有 IR 的入口，包括编译生成对象与可执行文件。纯对象链接和宿主 C 投影会拒绝 `-O1`。模块缓存键包含优化策略。Linux 覆盖率构建可同时启用 `-O1`。可达探针保留，映射继续记录原始插桩位置。[优化回归](tests/optimize.sh)

### 局部标量提升

优化器检查局部栈对象的所有可达用途。`-O1` 沿常量偏移识别数据对象内互不重叠的 `i32`、`i64` 和指针字段，并分别分析每个字段的读写。对象地址逃逸、访问重叠、越界、对齐不足、易失访问、窄读写或同一字段使用不同类型时，对象继续通过内存读写。Wasm `-O0` 的局部降低处理全宽标量栈槽。[聚合字段回归](tests/ir/aggregate_scalarization.ir)

若字段的所有载入路径都已写入，可用 SSA 值替换读写。活跃值来自不同写入位置时，以块参数合流，并在分支边上补充实参。循环不变的单一写入直接复用其值。遇到可能未初始化的读取，或块参数和 SSA 定义达到容量限制时，保留该字段的内存访问。[局部提升用例](tests/ir/promote.ir) · [循环执行用例](tests/language/promote.ccx)

死代码清理使用独立数组重建保留的 IR 指令。macOS 运行的 CCX 用 libSystem 的 `memcpy` 批量复制指令，静态 Linux 运行的 CCX 保留内联结构体复制。AArch64 Linux 自举的对照中，调用当前逐字节实现的运行时 `memcpy` 增加了编译耗时。

### 控制流简化

对于循环中原样传回的整数块参数，优化器逐条核对可达入边。只要存在统一的初值，且其余入边都传回参数自身，就用初值替换使用并删除对应边实参。不同初值和相互轮换的参数继续由边复制传递。指针参数保持原有形状，供地址递推和受管循环版本化使用。保留初值表达式原有的调用、易失访问和陷阱行为。循环不变量外提随后可识别这些已替换的操作数。[循环参数回归](tests/ir/loop_parameters.ir)

只有跳转的块可由前驱直接跳到后继。优化器按当前边的实参同时替换转发边的各项块参数，保留同一目标上实参不同的条件边。参数在本块之外有用处的块和纯转发环保留原有跳转目标。调用仍从首块进入函数，指向空入口块的显式边可以穿透。两条边的目标和所有实参相同时可以合并，条件的求值按原有活跃性规则保留调用、访存和可能触发陷阱的运算。[控制流回归](tests/ir/control_flow.ir)

### 原生标量寄存器分配

如果首轮分配已经使用调用保留寄存器且仍有值需要溢出，发射器用本函数尚未分配的调用保留寄存器容纳一部分溢出区间。首轮已分配的区间位置保持固定。新增使用的调用保留寄存器与首轮使用的寄存器一同保存和恢复。[调用寄存器回归](tests/call_registers.sh)

原生发射器在一次 `compile` 中按当前模块的被调函数编号复用已验证直接调用的 ABI 布局。第一次真正调用时计算实参位置、栈空间和聚合返回临时区，后续调用及条件跳转重发射共用同一布局。间接调用按指令记录的签名独立计算，覆盖率标记继续走专用发射路径。[调用发射](src/code.ccx)

macOS ARM64 目标包末尾的 `abi.leaf.registers` 声明可分配的调用者保存寄存器，`abi.call.preserved` 声明被调用者保存寄存器。`-O1` 在生成机器码前按活跃区间线性扫描分配 SSA 值。跨调用存活的判断使用调用后的同块用途和控制流上的出口活跃值。只活跃到调用点的实参、在调用处定义的结果及仅在其他路径上活跃的值可用调用者保存寄存器。跨调用存活的值使用被调用者保存寄存器或独立溢出槽。函数序言和返回路径分别保存和恢复实际分配的被调用者保存寄存器。函数自身或被调用函数有按值聚合参数或聚合返回值时，沿用栈槽分配。

如果标量调用结果仅用于一条边的实参，分配器可以让它使用对应块参数的寄存器。该寄存器上的其他值必须与结果区间互不重叠。调用后的同块读取、控制流上的出口活跃值和中间块的活跃值及参数定义用于判断块参数的旧值何时失效。结果跨调用时，目标寄存器仍须由被调用者保存。合并后由现有并行复制处理其余实参，函数序言按最终分配保存寄存器。[调用回归](tests/call_registers.sh)

在 Darwin 目标包的优化声明末尾加入 `opt.edge.coalescing;`，可以将同一检查应用于普通指令结果。结果须由指令定义，活跃区间从该定义延续到唯一的传参边，结果和目标参数都已分配寄存器。指令可在读完源操作数后直接写入参数寄存器。定义后的读取、其他后继仍活跃的旧参数和同寄存器上的重叠区间会阻止提前写入。合并一个结果后立即更新寄存器占用，后续候选继续检查已合并的区间。切换该开关区分 `-O1` 缓存，沿用现有 Mach-O 对象 ABI。随编译器提供的目标包默认只合并调用结果。[块边结果回归](tests/edge_results.sh) · [基准结果](OPTIMIZATION_PLAN.md#2-先改善原生标量代码)

Darwin 目标包在寄存器分配配置中用 `abi.direct.instructions` 列出支持直接使用已分配寄存器的指令。这些指令在写入结果前读取所有源，并保持所有未被结果覆盖的源寄存器。发射器对按顺序绑定独立操作数的单条算术、指针运算和标量访存使用该声明。常量、栈对象地址与溢出值仍按需装入临时寄存器。其他规则、逐字节访存及目标编码无法容纳所选寄存器的路径使用临时寄存器。结果规范化指令的寄存器约束和算术指令分别检查。回归覆盖源与结果寄存器重合、目标立即数边界、受限的寄存器字段、有符号的窄访存及带地址写回的未标记规则。[原生操作数回归](tests/leaf_registers.sh)

在启用寄存器分配的 `-O1` 中，Darwin 的 `opt.compare.branch` 可以把块末尾仅供跳转使用的比较降为相邻的 `CMP` 和 `B.cond`。分析在活跃性遍历中统计用途，包括两条边的实参以及其他块中的读取。连续的单用途布尔零值判断按极性合并，比较结果省去通用寄存器或栈槽。规范化的 i32 比较与 i64 比较共用 `compare.flags`，该规则比较完整的 64 位操作数且只写 NZCV。分支规则根据各自的有符号或无符号谓词读取 NZCV。目标在加载时校验规则绑定和短跳范围，区块摘要进入优化缓存键，Mach-O 对象可与原目标包互链。[条件跳转回归](tests/compare_branches.sh) · [Arm A64 条件跳转](https://developer.arm.com/-/media/Arm%20Developer%20Community/PDF/Learn%20the%20Architecture/Armv8-A%20Instruction%20Set%20Architecture.pdf#page=27)

Darwin 的 `opt.move.wide` 在 `-O1` 下补充宽立即数规则。已有的单指令常量规则优先。对其余 64 位位型，发射器统计全零和全一的 16 位半字，选择 `MOVZ` 或 `MOVN` 初始化整个 X 寄存器，再用 `MOVK` 替换其余与填充值不同的半字。三条规则均保留 NZCV。加载目标包时检查每条规则是四字节指令，接受完整的寄存器编号、16 位立即数和半字位置。优化区块进入 `-O1` 缓存键，生成的 Mach-O 对象可与缺少该区块的目标包互链。`-O0` 和缺少该区块的目标包使用逐字节规则。[宽立即数回归](tests/wide_immediates.sh)

Darwin 的 `opt.multiply.add` 在启用寄存器分配的 `-O1` 中合并同一基本块内相邻的同宽环绕乘法和加法。乘积仅供该加法使用时，分配器将两个乘数延长到加法取值点，发射时让 `MADD` 读两个乘数与另一个加数，并将结果写至加法的分配位置。溢出值按需装入临时寄存器。32 位合并要求目标声明统一的 i32 规范化，合并后沿用该规范化。目标规则提供单条四字节指令并接受四个完整寄存器编号，按对应位宽读取三个源寄存器，只写结果并保留 NZCV。`-O1` 缓存区分该区块，Mach-O 对象可与原目标包互链。[整数乘加回归](tests/multiply_add.sh)

Darwin 的 `opt.loop.constants` 与 `opt.move.wide` 一起用于 `-O1` 叶函数。发射器从已分配的位置中找出空闲的调用者保存寄存器，再沿控制流确认用到宽常量的块可以回到自身。合并后的整数乘加和可以直接读取寄存器的普通算术可以复用常量，优先保留需要最多指令构造的不同位型。参数搬运完成后初始化这些寄存器，入口块的跳转地址位于初始化之后。立即数指令仍直接编码常量，受限指令按需在原临时寄存器内构造常量。该开关参与 `-O1` 对象缓存键，沿用既有 Mach-O 对象 ABI。[循环常量回归](tests/loop_constants.sh)

Darwin 的 `opt.logical.shift` 在 `-O1` 寄存器分配路径上合并同一块内相邻的移位与同宽 `AND`、`ORR` 或 `EOR`。移位结果只供该逻辑运算使用，且位移量是 0 至位宽减一的常量。分配器沿用乘加的用途计数和活跃区间规则，省去移位结果的位置。合并后可直接读取已分配的源寄存器和循环常量，溢出源用临时寄存器装载。四操作数规则按结果、普通源、移位源、移位编码的顺序绑定，最后一项为种类乘位宽加位移量，`LSL`、`LSR` 和 `ASR` 的种类依次为 0、1、2。规则只写结果且保留 NZCV，i32 形式要求目标统一规范化 i32 值。该区块参与 `-O1` 缓存键，沿用既有 Mach-O 对象 ABI。[逻辑移位回归](tests/shifted_logical.sh)

块边复制依赖源和目标的实际位置，回跳入口块时函数参数仍沿用序言写入的值。清单构建将优化档、两个寄存器集合和直接指令集合纳入对象缓存键，分配选项沿用同一个 Mach-O 对象 ABI。[叶函数回归](tests/leaf_registers.sh) · [调用回归](tests/call_registers.sh)

原生 `-O1` 为指向物理下一块的直接跳转发射完整的边参数复制，然后顺序执行后继块。条件跳转可以直接编码到无实参的另一后继，顺序路径执行相邻边的复制。直接跳转要求目标提供所需极性，发射器在计算好块地址后检查目标位移能否编码。若任何直接条件跳转超出范围，丢弃本函数的字节和重定位，重新发射本函数。

局部条件分支跳过第一条边的复制和普通跳转，再执行第二条边的复制。假边相邻时可顺序进入后继块。若真边相邻且融合比较提供互补条件码，则交换两条边的发射顺序，使真边落入后继块。两条边即使指向同一目标，也分别传递各自的实参。回归包含并行复制和栈槽复制、非相邻跳转、多个零字节入口块共用机器码地址时的回边，以及范围不足时重新发射的调用重定位。[块间顺序执行回归](tests/fallthrough.sh)

从旧种子迁移时，可用其原版本的 macOS ARM64 目标描述和同目录的规则、导入清单构建过渡编译器，再用过渡编译器和当前目标包自举。[macOS 自举](#macos-自举)

### 原生整数归约向量化

Darwin ARM64 的 `-O1` 从已验证的标量 IR 识别返回环绕和的连续 i64 叶函数。入口给出地址、初值和零下标。循环头对无符号下标检查上界，循环体只读取当前元素、累加、递增下标并将地址前移八字节。退出块返回累加值。识别要求调用参数提供基址及上界，初值可为常量或参数。额外访存、易失读取、非连续地址更新、可绕过的路径和其他副作用沿原有标量路径执行。

向量入口在改写调用实参前检查至少有四个元素、字节跨度可表示且尾地址无环绕。四元素路径使用两个 128 位累加器，每次加法保留 i64 环绕语义。启用 `interleave` 时，长循环每轮读取两个四元素块，用四个累加器独立求和。循环后先将四个累加器合为两个，若原计数的 bit 2 为一，再读一个四元素块。4 至 7 个元素直接进入四元素块。最后合并通道、加上初值，并逐个读取剩余零到三个元素。标量入口使用原 IR 发射的循环。向量入口只使用调用者保存寄存器。Darwin 目标把前缀长度补齐到 32 字节的倍数，保持后备循环和后续函数的地址低五位。守卫跳过填充。

目标的 `opt.sum.i64 align 32` 区块在寄存器分配配置之后声明快路径使用的专用指令与规则，包含计数、进位分支、四元素加载与归约、尾部和返回。`align` 之后的可选 `interleave` 额外要求成对处理、合并累加器和选择最后一块的规则。该区块只接收专用规则。区块摘要进入优化缓存键，Mach-O 对象指纹沿用同一 ABI。省略区块时发射标量代码。[原生向量归约回归](tests/vector_sum_i64.sh)

### 自举性能基准

`tools/benchmark_bootstrap.py` 使用同一个编译器和固定源码对比 `-O0` 与 `-O1`。每档预热一次，随后交替构建，关闭模块缓存并校验同档产物的 SHA-256 一致。报告包含墙钟时间、构建分阶段耗时、机器码节大小和产物摘要。记录性能趋势时使用相同目标、运行环境和源码快照。

```sh
python3 tools/benchmark_bootstrap.py ./ccx build/benchmark --target aarch64-macos-lp64
```

RV64 等跨架构验证环境可用 `--runner=qemu-riscv64` 启动对应的静态编译器。比较不同编译器时，可针对同一个 `--source-root` 分别运行基准。[基准脚本](tools/benchmark_bootstrap.py)

## 目标描述文件

目标包使用项目定义的版本化文本 DSL，由内置解析器读取。包的主体是 `.target` 文件，Linux 的外部 ELF 互操作规则还可放在同名 `.target.reloc` 文件。

| 描述 | 内容 |
| --- | --- |
| 目标与平台 | `target` 声明目标 ID 和描述版本。`platform` 声明操作系统、架构及 ABI，供模块目标配置使用。 |
| 类型布局与 ABI | `layout`、`layout.long`、`char`、`stack`、`args` 和 `result` 等声明类型大小和对齐、普通字符符号性、参数和返回位置。 |
| ISA 与选指 | `insn` 描述操作数约束、位字段与编码。`rule` 将发射器请求的操作名映射为指令或有界指令序列。 |
| 对象与重定位 | `elf`、`macho` 或 `coff` 选择对象格式。`reloc.*` 描述自产对象使用的重定位类型，Linux 外部对象的写回规则由 `.target.reloc` 提供。 |
| 平台接口 | `syscall` 提供 Linux 系统调用编号。`imports.from` 选择默认的动态库导入清单。 |

`layout INT_ALIGN LONG_ALIGN PTR_ALIGN;` 声明三个对齐值，单位为字节。紧接其后的可选 `layout.long 4;` 将 `long` 和 `unsigned long` 设为 32 位，`long long` 仍为 64 位并按 8 字节对齐。省略该行时沿用 LP64 的 64 位 `long`。IR 和带 CCX 布局标识的对象包含这一位宽，已有 LP64 标识保持兼容。门禁用 x86-64 ELF 测试目标执行 LLP64 前端用例，并把 CCX 和 Clang 的 Windows x64 COFF 对象对拍类型大小、对齐和字段偏移。

以下是 RV64 目标包的实际语法。`insn addiw` 定义基底编码 `0x1b`、两个 5 位无符号寄存器字段和一个 12 位有符号立即数。编码字段的四个数依次为目标起始位、宽度、操作数序号及源起始位。`rule` 把 i32 环绕加法的立即数形式映射到 `addiw`，以 `$0`、`$1` 和 `$2` 传入发射器提供的操作数。寄存器形式使用 `addw`。[RV64 目标描述](targets/riscv64-linux-lp64.target)

```text
insn addiw 0x1b (u 5 0, u 5 0, s 12 0) { 7 5 0 0; 15 5 1 0; 20 12 2 0; }
rule add.wrap.i32.imm addiw ($0, $1, $2);
rule add.wrap.i32.reg addw ($0, $1, $2);
```

例如，`addiw a0, a0, 1` 的编码字是 `0x0015051b`，输出的小端字节为 `1b 05 15 00`。目标规则也可用花括号声明指令序列。x86-64 目标包通过显式指令长度和位字段表达 REX、ModR/M、SIB 和位移。以寄存器为基址的内存访问都带 SIB 字节并使用非零 mod，基址可以是任一通用寄存器，`rbp` 和 `r13` 不会落入无基址的 disp32 形式。指令编码最长 8 字节，带 `0x66` 前缀的半字访问因此使用 8 位位移，其余访问使用 32 位位移。发射器检查操作数是否满足编码约束，并按实际指令长度计算修补位置。目标缺少所需规则时，诊断给出完整规则名和目标 ID，规则名为 IR 操作名加 `.imm` 或 `.reg` 后缀。[x86-64 目标描述](targets/x86-64-linux-lp64.target)

前端、后端和链接器共用通过校验的 `Target`。现有原语能表达的新编码可通过目标包接入。新增调用或重定位机制时，将机制扩展为通用原语，再由描述选择。回归用 [test-isa.target](tests/targets/test-isa.target) 验证更换寄存器编号和变长编码后，模块与文本 IR 都能生成预期字节。

目标描述最多可声明 80 条机器指令，包含继承的指令和优化区块的指令。直接选指按指令索引记录启用状态。宽立即数回归覆盖索引 64 的直接选指、80 条指令可用及第 81 条拒绝。[目标容量回归](tests/wide_immediates.sh)

## 从机器码到可执行文件

已知的指令操作数由编码器直接写入字节。本地分支在布局后修补。尚未绑定的对象符号由 ELF 或 Mach-O 重定位表达，链接时校验位置、范围和对齐。内置链接器处理全局和局部符号、未定义与重复定义、代码、只读数据、可写数据及 BSS。Linux 的 `_start` 由内置链接器生成，从初始栈读取入口参数，调用 `main` 并退出。

### 裸机 ELF

`riscv64-none-lp64` 使用 RV64IM 和 LP64，支持将 CCX 模块、文本 IR 及兼容的外部 ELF 对象链接为固定地址镜像。裸机构建选择 `runtime none`，并通过 `entry-symbol` 指定一个全局文本函数。链接器用该符号的地址填写 `e_entry`。选择 `startup none` 时，调用者提供入口代码并负责建立栈。编译可重定位对象时只需目标描述。[用法](LANGUAGE.md#裸机构建)

布局文件的版本为 `memory 1;`，随后依次声明 `ram BASE SIZE;`、`text ADDR;`、`rodata ADDR;`、`data ADDR;`、`bss ADDR;` 和 `stack BASE SIZE;`。地址和大小支持十进制和十六进制。RAM 的结束地址最大为 `0xffffffff`。区域按声明顺序放置。各段首地址按 4 KiB 对齐并满足输入节对齐要求，栈上下界按目标 ABI 对齐。链接器校验实际大小、范围、顺序及重叠。

非空段分别生成 RX、R、RW、RW 的 `PT_LOAD`。每段的物理地址与虚拟地址相同，文件偏移和段地址满足模对齐。BSS 的文件大小为零，栈在布局中预留。链接器生成绝对地址符号 `__bss_start`、`__bss_end` 和 `__stack_top`，可用于代码和静态指针重定位。布局只参与链接，改变布局时可重用缓存中的模块对象。裸机链接支持同目标下已有的 ELF 重定位范围。[测试布局](tests/targets/bare_elf.layout) · [ELF 程序头规范](https://gabi.xinuos.com/elf/07-pheader.html)

`startup rv64.virt` 用现有编码器在文本段生成启动桩，并将 `entry-symbol` 绑定到启动桩。启动桩设置 `sp`，按字节清零 `[__bss_start, __bss_end)`，再按 LP64 调用约定调用全局 `void ccx_boot(void)`。它用同一套代码重定位解析栈、BSS 和调用目标。应用负责结束运行，`ccx_boot` 返回时启动桩原地停驻。布局选用 `virt` RAM 的前 1 MiB，测试运行时使用板级模块给出的串口和 SiFive Test 设备地址。[RV64 virt 布局](boards/riscv64-virt.layout) · [RV64 virt 设备](boards/riscv64-virt.ccx) · [QEMU virt 文档](https://www.qemu.org/docs/master/system/riscv/virt.html)

### WebAssembly

`wasm32-none` 目标包使用 `wasm;` 选择栈式后端。目标布局标识的第 26 位表示 32 位指针，并参与 IR 验证、C ABI 摘要和接口缓存键。LP64 和 LLP64 的布局标识沿用既有值。文本 IR 中的 `ptr` 在本目标映射为 Wasm `i32`，静态指针重定位的写入宽度按布局标识判定。

没有跳转的单块函数直接发射。其余函数在结构化 `loop` 中用 `br_table` 按局部变量中的块号跳出对应的嵌套块，再执行该 IR 块。默认目标退出调度结构并触发 trap。控制流边先保存全部实参，再按逆序写入目标局部变量，最后写入块号并回到循环。前端生成的可提升栈槽在 `-O0` 下也会转为 SSA 值，`-O1` 另外执行常规 IR 优化。需要地址的栈槽由函数序言在线性内存栈帧内分配，每个函数在正常返回时恢复私有栈指针。栈空间用尽会触发 trap，使用栈帧时若发生 trap，应重新实例化模块再调用。[Wasm 后端](src/wasm.ccx) · [WebAssembly 核心规范](https://webassembly.github.io/spec/core/bikeshed/)

两档优化均在发射时分析 Wasm 局部变量。SSA 指令的结果若只有一次使用，且该次使用是同一块内下一条指令最先取用的操作数，可以留在 Wasm 操作数栈上。指令按 IR 顺序执行。条件分支可以直接取用紧邻的条件值，所选路径的块实参仍在对应的 `if` 分支内入栈。函数实参沿用 ABI 编号，其余局部按 i32 和 i64 编组。序言生成的栈槽地址、帧地址和分派块号都占用 i32 局部。块参数的赋值按目标参数映射到实际局部变量编号。[局部变量编码](https://www.w3.org/TR/wasm-core-1/#code-section) · [发射回归](tests/wasm/stack_operands.ir)

可执行模块按需生成固定页数的线性内存。静态区从地址 16 开始，按全局对象对齐分配，最多使用前 32 MiB。二进制模块本身受 `MAX_CODE` 的 4 MiB 上限约束，其中包含代码、初始化数据及各节的开销。活跃数据段包含初值和重定位后的 32 位指针，可省略不涉及重定位的尾部零字节。BSS 由实例化的零初始内存提供。需要栈帧时，在静态区上方保留 1 MiB 栈。整数和指针的 load/store 使用 Wasm 内存指令，访问超出线性内存边界时由引擎触发 trap。宿主可用显式 `@memory` 导出访问线性内存。[W3C WebAssembly Core 1.0](https://www.w3.org/TR/wasm-core-1/)

Wasm 对象以带目标和布局标识的文本 IR 1 保存。构建驱动按模块缓存对象和接口。对象文件和 Wasm 缓存条目的上限都是 64 MiB，缓存条目大小包含接口和校验数据。链接器验证每个对象，按输入顺序合并符号，区分不同对象的私有符号，再为定义分配函数索引和数据地址。链接器只为显式宿主导出保留私有函数改名映射，导出列表变化时可复用原对象。函数签名核对返回类型、参数和可用的 ABI 摘要，全局声明核对大小、对齐和只读属性。链接时检查重复定义、使用处的缺失符号和重定位范围。对象使用 CCX IR 格式，最终输出是标准 Core 1.0 模块。[Wasm 链接器](src/wasm.ccx) · [语言使用说明](LANGUAGE.md#webassembly)

Linux 静态可执行文件从 `0x10000` 装载。代码和只读数据组成文件偏移为 0 的只读段。可写段的文件偏移按 4 KiB 对齐，只含 BSS 时也从页边界开始。可写段的地址移到只读段之后的下一个 64 KiB 页，并与文件偏移保持 64 KiB 同余。两个 `PT_LOAD` 的 `p_align` 均为 `0x10000`，因此同一产物可在 4 KiB、16 KiB 和 64 KiB 页的内核上映射，代码页与可写页互不重叠，文件偏移和大小不随之增加。符号值、节地址、CCX 与外部对象的重定位均使用移位后的地址。该布局适用于三个 Linux 目标，不需要目标包参数。[程序头检查](tests/check.sh)

RV64 目标包用 `auipc` 和 `jalr` 编码直接调用，链接器按规则拆分 PC 相对偏移。旧对象的 `R_RISCV_JAL` 调用仍按原范围链接。全局地址使用 `R_RISCV_PCREL_HI20` 和 `R_RISCV_PCREL_LO12_I`，链接器校验配对锚点。AArch64 目标使用页地址与页内偏移，x86-64 目标使用 PC 相对位移及其加数。[RISC-V psABI](https://riscv-non-isa.github.io/riscv-elf-psabi-doc/) · [AArch64 ABI 与 ELF](https://github.com/ARM-software/abi-aa) · [x86-64 psABI](https://gitlab.com/x86-psABIs/x86-64-ABI)

Darwin ARM64 ABI、Mach-O 输出、运行时与自举的第一阶段实施顺序见 [macOS 原生输出与自举计划](MACOS_PLAN.md)。

`macho` 记录 CPU 类型、子类型和部署版本。`coff` 记录 COFF 机器类型。`rules.from 目标ID;` 从目标描述所在目录读取同架构目标的指令与选指规则，当前描述继续提供自己的 ABI、平台和重定位。构建缓存纳入被引用描述的摘要。寄存器分配和直接选指配置进入优化对象缓存键，Mach-O 对象保持原有目标指纹。需要过渡时，用旧种子和此前的 `--target-file` 描述构建过渡编译器，再用过渡编译器读取更新后的目标包。[macOS 目标包](targets/aarch64-macos-lp64.target)

### 平台库导入清单

Mach-O 和 COFF 目标用 `imports.from 文件名;` 引用同目录的默认导入清单。两个 macOS 目标共享 libSystem 清单。Windows 的默认 KERNEL32 清单包含启动代码需要的 `ExitProcess` 及现有运行时 API，用到 `IsWindow` 的用例另外选择 USER32 清单。[libSystem](targets/libsystem.imports) · [KERNEL32](targets/kernel32.imports) · [USER32 测试清单](tests/targets/user32.imports)

```text
imports 1;
dll "USER32.dll";
symbol IsWindow;
```

每份清单声明一个库及至少一个符号。Mach-O 使用 `macho "/usr/lib/libSystem.B.dylib";` 指定装载名，当前单个可执行文件支持一个 Mach-O 动态库。PE 可链接多个 DLL。目标默认库先读取，随后按命令行或构建清单的登记顺序读取附加库。发现重复符号时报出声明位置和符号。Mach-O 覆盖率保留对 libSystem 的直接绑定。旧目标可继续使用内联 `libsystem 符号;` 或 `dll DLL名 符号;`。

Mach-O 的对象兼容摘要和 Mach-O、COFF 的对象缓存键排除导入声明。只修改库清单可用缓存对象重新链接。旧 CCX 生成的 Mach-O 对象仍可用与其摘要一致的旧目标描述链接，两代对象的目标和 ABI 校验均生效。迁移到新配置时可用旧描述建过渡种子，再用其读取新配置重建。

`--target=aarch64-macos-lp64 --emit=obj` 从单文件模块或文本 IR 写出 ARM64 Mach-O 对象。模块清单通过 `--target-file=targets/aarch64-macos-lp64.target --emit=obj` 走同一输出路径。Darwin 的紧凑栈参数中，标量使用自然宽度和对齐。不超过 16 字节的聚合在栈上占用完整的 8 字节字，起点按 8 字节和自身对齐中的较大者对齐，大小向上取整到 8 的倍数。更大的聚合改传调用方副本的地址，该地址按 8 字节标量落栈。前端在 IR 参数位置保留 `i8s`、`i8u`、`i16s`、`i16u` 的传参宽度，函数体仍用 `i32` 进行整数运算。Mach-O 对象阶段使用 Apple `ld` 验证实际链接，覆盖跨对象调用和全局地址、标量与小聚合混排的紧凑栈参数、寄存器不足时整体落栈的聚合、间接调用及聚合返回。CCX 与 Clang 对象互为调用方和被调用方。[对象与 ABI 回归](tests/macho.sh)

macOS 目标的 `--emit=exe` 及模块构建通过内置链接器生成签名的 Mach-O。对象记录编译配置及共享规则的摘要，链接时校验兼容性。跨对象函数、全局数据、BSS 和带加数的指针重定位由内置链接器解析。链接器从库清单解析动态导入，生成调用桩、装载时绑定与重定位、确定性 UUID 和 SHA-256 ad hoc 签名。[Mach-O 后端](src/macho.ccx) · [对象与运行回归](tests/macho.sh)

ARM64 Mach-O 链接入口接受适用的外部 `MH_OBJECT`。可混合 Clang 与 CCX 对象，例如用 `clang -target arm64-apple-macos11.0 -c` 构建外部 C ABI 实现，再用 `ccx --target=aarch64-macos-lp64 --emit=exe` 链接。支持同目标版本下的整数、指针与聚合调用、普通代码和数据节、公共符号，以及分支、页地址、GOT 和指针重定位。基础链接路径忽略调试与展开元数据，并诊断超出支持范围的链接特性。[外部对象回归](tests/macho.sh)

macOS x86-64 由 `--target=x86-64-macos-lp64` 启用。目标包复用 Linux x86-64 的指令与 System V 整数调用规则，声明 Darwin 对象格式、RIP 相对重定位和 libSystem 导入。内部链接支持 x86-64 Clang 对象的常见分支、RIP 相对地址、GOT 和 64 位指针重定位。x86-64 Clang 用节相对重定位（`r_extern=0`）引用 `__cstring` 等节内的局部标签。两种架构的节相对重定位共用每个输出节的一个锚点，加数记录目标在合并后输出节中的偏移，因此不占用链接符号表。GOT 重定位必须引用符号。测试对拍 Apple `ld`、Clang `-O0` 与 `-O2`，在可用的 macOS 上执行生成的程序。[x86-64 目标包](targets/x86-64-macos-lp64.target) · [Mach-O 回归](tests/macho.sh)

三个静态 Linux 目标可链接 Clang 生成的小端 ELF64 `ET_REL` 对象。链接支持强符号、代码和普通数据节、BSS、函数指针与节内地址。每个目标包的 `.target.reloc` 文件声明外部重定位号及写回操作，原有 CCX 对象仍保留目标和 C ABI 签名检查。ELF 外部对象按符号名与约定匹配，普通 ELF 符号表没有函数签名。可用 `clang --target=目标 -fno-pic -fno-pie -c 源码` 生成对象，RV64 使用 `-march=rv64im -mabi=lp64 -mno-relax -mcmodel=medany`。支持范围为无 PIC、TLS、弱符号、公共符号或 COMDAT 的静态对象。调试与常规展开元数据不参与静态链接。归档 `.a` 按后续具体用例安排。[外部 ELF 回归](tests/elf_interop.sh)

### Windows x64 COFF

`--target=x86-64-windows-llp64 --emit=obj` 从单文件模块或文本 IR 生成 COFF 对象。模块清单可用 `ccx build MANIFEST --target-file=targets/x86-64-windows-llp64.target --emit=obj`。目标包复用 x86-64 指令和选指规则，以 `abi.win64;` 选择整数、指针和聚合调用规则。前四个参数位置使用 `RCX`、`RDX`、`R8`、`R9`，调用者为它们预留 32 字节栈空间。1、2、4、8 字节聚合按标量传递，其余聚合通过 16 字节对齐的调用者副本传址。间接返回占用第一个参数位置。大栈帧逐页探测。对象包含供 Windows 展开栈使用的 `.pdata` 和 `.xdata`。[Win64 目标包](targets/x86-64-windows-llp64.target) · [微软 x64 调用约定](https://learn.microsoft.com/en-us/cpp/build/x64-calling-convention)

COFF 输出包含 `REL32` 调用和地址引用、带加数的 `ADDR64` 数据引用、链接器用于栈展开表的 `ADDR32NB`，以及标准 COFF 符号和字符串表。`LLD_LINK=lld-link sh tests/coff.sh ./ccx` 用独立链接器对拍 CCX 与 Clang 的 COFF 对象。回归另外用 Clang `ms_abi` 在 Linux x86-64 执行双方的调用路径，检查栈参数、大小聚合、间接调用、栈探测和数据重定位。[回归脚本](tests/coff.sh) · [PE/COFF 格式](https://learn.microsoft.com/en-us/windows/win32/debug/pe-format)

Windows 的 `--emit=exe` 支持单文件模块、文本 IR、COFF 对象和模块清单。控制台入口为 `int main(void)`。入口桩调用 `main`，并将返回值交给 KERNEL32 的 `ExitProcess`。链接器通过目标默认及显式选择的库导入清单按名称解析 Windows 函数。指向导入函数的普通引用走间接跳转桩，Clang `__imp_` 引用直接绑定到 IAT。输出按 DLL 分组写入导入表，为 `ADDR64` 写入 `DIR64` 基址重定位，并按函数起始 RVA 排序 `.pdata`，使 Windows 能找到对应的 `.xdata`。[PE 链接器](src/pe.ccx) · [Win64 目标包](targets/x86-64-windows-llp64.target)

内置链接器接收包含普通代码、数据、BSS 和展开记录的 AMD64 COFF 对象，支持强符号及 `REL32`、`REL32_1` 至 `REL32_5`、`ADDR64` 和 `ADDR32NB` 重定位。同一输出节内按带 `$` 的输入节名排序，同名按输入顺序合并。链接时丢弃 CodeView 和 DWARF 调试节。当前对 COMDAT 节报出独立诊断，COMDAT 选择、TLS、弱符号和归档留待后续扩展。`tests/pe.sh` 检查 PE 结构、跨对象链接和失败诊断。GitHub Actions 在 Linux 上构建四个回归程序，再由 Windows x64 runner 检查退出码。[PE/COFF 格式](https://learn.microsoft.com/en-us/windows/win32/debug/pe-format#grouped-sections-object-only) · [PE 回归脚本](tests/pe.sh) · [CI 工作流](.github/workflows/ci.yml)

Windows 原生套件核对导入描述符、ILT、IAT、入口和跳转桩字节、PE32+ 可选头及分组和页面边界。COFF 和 PE 全套变异门禁当前要求至少 81% 检出率，所有变异体都必须到达。PE 映像布局和写出函数另设 95% 门槛。八个已核实的等价存活项包括以下三种情况。

- 启动桩栈分配的展开码始终由 `40 / 8` 得出。将被除数改为 41，或将除数改为 7，整数商仍为 5。
- 节对齐值为 2 的幂，执行这一比较时 RVA 已按 4096 对齐。将阈值 4096 改成 4097、4095 或 0，对有效对齐值计算出的 RVA 相同。
- RVA 按 4096 对齐，映像上限加 1 字节的变异仍在同一页判定失败。文件偏移起点落后 RVA 3072 字节，之后每个文件偏移的增量都不超过 RVA 增量，所以文件偏移条件的正负 1 字节变化由 RVA 条件覆盖。

布局等价项在门禁中逐条匹配。其余稳定的存活项按源位置和算子登记，作为待分类基线。分配长度、清零范围或节索引被破坏时，部分变异取决于分配是否成功、填充和初始内存。门禁单独匹配实际观察到这类差异的变异，报告保留实际判定。清单有变化时，需核对对应变异的实际行为。[Windows 原生用例](tests/native/windows.ccx) · [门禁](tests/native_mutation.sh) · [待分类存活项](tests/native/windows.mutation-baseline) · [分配器相关变异](tests/native/windows.allocator-mutants)

## 零依赖与自举

接入 PE 链接器的提交 `876ac3e` 超出了旧编译器的 128 个记录类型上限。过渡种子使用 `d1fad4a48f96e64561f1158b2ef309df79d7a08c` 源码，只将 `src/c.ccx` 中的 `C_RECORDS` 提高到 160。该补丁后的文件 SHA-256 为 `de0488c96c1ef893cd706bb3a9cf5c49933fd490af6099c4c01d9f3afb2a86be`。过渡种子沿用该提交的目标描述、ABI 和对象格式。

在旧源码目录运行第一条命令。在 `876ac3e` 源码目录用同一目标和清单执行后续三跳。各路径为绝对路径。Linux 使用 `bootstrap.ccx`，macOS 使用 `bootstrap-macos.ccx`。

```sh
env PATH= "$old_seed" build "$manifest" --target-file="targets/$target.target" -o "$transition"
env PATH= "$transition" build "$manifest" --target-file="targets/$target.target" -o "$out/ccx-stage1"
env PATH= "$out/ccx-stage1" build "$manifest" --target-file="targets/$target.target" -o "$out/ccx-stage2"
env PATH= "$out/ccx-stage2" build "$manifest" --target-file="targets/$target.target" -o "$out/ccx-stage3"
cmp "$out/ccx-stage2" "$out/ccx-stage3"
```

| 目标 | 旧种子 SHA-256 | 过渡种子 SHA-256 | Stage 1、2、3 的共同 SHA-256 |
| --- | --- | --- | --- |
| `riscv64-linux-lp64` | `4138a3894bc301a9222a9b8f67ed2d22cfbeb7afa6f6dc336ff6797264250d29` | `f226d9ebe608c559ea1c5a5dd0aa88b12ab7d6ba170c9c0d1c84dc176b74d203` | `0dd536d2daa518ae9e92a3ec37811553859f7c2ed13671d654e7aa06699259d2` |
| `aarch64-linux-lp64` | `9244e4a439d85f3f32df893b0e3f300e7f8e26d105ea164fdfcd3a4e86987a84` | `3b87260617da8278b460594057d7c1714203d0bbc8baadb6741ab735015dd367` | `a8d19c2beb6616fef0dd8327021086051d42be7b79e5569d0b66af0b5d0203c2` |
| `x86-64-linux-lp64` | `30bb2cc1378857fe3ebdde6508cd92e0a91403b5552044395d10848524f418af` | `a022d33dc2a27ddd9883a4e2af168c2229448abba2dfaebd2fe5975ac4883a06` | `a929c05cef8445984a636554ccc84123339c6d687c07f1219a900c1466afff8d` |
| `aarch64-macos-lp64` | `29b8dbedd3226d9b2043e4e4e7f2e89cf7ea7167e1fa5265972d11bb06e30fde` | `abfbcb10167f00616433620c4c4a19808373e2887427fb37fa4d669b9000f118` | `0589d4a8c9ff22ca076bc0a06fe8150292331a5fe9214448d6bfeeb16bf8a4f8` |
| `x86-64-macos-lp64` | `76eb638b7df2b229dc6c9e2690e39e647ac12256d1c4402722f9dac005ba438c` | `9aa94a29d301621fd01a954f421958d7f4c3a7da7ec64f6d4d2470812806c45e` | `00c0493b6b853bf69be23d483a68effa3ecc6f01c433f0f508b4cdb3b8f19e71` |

命令行解析拆分后，编译器自举所用 C 类型数超过 1024。用只修改 `C_TYPES` 为 1536 的 `9c9abd0bc3194d33acf01dd33118baaa255c41f3` 源码按上面的第一条命令生成过渡种子，再用迁移后的源码执行其余命令。过渡源码 `src/c.ccx` 的 SHA-256 为 `729b59092d7ac646ba588927fda9d8a897d9af38c2dc1a829959cec2ef2fccdc`。

| 目标 | 旧种子 SHA-256 | 过渡种子 SHA-256 | Stage 1、2、3 的共同 SHA-256 |
| --- | --- | --- | --- |
| `aarch64-macos-lp64` | `caa1a6a21d4d09d86786c9e4c6fc3deddc966d59f1e159ba9a5ab542a5f3ee67` | `49746d241c9b0016bf442d104e3ab0093129695d778d59a6a644712e9872b509` | `09e57faa6a743bc6308339677c1e5a353f4f0ddc5c4dd93c3fe8a854a95e0663` |

为容纳聚合栈槽标量替换使用的分析类型，`C_RECORDS` 已从 160 提高到 192，记录和枚举表沿用同一容量。过渡种子以 `5ecc10b` 为基准，将 `src/c.ccx` 的 `C_RECORDS` 改为 192 后使用原清单和目标包构建。随后用过渡种子构建含新增分析类型的编译器。

优化审核发现 `8af3202` 的冷构建恰好使用 192 个记录类型。记录表和枚举表各提高到 256，缓存接口读写和摘要使用同一上限。`8af3202` 的 macOS ARM64 原生 Stage 3 可以直接编译仅扩容后的源码。[容量回归](tests/frontend_capacity.sh)

静态 Linux 自举的依赖边界设在 Linux 进程接口。编译器、描述解析器、机器码编码器、静态链接器和最小运行时都在仓库内。构建驱动由编译器自身读取项目清单并编译、链接各模块。自举和日常构建所需输入只有种子可执行文件、源码、目标描述和清单。运行时静态编入产物，提供文件操作、内存分配、字节操作和需要的软件算术辅助。各目标的启动和系统调用入口由同一编码器读取目标描述中的指令序列生成。

| 阶段 | 操作 |
| --- | --- |
| Seed | 首次用已有 C 工具链构建宿主版，以宿主平台能运行的编译器生成第一份静态 Linux 种子。随项目发布的是该静态种子，附源码版本、构建参数和摘要。发布用户可从种子直接启动，无需安装外部编译器。 |
| Stage 1 | 在目标 Linux 上运行种子，编译并链接仓库源码及运行时。 |
| Stage 2 | 运行 Stage 1，使用相同源码、描述和参数再构建一遍。 |
| Stage 3 | 运行 Stage 2 重建，比较 Stage 2 与 Stage 3 字节，并让两者跑同一语义及跨目标测试集。 |

首次建种可用 `make` 构建宿主版。宿主构建使用固定历史种子将当前源码投影为 C，再调用宿主 C 工具链。当前自举源码使用模块和 `impl`，静态种子调用项目自己的运行时。内置链接器使用稳定的符号与节排序。独立自举验收核对构建期间没有启动外部工具，产物没有动态解释器或共享库依赖。字节一致性用于检验自举固定点，语言语义另由回归用例验证。[宿主构建与开发门禁](#开发门禁)

编译器主体只调用项目定义的宿主接口，由宿主版或 Linux 自带运行时实现。Linux 版在链接器处理入口和运行时辅助符号时生成系统调用入口所需的对象。这样首次建种时，宿主版可以交叉生成 Linux 静态种子，静态种子也能用相同流程生成下一代。构建清单记录模块、入口、目标包和输出，各阶段只改变负责执行构建的编译器文件。

`ccx build MANIFEST [--target-file=FILE] [-o OUTPUT]` 读取构建清单，在进程内编译源码并链接内存中的对象。`target` 指定目标描述，`output` 指定默认输出。`-o` 和 `--target-file` 分别覆盖这两项。空行与以 `#` 开头的行被忽略，路径相对于运行目录。默认清单用 `module` 登记所有自举源码，用 `entry ccx.main` 指定编译器入口，并用 `link` 列出 C ABI 函数的实现模块。该清单默认构建 RV64 Linux，也可覆写为 AArch64 或 x86-64 Linux。macOS 使用单独的清单。[自举清单](bootstrap.ccx)

命令行与 `ccx build` 的每个输出先写入同一目录下的临时文件，设置最终权限后改名替换目标路径。可执行文件的权限为 0755，其他输出为 0666 去掉当前 umask，模块缓存记录为 0600。创建、写入、设权或改名失败时删除临时文件，原有输出保持不变。替换后的产物是新文件，macOS 按文件缓存代码签名，因此运行过的旧可执行文件不会让新产物在启动时被系统终止。目标路径是符号链接时替换链接本身，`/dev/` 下的设备路径（例如 `/dev/null`）直接写入。

`runtime.args` 根据应用提供的表逐个读取 `argv`，无需分配内存。常规模式接受 `-vq` 短开关组合、`-farchive`、`-f archive`、`--file=archive` 和 `--file archive`。`-` 是普通操作数，`--` 结束选项解析。结果包含原始参数、选项编号和值。应用可用同一个编号定义长短别名，并决定哪些选项可重复、如何处理未知选项和缺失值。CCX 由 `ccx.cli` 选择子命令、检查选项并生成驱动参数。它使用字面匹配模式保留 `--target=ID`、`-O1` 和 `-o OUTPUT` 的现有形式。[通用接口](runtime/args_api.ccx) · [CCX 参数规则](src/cli.ccx)

其他应用可在自己的构建清单中登记下面的模块，然后用 `import runtime.args as args;` 配置选项表。归档工具的原生用例提供了短选项组、长短别名及 `--` 的用法。每个解析器实例单独保存读取位置，可在同一进程中解析多组参数。[完整用例](tests/native/support/args.ccx)

```text
module runtime.args runtime/args_api.ccx
module runtime.args_impl runtime/args.ccx
link runtime.args_impl
```

写入任何输出之前，驱动比较各输出路径与输入及其他输出。单文件命令的输入包括源文件、对象文件、目标描述和库导入清单，构建命令还检查构建清单及其登记的全部模块。`--emit=host-c` 生成的 `.deps.h` 也计为输出。比较使用词法规范化后的路径，忽略 `.` 段和重复的 `/`，并按字面折叠 `名称/..`。运行时不读取设备号和 inode，经符号链接、硬链接、绝对与相对写法或大小写不敏感文件系统指向同一文件的路径不会被识别。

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

三个 Linux 目标均已通过 Stage 2 与 Stage 3 字节比较、语义回归和静态产物检查。为种子和各阶段加上 `--target-file=targets/aarch64-linux-lp64.target` 或 `--target-file=targets/x86-64-linux-lp64.target` 可使用同一份清单自举另外两个目标。

自举验证工具在对应 Linux 环境执行上述三代构建。每代以空 `PATH` 运行，`strace` 记录执行的程序，只允许出现该代编译器本身。Docker Desktop 的 Rosetta 在同一进程中重复执行 x86-64 映像，因此同一编译器可出现多次。随后检查各代 ELF 的机器类型和程序头，确认没有动态解释器和动态段，并比较 Stage 2 与 Stage 3。两代编译器分别构建并运行单文件模块、文本 IR 和模块清单示例，核对三类非法输入的诊断位置与原因，并比较两代生成的裸机 ELF 和 Wasm 模块。`--compare-with` 要求 Stage 2 与指定编译器字节一致，CI 用它比较宿主版交叉生成的种子。`bootstrap.log` 记录平台、种子与各输入文件的 SHA-256、所在提交、本地改动和各代摘要。[Linux 自举验证工具](tools/bootstrap_linux.py)

```sh
python3 tools/bootstrap_linux.py build/bootstrap/ccx-seed build/bootstrap/rv64

./ccx build bootstrap.ccx --target-file=targets/x86-64-linux-lp64.target -o build/bootstrap/ccx-x86-seed
python3 tools/bootstrap_linux.py build/bootstrap/ccx-x86-seed build/bootstrap/x86-64 \
  --target x86-64-linux-lp64 --compare-with build/bootstrap/ccx-x86-seed
```

### macOS 自举

由支持 Mach-O 链接的 CCX 生成种子。之后只使用种子及仓库输入执行三个构建阶段。进程运行依赖 macOS 自带的 `dyld` 和 `libSystem`。

```sh
./ccx build bootstrap-macos.ccx -o build/ccx-macos-seed
python3 tools/bootstrap_macos.py build/ccx-macos-seed build/bootstrap-macos

./ccx build bootstrap-macos.ccx --target-file=targets/x86-64-macos-lp64.target -o build/ccx-macos-x86-seed
python3 tools/bootstrap_macos.py build/ccx-macos-x86-seed build/bootstrap-macos-x86 \
  --target x86-64-macos-lp64
```

自举验证工具在执行每代编译器前注册 Darwin 进程事件，记录执行、创建进程和退出，并检查原始字节一致性。`bootstrap.log` 开头记录平台、种子与各输入文件的 SHA-256、目标、构建参数、所在提交及工作区的本地改动。两代分别检查签名和动态依赖，并与 Linux 工具一样运行单文件模块、文本 IR 和模块清单示例及错误输入的诊断。两代字节一致，因此完整回归只用 Stage 3 运行一次，包括编码、Mach-O、ELF 互操作、COFF、PE、优化回归及原生单元测试。原生单元测试的目标和范围取自 `CCX_NATIVE_TARGET` 与 `CCX_NATIVE_SCOPE`，CI 的设置见 [CI 测试矩阵](tests/CI.md)。每步命令和耗时输出到标准输出，详细记录写入 `bootstrap.log`。已在 Apple Silicon 上的 macOS 15.7.2 验证 ARM64 原生运行及 x86-64 Rosetta 转译，两个目标的最低部署版本均为 11.0。[macOS 自举清单](bootstrap-macos.ccx) · [自举验证工具](tools/bootstrap_macos.py)

## 编译与验收

以下命令用仓库示例验证从模块源码到文本 IR，再到对象与可执行文件的路径。在 RV64 Linux 上可直接执行最后生成的程序，也可使用 `qemu-riscv64 build/members`。示例返回 42。

```sh
make
mkdir -p build
./ccx --target=riscv64-linux-lp64 --emit=ir tests/language/members.ccx -o build/members.ir
./ccx --input=ir --emit=obj build/members.ir -o build/members.o
./ccx --target=riscv64-linux-lp64 --input=obj --emit=exe build/members.o -o build/members
```

每个选项至多给出一次，重复的 `-o`、`--emit` 或 `--target` 等选项会被拒绝。输出写入方式和路径冲突检查见 [零依赖与自举](#零依赖与自举)。

### IR 内存与调用示例

- 栈对象以 `%p = alloc 8, 4` 指定字节大小和对齐，用 `%q = ptradd %p, 4` 计算字段地址。用 `store i32 %q, 42, align 4` 和 `%v = load i32 %q, align 4` 访问内存。手写 IR 省略 `align` 时沿用访问宽度的对齐约定。RV64 将较低对齐的普通读写展开为字节操作，并拒绝无法保持访问宽度的低对齐 volatile 读写。
- 用 `global @count data 4, 4 = {42};` 声明全局对象，用 `%p = addr @count` 取地址。静态指针可用 `reloc @table, 0, @name;` 记录直接符号地址。文件作用域的 `static` 函数和对象使用带 `local` 的符号，保留对象内的链接范围。
- 用 `extern @name(%arg: i32) -> i32;` 声明跨对象函数。间接调用 `%r = icall i32 %callback(i32 41)` 显式记录参数类型。聚合用 `byval(大小, 对齐)` 记录跨调用布局。聚合返回通过 `call byval(大小, 对齐) %dest, @f(...)` 指定结果存储。
- RV64 小聚合使用寄存器、栈或两者，大聚合通过指向调用方副本的地址传递。AArch64 的大聚合返回地址使用 `x8`，放不进剩余参数寄存器的小聚合完整进入栈。x86-64 的大聚合参数按值落栈，返回使用隐藏指针。[RISC-V 整数调用约定](https://riscv-non-isa.github.io/riscv-elf-psabi-doc/#integer-calling-convention) · [AAPCS64](https://github.com/ARM-software/abi-aa/blob/main/aapcs64/aapcs64.rst) · [x86-64 psABI](https://gitlab.com/x86-psABIs/x86-64-ABI)

当前 IR 模块可容纳 1344 个函数和 4096 个全局对象。每个函数可容纳 4096 个 SSA 值、256 个基本块和 4096 条操作。自动对象上限为 64 KiB，机器码区上限为 4 MiB，重定位修补项表可容纳 524288 项。[容量定义](src/types.ccx)

`make check` 运行编译、编码、对象互操作和优化回归。原生单测默认只运行基线范围，变异得分由 `make quality` 运行，设置 `CCX_NATIVE_SCOPE=full` 时 `make check` 也运行完整范围。执行目标程序所需运行环境和提交门禁见 [开发门禁](#开发门禁)。五个目标的重建流程见 [零依赖与自举](#零依赖与自举)。

## 模块构建

`ccx build` 的清单可以用 `module 名称 源码路径` 登记模块，并用 `entry 模块名称` 选择提供 `main` 的模块。模块源码以 `module 名称;` 开始，用 `import 名称 as 别名;` 显式声明依赖。驱动读取可达模块的开头以建立依赖图，再按依赖顺序分析各模块。导入方通过别名访问已分析的导出声明。可执行构建为含定义的模块依次生成目标格式的对象，并由内置链接器完成链接。模块清单也可用 `ccx build MANIFEST --emit=obj` 将可达模块写成单个 ELF 或 Mach-O 对象。需要链接外部 C 对象时，将它们和 CCX 对象交给 `ccx --input=obj --emit=exe`。跨构建复用模块接口与对象的设计及验收见 [自身迭代计划](EVOLUTION.md#依赖分析与构建性能)。

可执行构建可用 `--cache-dir=DIR` 保存已解析的模块接口及其目标对象。缓存键包含格式版本、编译器可执行文件、编译所需的目标描述、优化策略、模块源码、入口选择与已启用的直接导入接口摘要。校验通过的记录恢复类型、声明和链接信息，命中时省去源码语义分析与对象生成。Mach-O 和 COFF 每次链接都读取当前的库导入清单。缺失、校验失败或共享 C 链接声明的上下文变化时重新分析。多个构建可向同一目录原子发布各自的记录。缓存目录及缺失的上级目录按需创建，无法创建或路径不是目录时构建在写出产物前失败。单条记录的发布失败不影响构建。用 `--stats=FILE` 记录分阶段纳秒耗时、实际扫描和分析的模块数，以及对象生成和复用情况。语义阶段耗时包括缓存校验和接口恢复。默认直接从源码构建。[Linux 通用系统调用](https://github.com/torvalds/linux/blob/v6.12/include/uapi/asm-generic/unistd.h) · [Linux x86-64 系统调用](https://github.com/torvalds/linux/blob/v6.12/arch/x86/entry/syscalls/syscall_64.tbl)

模块可用 `extern "C"` 声明或定义使用普通 C 链接名称的函数和对象。这个绑定在声明它的模块内可见，用于与 C 编译器生成的对象及目标包提供的系统调用入口共用符号。声明接口可用 `export extern "C"` 公开某个绑定，使导入者用模块别名引用同一个 C 链接符号。公开范围按声明模块检查。[混合链接示例](tests/modules/abi_build.ccx)

目标包可声明 `platform OS ARCH ABI;` 和 `syscall NAME NUMBER;`。模块导入前的 `#config[条件]` 可读取目标的 OS、架构和 ABI。构建从 `entry` 指定的模块和 `link` 指定的链接根发现启用的依赖。模块可通过 `target.linux` 导入 syscall 编号，通过 `target.layout` 导入 `CHAR_BIT`、`CHAR_MIN` 和 `CHAR_MAX`。对应的例子见 [平台模块](tests/modules/platform.ccx)。

缓存条目同时保存源码的定义及引用关系，和模块接口一起校验。构建驱动在重用对象前按当前入口与显式导出列表检查私有定义的可达性。引用关系不计入公开接口摘要，改动模块的私有调用关系可以复用其导入方。

普通 `-O1` 构建在模块接口之后保存可导入的内联快照。每个直接导入的快照摘要与接口摘要都进入调用方的缓存键。函数体修改或改变候选资格会重建直接导入者。私有改动仅在影响接口或快照时才使导入者的缓存失效。命中的模块只在主 IR 中恢复声明，其快照由待重建的直接导入者按需读取。

前端在一次构建中按类型类别、引用、数组长度和限定符驻留类型。类型编号按首次登记的顺序分配，缓存接口恢复经同一入口重建类型。哈希索引以 4096 个槽位查找最多 1536 个类型，碰撞时逐项核对完整类型键。索引槽位数保持为二次幂并大于类型上限，使探测总能找到空位。[类型驻留实现](src/c.ccx)

### 模块中的 `impl` 块

方法的源代码写法见 [语言参考的 impl 块](LANGUAGE.md#impl-块)。公开方法的签名进入所属模块的接口摘要。结构体布局公开时，前端递归公开按值包含的记录，并同时更新已登记方法的链接可见性，因此导出声明与 `impl` 块的先后顺序不影响结果。接口快照在模块分析结束后写出，缓存因此记录最终的布局和可见性。[布局公开回归](tests/modules/layout_lib.ccx) 只改动方法体时，导入方可复用接口缓存。改动公开签名会重新检查直接导入方。`--emit=host-c` 将 `impl` 降为普通 C 函数，投影时方法签名所引用的类型须在签名之外定义。[两模块回归](tests/modules/build.ccx)

## 受管堆运行时

[`runtime.managed_heap`](runtime/managed_heap.ccx) 保存拥有型引用和观察引用共用的对象身份。8 字节句柄由 32 位一基槽号和 32 位分配代次组成，零表示空句柄。槽号直接索引表项，代次区分先后占用同一槽的对象。分配优先复用槽号最小的空闲槽。表缓存当前最小空闲槽，其余空闲槽由每层按 32 项分组的位图索引，位图字存于槽表内。代次耗尽时永久停用该槽。

活动槽位都落在表的前四分之一时，可以把空闲表尾按半收缩，最小表容量为八个槽。缩容保存裁掉槽位的下一代次，重新扩容后沿用这些代次。收缩成功后裁去范围外的空闲位，并重建保留范围的位图摘要。析构回调返回后才尝试缩容，使尚在清理中的槽位可以按原槽号重新定位。

存活槽的强计数为零时表示分配时的唯一一份拥有型引用。首次复制或提升时将计数设为二。弱引用保存同一个句柄值，能提升任何代次匹配且仍存活的分配。最后一份拥有型引用释放时先使句柄失效，再清理元素和释放载荷，最后把槽标记为空闲。元素清理可以分配新对象或释放别的对象，析构完成后按槽号重新定位表项。

句柄表由同一线程访问，分配接口由调用方提供。引用提升区分对象不可用和计数耗尽，分配区分空结果、内存不足和尺寸溢出。编译器降级使用的地址解析在持有或借用拥有型引用期间进行。[原生运行时回归](tests/native/support/managed_heap.ccx)

[`runtime.heap_abi`](runtime/heap_abi.ccx) 提供编译器生成的调用入口，`__ccx_heap_` 前缀的 C ABI 符号保留给该模块。构建清单另外选择分配器模块，实现公开的 `extern "C" void *__ccx_heap_resize(void *memory, unsigned long long size);`。空地址和正大小分配新块，大小为零释放原块，扩容失败保留原块并返回空地址。正大小的结果满足目标支持的对象对齐。`runtime.heap_hosted` 在 macOS 上通过 `realloc` 和 `free` 实现这个接口。[macOS 清单](tests/language/managed_heap_macos.build)

编译器为堆元素生成私有的拥有型字段偏移表。运行时从末尾元素向前遍历，按字段声明逆序释放句柄。开始清理时即使该句柄失效。处理同一元素的字段时复用元素地址。子对象没有拥有型字段或底层清理回调时可直接归还载荷。需要进入子对象或执行回调时，先保存父槽号和当前遍历位置，使运行时能够恢复父对象的清理。遍历使用固定深度的调用栈和已有槽项。通过底层句柄表接口注册的清理回调仍同步执行，回调返回后按槽号重新定位。

无初值的分配通过清单中的 `runtime.heap_clear` 模块清零载荷。macOS 宿主清单使用 libSystem 的 `memset`，裸机或自定义分配器清单可以使用仓库提供的按字清零实现。带花括号初值的分配由编译器在分配成功后逐项写入，并初始化省略的元素与字段。这个路径在载荷写入完毕后才绑定所有者，使初始化表达式无法经由该声明访问尚未初始化的元素。

`foreach` 沿用 `span` 借用，在循环前取得地址和长度。循环头比较当前下标和长度，成功分支生成元素地址。元素绑定借用这个地址，匹配本轮下标和同一源局部变量的下标表达式复用该地址。编译器用受管初始化的作用域记录阻止控制流从外部跳过借用。退出本轮时清理循环体拥有的局部对象，元素本身仍由原所有者管理。

## CCX 原生覆盖率

`--coverage-map=FILE` 为 Linux ELF 和 macOS Mach-O 可执行文件启用插桩，适用于单文件模块和 `ccx build` 清单。前端在 CCX IR 中标记函数入口、可执行语句和自动对象的运行时初始化。后端将标记降低为计数器的内联递增，并在单文件和模块链接时引用同一个计数器数组。短路运算按实际求值的每个叶条件记录真假次数，条件表达式和条件跳转使用条件起点定位。直接使用带已知整数初值的非 volatile const 对象时，也折叠该叶条件。编译期已知的条件只计可达方向。门禁按源码位置和计数对拍指定的 LLVM 夹具。CCX 按实际求值记录短路操作数，部分写法的计数会与 LLVM 不同。LLVM 20.1.8 在 `a && 1`、`1 && 1`、`0 || 0` 和部分嵌套条件中会将折叠条件的可达边显示为零次，也会为 `case 1 && 1:` 添加未执行的常量区间。门禁逐项检查登记的差异。[差异夹具](tests/coverage/native_coverage_branch_deltas.ccx)每个 `switch` 标签的真假次数以执行整个选择语句的次数为分母，经过贯穿执行的后续标签不计作选中。隐式默认分支位于控制表达式，其真边表示匹配了某个 `case`，假边表示未匹配。聚合复制和清零等内部控制流以及 `sizeof` 的未求值操作数不参与分支统计。

通过环境变量 `CCX_PROFILE_FILE` 指定计数文件。程序启动时保存模板。默认在 `main` 返回时刷新，Linux 也在通过 CCX 系统调用入口执行 `SYS_EXIT` 或 `SYS_EXIT_GROUP` 前刷新，macOS 在调用 libSystem 的 `exit` 时通过 `atexit` 刷新。两者都覆盖 CCX 运行时由 `fail` 结束的诊断路径。刷新时将每个 `%p` 展开为写出计数的进程 PID，再独占创建文件。相对路径按写出时的工作目录解释。请先创建输出目录。模板和展开后的路径上限为 4095 字节，还须符合平台的路径和文件名限制。未设置变量、变量为空或文件无法创建时，本次运行不产生计数文件。运行时保留已有文件和程序的退出码。不同进程命名空间可能重复使用 PID，可以给每次调用分配独立目录。

设置 `CCX_PROFILE_MODE=mmap` 会在启动时展开路径、创建共享映射文件，并在执行过程中更新其中的计数。相对路径按启动时的工作目录解释，映射创建失败时按默认模式尝试刷新。进程因信号终止后可以读取已更新的计数。映射模式适用于单线程程序。`fork` 后父子进程共用启动时创建的文件映射，并发递增同一计数器可能少计。等使用该文件的进程结束后再读取。两种模式均使用普通文件，映射模式的持久化由操作系统管理。

Linux 目标描述可用 `SYS_EXIT_GROUP` 启用对应退出路径的刷新。默认和映射模式先写同目录临时文件，再通过 `SYS_RENAMEAT2` 独占发布完整文件。映射模式还使用目标包中的 `SYS_MMAP`、`SYS_MUNMAP` 和 `SYS_RT_SIGACTION`。缺少这些可选声明时，仍可从 `main` 返回或通过 `SYS_EXIT` 刷新计数。

macOS 覆盖率运行时直接绑定 libSystem。它在输出目录写出临时文件，完成写入后用 `link` 独占发布。输出目录所在的文件系统需要支持硬链接。对直接调用 `_exit` 或因信号终止的程序，可使用映射模式保留终止前的计数。

覆盖率文件包含对应映射的 SHA-256 和小端计数器，报告工具可合并多次运行，并拒绝来自其他映射的计数。行报告按文件与行号累加各插桩点，分支报告按源码位置给出真假计数。JSON 用 `null` 表示折叠掉的方向，并从分母中去除这一方向。普通分支存放求值次数和真边次数，报告用二者的差导出假边。`CCXMAP4` 记录函数链接名和源码半开区间的结束行列。JSON 版本 3 增加函数和区间覆盖。报告工具仍可读取 `CCXMAP1` 至 `CCXMAP3` 的映射和对应计数文件，并以 JSON 版本 2 输出这些文件。两项百分比都可以单独设定阈值。

```sh
cat > example.ccx <<'EOF'
module example.coverage;

static int step(int enabled)
{
    if (enabled)
        return 3;
    return 1;
}

int main(void)
{
    return step(1) + step(0) != 4;
}
EOF

mkdir -p build/profiles
./ccx --emit=exe --coverage-map=build/example.map example.ccx -o build/example
CCX_PROFILE_FILE='build/profiles/example-%p.profile' qemu-riscv64 build/example
ls build/profiles/example-*.profile
python3 tools/coverage.py build/example.map build/profiles/example-*.profile --min-lines=70 --min-branches=60
python3 tools/coverage.py build/example.map build/profiles/example-*.profile --format text
python3 tools/coverage.py build/example.map build/profiles/example-*.profile --format annotated
python3 tools/coverage.py build/example.map build/profiles/example-*.profile --format lcov > build/example.info
```

区间计数对应语句和初始化表达式，函数计数对应入口。原有行指标按每个插桩点的起始行汇总。注解格式从当前目录解析相对源码路径。lcov 导出包含可执行行、函数和分支记录。只有分支计数的行以该行最大的分支求值次数补充行记录。函数记录使用 `FN:起始行,结束行,函数名` 和 `FNDA:计数,函数名`，LCOV 2.x 可读取这些记录。[LCOV tracefile 格式](https://github.com/linux-test-project/lcov/blob/master/docs/man/geninfo.rst#tracefile-format)

同一行有已执行的语句和从未求值的条件时，LCOV 的严格一致性检查可能拦截该行。用 `genhtml --rc check_data_consistency=0 build/example.info` 可保留这两项计数并生成 HTML。

覆盖率构建使用整次构建分配的计数器编号，关闭模块缓存。计数递增使用普通内存读写。映射中的分支若被并发更新，或者进程在一次分支更新途中被终止，推导出的假边次数可能偏高或偏低。若映射文件的真边次数超过记录的总次数，报告逐份保留真边，将该分支的假边计为零，再与其他文件合并。默认模式的文件若出现同样的不一致，报告会拒绝该文件。覆盖率指标的分母按上述 CCX 插桩规则计算。

用与当前源码兼容的静态种子执行 `make coverage-native`。流程先冷构建当前 CCX，再由它生成带插桩的编译器，使覆盖率映射和计数使用当前版本。随后执行编码和编译回归、两种 Mach-O 回归、ELF 对象互操作、优化回归与原生单测和变异回归。各脚本按宿主和运行器选择可执行的产物。自测使用映射模式，以记录终止测试驱动的回归用例。可通过 `QEMU_RISCV64`、`QEMU_AARCH64` 或 `QEMU_X86_64` 指定运行器。跨容器运行器须转发 `CCX_PROFILE_FILE` 与 `CCX_PROFILE_MODE` 并让目标程序能写入宿主报告目录。完整流程应在目标环境运行，使测试脚本、编译器和测试子进程共享进程号空间。由外部运行器启动带插桩编译器时，流程跳过依赖这一条件的原生测试脚本。种子需要模拟时用 `COVERAGE_SEED_RUNNER` 指定对应的执行程序。

```sh
make coverage-native COVERAGE_SEED=./ccx-stage3 COVERAGE_TARGET=aarch64-linux-lp64
```

在 macOS 上用 `COVERAGE_TARGET=aarch64-macos-lp64` 或 `COVERAGE_TARGET=x86-64-macos-lp64` 选择架构。Apple Silicon 可经 Rosetta 执行后一种目标。

用 `ccx test MANIFEST --coverage-map=FILE` 记录普通测试运行中的模块代码。测试驱动在 `Tests:` 所打印的目录按工作进程和写出时的 PID 生成 `result-*.profile`。计数文件以 0600 权限创建。在容器中运行时，用运行进程所属的 UID 读取或复制报告。即使多个容器的进程号相同，结果路径也各自独立。该选项用于执行未变异的测试，可与 `--filter`、`--jobs` 及 `--runner` 组合。

```sh
./ccx test tests/native/bytes.build --coverage-map=build/bytes.map
python3 tools/coverage.py build/bytes.map build/test/run-XXXXXX/result-*.profile --format text
```

`make coverage-native` 打印报告目录。`profiles/run.*` 下的每次编译器调用各有一份 `arguments` 记录和计数文件，汇总位于 `coverage.json`。用 `COVERAGE_MIN_LINES` 和 `COVERAGE_MIN_BRANCHES` 设置独立阈值。这条构建、运行和报告路径使用 CCX 静态种子、目标运行环境与项目的 Python 报告工具。[报告工具](tools/coverage.py) · [自测驱动](tools/coverage_check.sh)

### 与 llvm-cov 的差距

2026-12-04 以 `tests/check.sh` 为同一负载对比了两套工具。原生覆盖率使用带插桩的 AArch64 Linux 编译器，在 Linux 容器中运行。llvm-cov 使用门禁构建的插桩宿主版。另用 7 个小程序逐个语法结构对照 LLVM 20.1.8。在两者共有的 14 个源文件上，结果如下。

| 项目 | llvm-cov | CCX 原生覆盖率 |
| --- | --- | --- |
| 行 | 9179/12547，73.16% | 7067/9877，71.55% |
| 分支 | 5252/8230，63.82% | 5171/8086，63.95% |
| 写出计数的编译器进程 | 364/364 | 249/364 |
| 编译器自身构建耗时 | 483 ms 到 486 ms | 14.1 s 到 52.3 s，约 3.7 倍 |

原生工具没有把未执行的行计为已执行。对比中确认了以下问题。

- 对拍时计数只在 `main` 返回后写出。`check.sh` 中 115 次以诊断结束的编译没有计数，测试实际执行的 113 行被报告为未执行，其中 62 行是 `fail` 调用。Linux 目标已在 CCX 系统调用入口刷新主动退出的计数，并提供映射文件模式以记录异常终止前的计数。
- 对拍时，运行时直接使用文件描述符 3，可能把计数写进程序自己打开的文件或标准输出。计数输出已改为通过 `CCX_PROFILE_FILE` 选择路径，支持 `%p` 展开和独占创建。
- 首次对拍时，每个插桩点调用一次计数函数，开销约为 3.7 倍。现已将计数更新内联，并以求值次数和真边次数推导普通分支的假边。
- 行的分母只含语句起始行，比 LLVM 少约 21%。续行、花括号、不带初始化的声明、`case` 标号和 `for` 头部各行不计入。报告按行合并同一行的多个插桩点并丢弃列号，因此部分执行的行显示为已覆盖。循环首行的计数是进入次数，不是迭代次数。
- 首次对拍时，短路运算只记录左操作数，常量的不可达边仍计入分母，`switch` 的假边取决于后端比较顺序。上述分支语义已修正。少数纯地址表达式和嵌套常量三元仍按保守方式统计。开发门禁用同一份用例逐项比较 CCX 与 LLVM 的分支位置、真假计数和覆盖分母。用例是只含 C 语法的模块，Clang 编译 `tools/c_view.py` 写出的 C 视图。视图清空模块声明行，并把 `extern "C"` 改为 C 的写法，行列与模块一致。[Clang 源码覆盖率](https://releases.llvm.org/20.1.0/tools/clang/docs/SourceBasedCodeCoverage.html)
- 原生报告现支持函数与区间覆盖、文本汇总、带注解的源码和 lcov 导出。HTML 可由 lcov 产物生成。尚缺 MC/DC 与原子计数。原生编译器自测已运行优化和变异回归，测试子进程也可单独生成对应测试套件的计数报告。

整改项见 [待办清单](TODO.md#原生覆盖率)。

内联计数在 Apple Silicon 上用同一份 ARM64 macOS 源码和 `bootstrap-macos.ccx` 冷构建测量。三种编译器各交替执行三次。中位耗时为无插桩 2.81 秒、调用计数函数 8.18 秒、内联计数 3.20 秒。与调用计数函数相比，内联后耗时减少约 61%，带插桩的编译器从 1.85 MB 增至 2.51 MB。三个版本重建的编译器产物字节一致。

### 原生覆盖率基线

基线固定为上面的六次回归脚本调用，包含两种 Mach-O 架构。运行器和工具可用性影响实际执行的用例，因此记录按目标和环境登记。macOS 基线启用了全部必需检查。Linux 基线在 AArch64 容器中测量，执行本机目标的产物，保留了跨目标编译，跳过了缺少运行器或 Clang 的外部检查。

| 编译器目标 | 行覆盖 | 分支覆盖 | 函数覆盖 | 区间覆盖 | 行和分支门槛 |
| --- | --- | --- | --- | --- | --- |
| ARM64 macOS | 10620/11728，90.55% | 7970/9988，79.80% | 746/763，97.77% | 10087/11185，90.18% | 89% 和 78% |
| AArch64 Linux | 10301/11857，86.88% | 7604/10074，75.48% | 732/770，95.06% | 9773/11315，86.37% | 85% 和 74% |

`make coverage-native` 取对应目标的默认门槛。两个百分比各自从实测值减去一个百分点后向下取整。可通过 `COVERAGE_MIN_LINES` 和 `COVERAGE_MIN_BRANCHES` 单独覆盖默认值，也可为其他目标显式指定门槛。低于门槛时保留完整 `coverage.json`，命令返回失败并打印不达标的指标。重测时使用相同的回归脚本、平台执行能力与 Clang 设置。[基线原始计数](tools/coverage_baselines.json)

## 开发门禁

`ccx build MANIFEST --emit=host-c -o FILE` 提供开发验证使用的标准 C 输出。目前支持一个使用 C 链接声明的实现模块及其声明接口和目标常量导入。有源码接口时，清单用 `entry` 选择实现模块，构建器在 C 输出旁生成 `.deps.h`，供宿主编译器读取接口。构建先用模块前端检查源码，再生成带源码位置的 C。字节操作模块由本次构建出的编译器投影。该投影供宿主单元测试、LLVM 覆盖率、模糊测试和源码变异使用。目标运行回归直接编译同一个模块。宿主 `make` 从固定历史版本构建开发用 C 输出工具，生成编译器前端、目标描述、IR、机器码、ELF、构建驱动和命令行入口等模块的宿主 C。这些模块从共享模块导入类型和 C ABI 声明。宿主种子链中的 `132873d` 引入了 `#attr[noreturn]`，用于投影采用该写法的 ABI、编译器和宿主运行时源码。`6c8eac7` 引入了 `nullptr`，用于投影改用它表示空指针的编译器和运行时源码。仅提供源码快照的开发环境可通过 `HOST_VIEW_CCX` 指定对应的宿主工具，该工具须能识别 `nullptr`。[字节操作模块](runtime/bytes.ccx)

前端用独立的内部类型检查 `nullptr`，在 IR 中将它表示为指针类型的零值。源码形式的宿主 C 投影将它写成 `((void *)0)`，与其他投影一样按 C11 编译，注释、字符串和同名前缀的标识符保持原样。只有字面量本身具有这一内部类型，条件和逗号表达式不能产生它，所以投影中的 `((void *)0)` 始终是 C 的空指针常量，可以直接转换为函数指针。前端在每个表达式上记录整型常量表达式的限制。用 `nullptr` 的值计算出的整数，以及逗号或赋值表达式的整数结果，即使折叠为零，也不能用于任何要求空指针常量的位置。模块接口继续使用声明中的普通指针类型。

前端对空初始化的结构体、联合体和数组整块清零，包括填充字节。小于 64 字节的对象按对齐写零，每次最多 8 字节，较大的对象使用逐字节循环。源码形式的宿主 C 投影将顶层和静态对象的空初始化 `{}` 写成 `{0}`，前端只在解析初始化时记录这处改写，注释、字符串和语句块中的空花括号保持原样。C11 规定静态对象的填充字节为零。自动对象的初值只有常量零时，Clang 整块清零，回归用例检查这一点。自动对象的嵌套成员使用 `{}` 时，其他成员可能运行代码，C11 不保证该成员的填充字节为零，宿主 C 因此改由验证后的 IR 生成。编译器源码由宿主种子投影，只在顶层或静态对象使用空初始化。

宿主 C 输出依据前端已经解析的方法名和接收者类型，将 `impl` 中的方法表示为普通 C 函数。每个块先发出函数原型。定义和调用都使用同一个生成的函数名，接收者作为第一个参数。非左值接收者复制进复合字面量，与目标代码中的临时副本一致。只有模块分析结束时仍为内部链接的方法才加 `static`。方法体保留原始源码行号，供 Clang 插桩和 LLVM 覆盖率报告使用。门禁用同一份用例生成宿主 C 与三个目标的 ELF，验证前向调用、`const`、函数指针字段、接收者单次求值，以及 `?:`、赋值和逗号结果作为接收者时只修改副本。[宿主与目标共用的用例](tests/modules/impl_host.ccx)

使用受管类型，或在自动对象的嵌套成员中使用空初始化时，宿主 C 输出从验证后的 IR 生成一个包含已选模块的 C 编译单元。标签和块参数传递沿用 IR 控制流。所有权转交、逆序清理和越界陷入使用前端已生成的操作。CCX 模块内的聚合参数通过独立副本传递，普通 C ABI 聚合由宿主编译器按目标的大小和对齐分类。 CCX 内取得的 C ABI 函数地址与外部 C 代码取得的地址一致。C 链接名称使用编译该输出的宿主编译器的 `__USER_LABEL_PREFIX__`，与清单目标的对象格式无关，所以无论清单指定 ELF 还是 Mach-O 目标，输出都能与为宿主编译的 C 对象链接。x86-64 的整型除零在原生产物与宿主 C 投影中都触发 `SIGFPE`。生成的 `#line` 保留操作的源码位置。macOS 回归用 Clang 编译投影并执行普通 C 对象互操作及正反例。[宿主 C 与原生回归](tests/language/managed_heap_macos.sh)

宿主文件读写、诊断、缓存和系统 ABI 绑定均使用 CCX。宿主构建按自身平台选择 Linux 或 Darwin 绑定，macOS 自举清单选择相同的 Darwin 模块，并直接生成供 Apple `ld` 验证的编译器对象。Linux 静态自举清单继续链接系统调用运行时。编译器单元测试直接导入 CCX 类型与 ABI 模块，在宿主门禁中转成 C 执行。libFuzzer 驱动使用 C 的 `setjmp` 和 `longjmp`，从同一组 CCX 模块生成所需声明。[宿主运行时](runtime/host.ccx) · [平台绑定](runtime/host_platform.ccx) · [macOS 自举清单](bootstrap-macos.ccx) · [单元测试](tests/unit/unit.ccx)

提交前运行 `make quality`。开发环境需要 Python 3.8+、一套含 `clang`、libFuzzer、ASan、UBSan、`llvm-cov`、`llvm-profdata` 和 `llvm-objcopy` 的 LLVM，以及 RV64 Linux 或能够运行 RV64 Linux ELF 的程序。把 LLVM 放进 `PATH` 时会选取对应工具，也可以显式指定工具目录。门禁会使用原生 RV64 Linux 或从 `PATH` 发现 `qemu-riscv64`。自定义运行器接收一个 ELF 路径并返回该程序的退出状态。`ccx test` 在超时或被中断时结束运行器所在的整个进程组。运行器若经 `docker run` 启动程序，应加 `--init`。否则程序是容器中的 1 号进程，不会因 `SIGTERM` 结束，客户端随后被 `SIGKILL` 结束时，挂起的测试会留在容器中，需用 `docker ps` 检查并清理。

裸机启动门禁另需 `qemu-system-riscv64`。默认从 `PATH` 查找，也可通过 `QEMU_SYSTEM_RISCV64` 指定可执行文件。使用 `make check-rv64-virt` 单独运行。完整门禁的 `rv64-virt.log` 记录 QEMU 版本、装载参数、退出状态、超时和串口输出。ELF 与各场景的原始日志位于对应报告的 `rv64-virt/`。

Wasm 门禁使用 `wasm-tools` 或 WABT 的 `wasm-validate` 检查模块，再用 Node.js 验证导入、导出及执行结果。可通过 `CCX_WASM_VALIDATOR` 和 `CCX_WASM_NODE` 指定工具路径。使用 `make check-wasm` 单独运行。完整门禁记录 `wasm.log`，并将产物保存在报告的 `wasm/` 目录。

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
| CCX 原生单测与 IR 变异 | 运行字节操作、词法分析、目标编码、数据布局和构建驱动的原生单测，包括经 `abi::fail` 退出的 `#test[exit=1]`。编码和数据布局套件的检出率分别不低于 95% 和 94%，存活项须与登记的等价变异一致。用字节操作及专用回归验证模块范围变异、进程隔离、超时，以及检出、存活和未到达的区分。检查断言、超时、信号、退出状态和提前退出的分类，辅助函数中的断言，全名筛选，输出文件，超时与中断时的进程组清理，运行器无法启动或结果记录损坏时的框架错误，以及命令状态 0、1、2。用延迟一秒启动的运行器验证运行时限和原逻辑耗时从启动记录算起，`--start-timeout-ms` 单独限制启动。挂起驱动越过启动时限的运行器验证迟到的启动记录不算启动，只延迟复核的运行器验证未按时启动的复核记为框架错误。挂起、崩溃和退出的变异计为带原因的检出。用算子组示例逐组核对检出与存活。对拍单批与拆批中每个变异体的编号、改动、结论和检出测试。越界读写的变异体以断言、信号、输出上限还是超时结束，取决于测试程序的堆布局和模拟速度，因此对拍不比较失败原因。对拍有无 `--filter` 的编号，验证容量不足时自动拆批，以及批次程序拒绝其他批次的编号。为预定义源码变异运行等价的原生变异。[运行方式](LANGUAGE.md#原生单元测试) · [实现计划](TESTING_PLAN.md) · [算子组示例](tests/native/operators.ccx) · [预定义变异的原生对应](tests/native/curated.ccx) · [编码测试](tests/native/encoding.ccx) · [构建驱动测试](tests/native/private/build.ccx) |
| 自举验证工具 | Linux 自举工具拒绝其他架构、非 64 位小端、程序头越界和带动态解释器或动态段的 ELF，进程追踪只接受该代编译器。`tests/native_test.sh` 拒绝未知的 `CCX_NATIVE_TARGET` 和 `CCX_NATIVE_SCOPE`。`make check` 默认选择原生单测的基线范围，并接受环境变量或命令行中的 `CCX_NATIVE_SCOPE=full`。门禁忽略 shell 中的范围和目标，总是在宿主目标上运行完整范围。提交钩子接受有通过记录的内容和相对 HEAD 只改动 Markdown 的提交，拒绝其他改动、首个提交、改名为 Markdown 的源码和格式错误的暂存变更片段。输出语料工具覆盖 C 夹具、单文件模块夹具、文本 IR、模块示例和八个目标，Wasm 回归的可执行模块、RV64 `virt` 镜像、一个模块的 C 投影，以及五个自举目标的编译器。工具对相同产物给出相同清单，列出不同的条目及其诊断，汇总时拒绝缺少的任务、多余的语料、不同的清单和不等于语料编译器的 Stage 3。编译命令只能以 0 或诊断后的 1 结束，信号、其他状态和超时即使在各编译器上相同也判为失败。 |
| IR 指令回归 | 手写 IR 用例包含当前 15 类操作、整数转换及三个目标包的 `i32`/`i64` 二元算术和位运算。编译为各目标的 ELF 后检查执行结果，另核对 `unreachable` 的陷阱编码和指针操作的非法类型诊断。 |
| 编译和执行回归 | 已提交的正反例全部通过。模块和 IR 生成的 RV64 ELF 在对应 Linux 环境运行。对拍用例的执行结果与 Clang 编译其 C 视图的原生结果相同。 |
| C 结构体布局 | 用 Clang 编译的 C 用例对拍三个 Linux LP64 目标与 Windows x64 的 LLP64 布局。比较标量大小、自然对齐、字段偏移、嵌套记录、联合体和数组步长。CCX 一侧编译同一份记录的单文件模块，以及带成员函数的模块版本。 |
| LLVM 覆盖率 | 宿主版生产源码的行覆盖率至少 88%，分支覆盖率至少 70%。 |
| CCX 原生覆盖率回归 | 检查未执行行、短路和循环的精确计数、多次运行合并、阈值失败，以及拒绝与映射不匹配的计数。检查 `%p` 展开、fork 后分别写出、已有文件和文件描述符 3 的保护。用两模块程序验证跨模块计数。 |
| libFuzzer + ASan/UBSan | 默认运行 20,000 次，起始语料覆盖目标描述、文本 IR、单文件模块和 ELF 对象。进程正常退出。 |
| 宿主版源码变异 | 重编译预定义变异，验证用例能识别数据对齐、字节比较方向、`%p` 展开和覆盖率文件覆盖错误。整数边界和立即数上限由原生单测中对应的变异检出。 |

每次运行生成独立的 `build/quality/run-*` 目录，包括测试日志、LLVM JSON 与 HTML 覆盖率、fuzz 语料及崩溃样本目录。门禁、`tests/native_test.sh` 和 `make coverage-native` 各自只保留最新的 `CCX_KEEP_REPORTS` 份报告目录，默认 10 份。`make clean-reports` 删除全部报告，直接运行 `ccx test` 产生的 `build/test/run-*` 也由它清理。门禁失败返回非零状态。覆盖率来自插桩宿主版。自举阶段保留无外部工具的编译路径。AArch64 和 x86-64 Linux 可执行对应目标的回归，其他宿主可通过 `--aarch64-runner` 或 `--x86-64-runner` 指定运行器。将 `--compiler-under-test ./ccx-stage2` 加入 `QUALITY_ARGS` 后，门禁会用指定的编译器重复编译与执行回归，记录在 `candidate.log`。

门禁开始时按 `git add -A` 的范围计算被测内容的 git tree。通过且运行期间内容未变时，把该 tree 记录到 Git 公共目录的 `ccx-quality/` 中，同一仓库的各工作树共享这些记录。`tools/hooks/pre-commit` 拒绝暂存内容没有通过记录的提交，用 `git config core.hooksPath tools/hooks` 启用。暂存内容相对 HEAD 只改动 `.md` 文件时，钩子不要求通过记录。门禁只读取其中 `changes/` 下的变更片段，这类提交改动片段时，钩子用 `tools/changelog.py check --tree` 校验暂存的片段。改名按原路径和新路径分别判断，把源码改名为 Markdown 仍需通过记录。只提交部分改动时，应让门禁检查的内容与暂存内容一致。[提交钩子](tools/hooks/pre-commit)

### GitHub 合并门禁

贡献者向 `main` 提交 Pull Request，由维护者审核。GitHub Ruleset 可要求 `.github/CODEOWNERS` 中指定的维护者批准，并要求 **Linux quality**、**macOS check**、**Windows x64 PE execution** 和 **Bootstrap** 下的检查通过。**Bootstrap / Compare outputs** 要求全部自举任务成功，包括不单独设为必需检查的 Intel 任务和 RV64 原生单测任务。启用推送新提交后撤销旧审批，可以确保维护者审核的是当前改动。[代码所有者](.github/CODEOWNERS) · [CI 工作流](.github/workflows/ci.yml)

Linux 任务在 AArch64 Ubuntu 上运行完整的 `make quality`。AArch64 ELF 本机运行，RV64 和 x86-64 ELF 由 QEMU 用户态运行器执行。macOS 任务以完整的原生单测范围执行 `make check`，要求两个 Mach-O 架构都实际运行，x86-64 经 Rosetta 执行。两个任务均要求 Clang 对象互操作检查，日志可从 Actions 的运行详情下载。[CI 测试矩阵](tests/CI.md)

Bootstrap 调用可复用的自举工作流。三个 Linux 目标、macOS 的 aarch64 目标，以及分别在 Intel runner 和 Rosetta 上运行的 x86-64 macOS 目标各自从种子三代重建，RV64 原生单测在另一个任务中并行运行。Linux 任务由宿主版交叉生成种子，运行 Linux 自举验证工具，并要求 Stage 2 与种子一致。Linux 任务用 GCC 构建宿主版，macOS 任务和本地 macOS 开发环境用 Clang，两者对函数实参的求值顺序可能不同。生成 IR 的调用不能同时出现在同一次调用的多个实参中，否则宿主版的输出取决于构建它的 C 编译器。[聚合复制顺序回归](tests/copy_order.sh)每个自举任务用 [输出语料工具](tools/output_corpus.py) 让宿主版和 Stage 3 为全部八个目标编译同一组单文件模块、文本 IR 和模块清单，生成 Wasm 可执行模块与 RV64 `virt` 镜像，并构建五个自举目标的编译器，两者的产物和诊断须逐字节一致。**Compare outputs** 汇总各任务的语料，要求它们完全相同，且各任务的 Stage 3 等于语料中该目标的编译器。因此每种宿主版和每个 Stage 3 都证明自己为全部目标生成的字节相同，产物是否正确只需由 Linux quality 和 macOS check 的回归核对。x86-64 Linux 由 Stage 3 执行完整原生单测。AArch64 Linux 的 Stage 3 只运行基线范围，完整范围由 Linux quality 运行。RV64 在 AArch64 Ubuntu 上经 binfmt_misc 注册的 QEMU 运行各代编译器。模拟运行的编译器执行全部原生单测耗时过长，因此由宿主版生成 RV64 测试程序并经 QEMU 执行。macOS 任务为各自架构生成种子，运行 macOS 自举验证工具。x86-64 的 Intel 任务运行完整原生单测，Rosetta 任务运行基线范围，`macos-15-intel` 退役后由 Rosetta 任务接替，见 [CI 测试矩阵](tests/CI.md#检查分类与放置)。各代摘要写入运行概要，`bootstrap.log`、进程追踪和语料清单作为产物上传。

CI 只重建 PR 的最新提交。手动运行 **Bootstrap each commit** 可逐个重建分支相对基准分支新增的提交，单次最多 20 个，每个提交运行完整的 Bootstrap 工作流。[自举工作流](.github/workflows/bootstrap.yml) · [逐提交自举](.github/workflows/bootstrap-commits.yml)

```sh
gh workflow run bootstrap-commits.yml --ref BRANCH -f head=BRANCH
gh run watch
```

### 用 QEMU 运行 Linux 目标测试

在 Linux 上使用 QEMU 用户态运行器。下例由宿主版 CCX 生成 RV64 静态 ELF，`qemu-riscv64` 直接执行该文件，无需准备 RV64 系统镜像或 sysroot。用例预期返回 `42`。

```sh
make
./ccx --target=riscv64-linux-lp64 --emit=exe tests/language/compile.ccx -o build/example-rv64
status=0
qemu-riscv64 build/example-rv64 || status=$?
test "$status" -eq 42
```

回归脚本共用一套执行策略。Linux 宿主直接运行同架构的 ELF。其他架构依次使用 `QEMU_RISCV64`、`QEMU_AARCH64`、`QEMU_X86_64` 指定的运行器和 `PATH` 中的 `qemu-riscv64`、`qemu-aarch64`、`qemu-x86_64`。macOS 产物经 `/usr/bin/arch` 运行。外部对象互操作使用 `CCX_TEST_CLANG` 或 `CCX_MACHO_CLANG` 指定的 Clang，未指定时使用 `PATH` 中的 `clang`，并按该 Clang 支持的架构逐项检查。无法执行的检查在标准错误打印 `SKIP` 行，其余检查照常运行。`CCX_REQUIRE_RUNNERS` 列出不得跳过的类别，以空格分隔，也可写 `all`。类别有 Linux 执行的 `riscv64`、`aarch64`、`x86_64`，Mach-O 执行的 `macos-arm64`、`macos-x86_64`，以及外部 Clang 对象的 `clang`。[共享执行策略](tests/runner.sh)

下例要求 `make check` 必须执行 RV64 产物。单独验证词法单测和 IR 变异时，用 `--runner` 指定同一个运行器。完整门禁通过 `QEMU_RISCV64` 或 `--rv64-runner` 选择运行器并传给测试脚本。门禁另把 RV64、`clang`，以及宿主原生或已提供运行器的 Linux 架构加入 `CCX_REQUIRE_RUNNERS`。

```sh
export QEMU_RISCV64="$(command -v qemu-riscv64)"
CCX_REQUIRE_RUNNERS=riscv64 make check
./ccx test tests/native/lexer.build --target-file=targets/riscv64-linux-lp64.target \
  --runner="$QEMU_RISCV64" --mutate --min-mutation-score=100
make quality
```

执行其他 Linux 目标的回归时，把 `qemu-aarch64` 和 `qemu-x86_64` 放进 `PATH`，或用 `QEMU_AARCH64`、`QEMU_X86_64` 指定运行器。完整门禁对应使用 `--aarch64-runner` 和 `--x86-64-runner`。`tests/native_test.sh` 默认测试宿主对应的目标，设置 `CCX_NATIVE_TARGET` 为某个 Linux 目标后改测该目标，并按同一策略选择运行器。设为 macOS 目标时，由 `/usr/bin/arch` 直接运行，Apple Silicon 上的 x86-64 经 Rosetta 执行。脚本默认运行完整范围，`make check` 默认改用基线范围。`CCX_NATIVE_SCOPE=baseline` 跳过 [tests/native_mutation.sh](tests/native_mutation.sh) 中各套件的变异得分检查，保留 `-O0` 与 `-O1` 的基线结果、测试运行器的进程、超时和信号行为，以及变异冒烟测试。它供日常检查，以及同一目标已在别处运行完整范围的其他编译器二进制使用，分工见 [CI 测试矩阵](tests/CI.md#检查分类与放置)。完整门禁和 `make coverage-native` 总是运行完整范围。门禁的 `compile.log` 记录 RV64 产物的执行命令和退出码，`native-test.log` 记录原生单测和变异结果。LLVM 的行和分支覆盖率由运行在 Linux 宿主上的插桩二进制采集。[回归脚本](tests/check.sh) · [原生测试脚本](tests/native_test.sh) · [变异得分套件](tests/native_mutation.sh)

#### 在 macOS 上通过 Docker 运行

从带有种子提交历史的普通 Git 克隆根目录启动 Alpine 容器。以下过程将当前工作区复制到容器内，保留源码改动和 Git 历史，并将容器的构建产物与 macOS 构建产物隔离。

```sh
docker run --name ccx-qemu -it \
  --mount "type=bind,source=$PWD,target=/source,readonly" \
  --workdir /work/ccx alpine:3.22 sh
```

在容器内安装工具并运行检查。Apple Silicon 上的容器为 Linux AArch64，AArch64 产物直接运行，RV64 和 x86-64 产物经 QEMU 运行。也可在同一环境运行上面的单项测试。

```sh
apk add --no-cache build-base git clang20 compiler-rt llvm20 python3 qemu-riscv64 qemu-x86_64
tar -C /source --exclude=./build --exclude=./ccx --exclude=./ccx.dSYM -cf - . | tar -xof -
export PATH="/usr/lib/llvm20/bin:$PATH"
export QEMU_RISCV64=/usr/bin/qemu-riscv64 QEMU_X86_64=/usr/bin/qemu-x86_64
CCX_REQUIRE_RUNNERS='riscv64 aarch64 x86_64 clang' make check
make quality QUALITY_ARGS='--x86-64-runner /usr/bin/qemu-x86_64'
```

如果 `fuzz.log` 在完成 20,000 次运行后报告 libFuzzer 的 `StartRssThread` 泄漏，可只屏蔽该工具函数的泄漏报告并重跑门禁。ASan、UBSan 和其余泄漏检查继续运行。

```sh
printf 'leak:StartRssThread\n' > /tmp/ccx-lsan.supp
LSAN_OPTIONS=suppressions=/tmp/ccx-lsan.supp make quality
```

退出容器后，可将门禁报告复制回 macOS。Mach-O 的本机运行与自举见 [macOS 验收流程](MACOS_PLAN.md#5-验收-macos-自举)。

```sh
mkdir -p build/quality
docker cp ccx-qemu:/work/ccx/build/quality/. build/quality/
```

## 版本与发布

`src/version.ccx` 保存版本常量。开发版本使用 `X.Y.Z-dev`，预发布使用 `X.Y.Z-rc.N`。`ccx --version` 输出源码版本，构建不读取 Git。普通 PR 新增 `changes/*.md`，正式发布用 `python3 tools/changelog.py release X.Y.Z` 汇总片段并更新版本，预发布保留片段。工具从 `main` 第一父提交链取得 PR 编号和 UTC 合并日期，合并标题缺少 PR 编号时经 GitHub API 按合并提交查询。

发布 PR 使用 `release/vX.Y.Z` 或 `release/vX.Y.Z-rc.N`。合并后，维护者为 `main` 上的该提交创建附注 tag 并推送。仓库已启用不可变发布，并用 Ruleset 保护 `v*` tag。`main` 要求 `Change record` 通过，并允许 merge commit 和 squash merge。发布工作流再次核对提交与版本，保存通过自举的五个 Stage 3，核对摘要并打包。最终归档分别在对应平台解压并编译运行示例。通过后为归档和校验和生成构建来源证明，使用草稿上传并核对全部资源摘要，再公开 Release。公开步骤跨 tag 串行执行。新正式版只有高于所有已公开正式版本时才设为 latest。[发布规则](RELEASE.md#发布步骤)

PR CI 在自举之后演练打包和归档验证。发布工作流合入默认分支后，还可用 `gh workflow run release.yml -f commit=COMMIT` 手动演练指定提交，下载 `release-packages-SHA` 产物。演练不创建 tag 或 Release。

包的 `lib/ccx/targets/` 包含全部目标描述、重定位和平台库导入清单。安装器校验 SHA-256，验证新版本后用一次重命名切换 `PREFIX/bin/ccx` 链接，并保留上一版本。相同内容的重装仍会验证，并复用已验证的版本目录。修复同版本时先写入独立目录，原子切换后保留此前目录供恢复。Linux 的 `flock` 或 macOS 系统自带的 `perl` 以 `flock(2)` 限制并发安装，进程退出后系统自动释放锁。示例在版本的临时目录中编译和运行，不受系统临时目录禁止执行的影响。`BUILDINFO` 记录源码提交、自举命令、构建清单及种子和各代摘要。复建时需完整克隆仓库、检出对应提交，并按记录使用对应清单和目标构建。宿主版构建会调用固定历史版本，GitHub 的源码归档缺少这些提交。后续版本的自举种子由仓库的自举流程生成。
