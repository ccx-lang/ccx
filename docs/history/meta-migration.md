# meta 迁移记录

本文存档 [meta 容器](../design/meta.md)的迁移计划：迁移前散落在各处的同类信息，以及 S1a 至 S7 各步的内容和验收。各步都已交付，现行的结构和约定以 meta 设计为准，S7 的收尾见[优化计划](../plans/optimization.md#s7-进度与收尾)。文中的源码行号指 `8af3202`，编号 P0 至 P7 是优化计划的阶段。

## 迁移前的零散设计

栈顶已有多处同类信息，各自用不同方式存放。

| # | 现有设计 | 位置 | 问题 | 归入 |
| ---: | --- | --- | --- | --- |
| 1 | `source_operation`，共 18 个取值 | `src/types.ccx:213`，枚举在 `:512-517`；前端写入，`mutate.ccx` 和 `optimize.ccx` 读取 | 见表后说明 1 | 出处部分归入 `src.*` 的构造和运算符字段；受管识别改为语义指令（如 `heap.at`）；`HEAP_BOUND` 和清零改为锚点 SYNTHETIC 加 `opt.created.by` |
| 2 | `source_unsigned` | `types.ccx:216` | 只为变异保存运算符的有无符号 | `src.*` 的运算符字段 |
| 3 | `source_target`、`source_fallthrough`（块号），`source_condition`（操作号） | `types.ccx:218,220`；`mutate.ccx:379,401,848,915-964` 用 `fn->block[idx - 1]` 读取 | 见表后说明 2 | 构造节点中的锚点字段（`MV_ANCHOR`）。这样以后变异和覆盖率可以在 `-O1` 下运行 |
| 4 | `Operation.size` 兼作堆下标的元素步长 | `types.ccx:211` | 同一字段的含义随标记变化 | 作为 `heap.at` 指令的操作数 |
| 5 | `Location loc` | `Value`、`Operation`、`Definition`、`Block`、`Function`、`Global` 等十余个结构体；路径是借用指针（`location.ccx:4`） | 见表后说明 3 | 改为锚点的 `origin`，路径改为字符串编号。`Value.loc` 只保留给解析诊断，到 P4 索引化 IR 时去掉 |
| 6 | 值域和守卫事实 | `optimize.ccx` 的 `IntegerRange`、`ValueFact` 和 `GuardBranches` | 后续 pass 可能重新证明相同的检查条件 | S5 用 `fact.range`、`fact.guard` 记录可核查的证明。局部分析留在各 pass 内 |
| 7 | 循环变换的轮数上限 | `HEAP_VIEW_LIMIT = 8`（`optimize.ccx:2375,3006`），以及展开和版本化的轮数 | 上限按流水线的单次运行计算，内联后重跑就会翻倍（D2 组）。#36 实测每个函数生成 5 个副本，文档写的是 3 个 | 改为 `loop` 节点上的累计计数 |
| 8 | 文本 IR 丢失受管标记 | `ir_write.ccx` 只输出 `volatile` 等语义关键字 | `-O1` 输出的文本 IR 再优化一次，结果不同（D2 组） | `code_key` 种类随文本 IR 往返；受管语义改为指令后，这个问题不再存在 |
| 9 | 覆盖率的 `coverage_form` | `c.ccx:60,1588-1596` | 计数器在前端插入，覆盖率也只能用于 `-O0` | 以后可以改为在优化后按构造插入计数器，计数器编号记入 `test.*` |
| 10 | `switch` 降成比较链 | `c.ccx:4772`；`case` 比较带 `SOURCE_CASE`（`:4815`） | 后端无从得知这是一个 `switch` | 构造节点 `switch` 加角色 `case`，跳转表 pass 通过反向查询重建多路分支。这条路径可以丢弃，与 P7 的 IR 多路分支二选一，或先后衔接 |

表中问题的详细说明：

1. **`source_operation` 一个字段承担三种用途：**
   - **变异用的出处：** 14 个取值。
   - **优化器识别受管语义的依据：** `HEAP_HANDLE`、`HEAP_SUBSCRIPT`、`HEAP_RELEASE`，见 `optimize.ccx:1055,2387,2395,2419,2658`。
   - **优化器自己的标记：** `HEAP_BOUND`，见 `:2611,2718`。

   此外，内联会把合成指令的这个字段清零（`:3468`），相当于隐式标记了"由优化器生成"。
2. **块号和操作号挺不过优化。** 迁移前这几个字段存的是下标，优化器不会重映射它们。当时 `ccx test` 只在 `-O0` 下运行变异和覆盖率。
3. **`Location` 占用多、寿命短、不进文本 IR：**
   - 每个操作数都带一份位置。一个 `Operation` 里有 32 个实参，两条边又各有 32 个实参。
   - 路径的寿命依赖源码缓冲区。
   - 文本 IR 不输出位置，只有宿主 C 输出 `#line`（`ir_write.ccx:445-450`）。

不放进 meta 的现有设计：

| 现有设计 | 位置 | 理由 | 去向 |
| --- | --- | --- | --- |
| `volatile_access`、`arg_narrow`、`Byval`、`return_layout`、`no_return`、`internal`、`link_untyped` | `types.ccx` | 属于语义或 ABI，丢了会出错。`volatile` 已经是文本 IR 的关键字（`ir_write.ccx:218`），这是正确的做法 | 保持为指令或声明的语法 |
| `frame_size`、`stack_adjust_end`、`scratch_save_end`、`scratch_offset`、`abi_shape` | `types.ccx:264-265` | 后端的输出（如 Win64 展开信息），写对象时必须用到，不能丢弃 | P5 移入 MIR 的函数记录 |
| 后端规划表：`LiveInterval`、`CompareBranch`、`BinaryFusion`、`ConditionalJump`、`VectorSum`、`LoopConstant`、`FrameSlots`、`CallLayouts` | `code.ccx` | 单个 pass 内的中间结果 | 留在 pass 内，P5 以后成为 MIR pass 的局部数据。布局可读取 meta 中的冷热提示和循环出处 |
| 目标包的 `opt.*` 区块 | 目标描述 | 属于目标配置，不属于某个实体 | 留在目标包 |
| `--stats` 的 pass 统计 | #44 | 属于测量数据 | 保持现状 |

## 迁移前提

- **记录类型容量。** 容器预计新增约 10 个结构体。审核时 `C_RECORDS = 192`，自举清单的余量为 0（B 组实测）。`8b2290c` 已把上限提到 256。开工前按实际清单核对余量。
- **函数容量。** 审核时 `MAX_FUNCS = 1344`，余量约 40 个。现在函数表按稳定页分配，上限 2048（`713c367`、`f25820d`）。容器接口约需 20 到 30 个函数，已经够用。
- **不需要过渡种子。** 只改编译器内部的数据结构和文本 IR，不改 CCX 语言语法。

## 迁移步骤

各步可独立审核。S1a 与 P4 的 pass 调度在同一阶段交付，S1b 随后实施。[meta 插入点与依赖](../plans/optimization.md#meta-插入点与依赖)

| 步 | 内容 | 验收 |
| --- | --- | --- |
| S1a 公共底座 | 实现值存储、锚点、注册机制、通用文本语法和验证框架 | 按下文纯重构契约验收，覆盖语法和验证器正反例 |
| S1b meta 线 | 在底座上实现 meta 种类和挂载、按需建立反向索引、接入变换通知 | 按下文纯重构契约验收，检查不带 meta 的文本 IR 和带 meta 的往返 |
| S2 出处 | 前端建立构造树。将 `source_operation` 的出处取值、`source_unsigned`、`source_target`、`source_fallthrough` 和 `source_condition` 迁至出处节点，变异改走锚点接口，路径改用字符串编号 | 按下文纯重构契约验收。核对目标块和贯穿块字段的块序号均已迁为锚点 |
| S3 受管语义 | 堆句柄、下标、释放改为语义指令，`size` 不再兼作步长；用语义指令取代 `heap_origin`（`7666e29` 的窄修复）；用 SYNTHETIC 取代 `HEAP_BOUND` 和清零 | `7666e29` 的伪变异回归保持通过；受管回归覆盖三个 Linux 目标；文本 IR 往返后再优化，结果相同 |
| S4 循环节点 | 加入 `loop` 节点和累计计数，上限从按函数（`081587d` 已在初轮与内联后重跑间共享）改为按循环计算，并推广到堆视图外提和展开上限 | 内联前后同一循环的变换次数相同；#36 的副本数与文档一致 |
| S5 事实 | 值域和守卫事实仅用于去除冗余运行时检查和补充诊断，加入 `--check-facts` | 对拍源码接受、拒绝及运行结果，核对检查可去除时的 IR，并确认仍必要的检查会陷入 |
| S6 `-O1` 下的测试 | 在 S2 的块出处锚点迁移完成后启用优化后的变异和覆盖率，用原位点编号归并运行结果，用 `clone_of` 核对 IR 出处 | 先用会改变块布局的夹具核对目标块与贯穿块的锚点，再比较 `-O0` 和 `-O1` 的变异点集合并说明得分差异 |
| S7 MIR 与产物 | 随 P5 实现 `meta_lower`，块布局和对齐读取提示，加入 `--meta-map` 和剖析数据读回 | MIR 迁移本身逐字节一致；地址映射能把基准的热点指令对应回源码行 |

**S1a、S1b、S2 的纯重构契约。** 每一步分别固定源码、目标包、种子和参数，逐目标对比同档的 `-O0`、`-O1` 迁移前后产物字节，要求逐字节一致，并核对变异点集合和得分不变。新增结构体或函数后，按协作指南用固定宿主种子重新生成宿主 C，用驱动原生套件验证完整模块集合的容量。按 P1 配对记录冷整编墙钟时间、CPU 时间和峰值 RSS。[meta 迁移验收](../plans/optimization.md#meta-迁移验收)

P0-3 已由 `7666e29` 窄修复，S3 在 P7 的受管循环之前从结构上取代它。S7 随 P5 的 MIR 实施。
