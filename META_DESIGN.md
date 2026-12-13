# CCX 跨层元信息（meta）设计

本文设计贯穿前端、IR、MIR 和产物的元信息结构。

1. **通用容器**：能存放任意数据，经过任意变换之后仍能从多个方向找回，新增种类不需要修改核心代码（第 1 节）。
2. **各层放什么**：初始的种类和各层的读写分工，今后按需扩展（第 2 节）。
3. **归纳现有设计**：栈顶散落的同类信息如何迁入，以及迁移顺序（第 3、4 节）。
4. **公共底座与语义扩展线**：张量扩展引入的语义放在与 meta 平行的另一条线上，两条线共用一个底座；meta 线相应做 5 处扩展（第 6 节）。

代码均为示意，审核时的源码行号指 `8af3202`。文中的 P0 至 P7 沿用仓库的阶段编号。[优化计划](OPTIMIZATION_PLAN.md#审核后的实施顺序)

## 0. 安全规则

容器能放任何数据，但每种 meta 都要声明自己的类别，变换时按类别处理。

| 类别 | 含义 | 丢失或出错的后果 | 例子 |
| --- | --- | --- | --- |
| 出处（ORIGIN） | 实体从哪里来 | 诊断、变异、覆盖率和调试信息变差，产物不变 | 源码位置、来源构造、内联链、复制来源 |
| 事实（FACT） | 编译器保证成立、优化可以依赖的性质 | 丢失只会少做优化；出错会误编译 | 值域、已知位、非空、循环次数上界 |
| 提示（HINT） | 不保证成立，只影响取舍 | 只影响性能 | 冷热、分支概率、对齐、剖析计数、已展开次数 |

**语义不放进 meta。** 丢掉后会生成错误代码的信息，必须写成指令或指令上的关键字，例如 `volatile`、陷入和受管下标的边界检查。检验方法是 1.9 节的"丢弃对拍"：剥掉全部 meta 后，程序结果必须不变。

## 1. 通用容器

### 1.1 要求

- **能放任意数据。** 包括标量、区间、比例、字符串、源码位置、IR 类型、对 IR 实体的引用、对其他 meta 节点的引用、列表、嵌套记录，以及预料不到的不透明字节。
- **能扩展。** 新增种类只需在注册表里加一项。文本 IR 语法、解析器和缓存格式都不用改。
- **能反向获取。** 支持四个方向：
  1. 正向：从实体取它的 meta。
  2. 反向：从 meta 找到带有它的实体，例如某个 `switch` 构造对应的全部比较，或某个循环的全部块。
  3. 向上：从低层找到高层，例如 MIR 指令 → IR 指令 → 源码构造 → 内联调用点，或从复制体找回原件。
  4. 跨编译：从产物地址找回指令和源码构造。上次运行的剖析数据，下次编译时能按稳定键找回。
- **能挺过任意变换。** 不能用数组下标或名称做键。现有的 `source_target` 等字段用的是块号和操作号，压缩或重排之后就失效了。
- **对优化友好。** 没有 meta 的实体几乎零开销，查询要快，输出要确定，能逐字节复现。

### 1.2 四个概念

| 概念 | 作用 |
| --- | --- |
| 锚点（anchor） | 可挂 meta 的实体的稳定身份。在模块内单调分配，永不复用。实体里只存一个 32 位编号，压缩或排序时随结构体一起搬动，meta 自然跟着走 |
| 值（value） | 带类型标签的数据单元，是存放任意数据的基础 |
| 节点（node） | 一组命名字段，分两种。值节点不可变，按内容去重，内容相同就只有一个编号。身份节点（distinct）有独立身份，可以原地更新，用于源码构造、循环这类内容相同也是不同个体的东西 |
| 挂载（attachment） | 锚点上的一条"种类加值"。标量直接内联，复杂数据引用节点 |

### 1.3 数据结构

```c
typedef enum {
    MV_NONE, MV_BOOL, MV_INT, MV_UINT,
    MV_RANGE,   /* a..b */
    MV_RATIO,   /* a:b，用于概率和频率 */
    MV_STRING,  /* a 为字符串编号 */
    MV_LOC,     /* a 为文件名的字符串编号，b 为 行 << 32 | 列 */
    MV_TYPE,    /* IR 类型 */
    MV_ANCHOR,  /* 对实体的弱引用，实体删除后解析失败 */
    MV_NODE,    /* 对节点的引用 */
    MV_LIST,    /* a 为起点，aux 为个数，元素放在 values 池中 */
    MV_BYTES    /* a 为起点，aux 为长度，留给预料不到的数据 */
} MetaTag;

typedef struct {
    uint8_t  tag;
    uint8_t  pad[3];
    uint32_t aux;
    int64_t  a, b;
} MetaValue;                      /* 24 字节 */

typedef struct {
    uint32_t name;                /* 字段名的字符串编号 */
    MetaValue value;
} MetaField;

typedef struct {
    uint32_t kind;                /* 种类编号 */
    uint32_t flags;               /* NODE_DISTINCT 等 */
    uint32_t parent;              /* 身份节点的上一级，0 表示没有 */
    uint32_t first, count;        /* 字段在 fields 池中的区间 */
} MetaNode;

typedef struct {
    uint8_t  entity;              /* 函数、全局、块、操作、定义或 MIR 指令 */
    uint8_t  flags;               /* ANCHOR_SYNTHETIC 表示由优化器生成，ANCHOR_DELETED 表示已删除 */
    uint32_t origin;              /* 出处节点。几乎每个实体都有，单独存放以便快速读取 */
    uint32_t first;               /* 第一条挂载，0 表示没有 */
    uint32_t clone_of;            /* 复制来源的锚点，0 表示原件 */
} AnchorRecord;

typedef struct {
    uint32_t kind;
    uint32_t next;                /* 同一锚点的下一条挂载 */
    MetaValue value;
} MetaAttach;

typedef struct {                  /* 每个模块一份，所有表都可增长 */
    AnchorRecord *anchors;  unsigned anchor_count, anchor_capacity;
    MetaNode     *nodes;    unsigned node_count,   node_capacity;
    MetaField    *fields;   unsigned field_count,  field_capacity;
    MetaValue    *values;   unsigned value_count,  value_capacity;
    MetaAttach   *attach;   unsigned attach_count, attach_capacity;
    unsigned char *bytes;   unsigned byte_count,   byte_capacity;
    StringTable   strings;        /* 路径、名称、字段名和种类名，按内容去重 */
    uint32_t     *node_buckets;   /* 值节点按内容哈希去重，不使用地址 */
} MetaPool;
```

实体一侧只改一处：`Function`、`Global`、`Block`、`Operation` 和 `Definition` 各加一个 `uint32_t anchor`，以后的 MIR 指令也一样。每个带锚点的实体另占一条 20 字节的锚点记录，挂载每条 32 字节。

### 1.4 种类注册表

```c
typedef enum {
    POLICY_KEEP, POLICY_DROP,
    POLICY_WEAKER,     /* 合并时取较弱者，例如值域取并集 */
    POLICY_FIRST,      /* 取其中一个 */
    POLICY_ANCESTOR,   /* 取构造树上的最近公共祖先 */
    POLICY_CUSTOM
} MetaPolicy;

typedef struct {
    const char *name;             /* 带命名空间的文本拼写，如 "fact.range" */
    uint8_t  cls;                 /* ORIGIN、FACT 或 HINT */
    uint8_t  control_dependent;   /* 只在某些路径上成立的事实，移动时丢弃 */
    uint16_t entities;            /* 允许挂在哪些实体上 */
    const MetaFieldSpec *schema;  /* 字段名和标签，用于校验和打印 */
    unsigned schema_count;
    uint8_t  on_clone, on_merge, on_move, on_rewrite, on_lower;
    uint8_t  code_key;            /* 影响产物：进入缓存键，并且必须随文本 IR 往返 */
    MetaMergeFn merge;            /* 策略为 POLICY_CUSTOM 时调用 */
    MetaLowerFn lower;            /* IR 降到 MIR 时的映射，可为空 */
    MetaCheckFn check;            /* 验证器回调，可为空 */
} MetaKind;
```

- **注册表是编译器里的一张静态数据表。** 新增一个种类，就是加一行，加上可选的回调，核心代码不用变。
- **未注册的种类只允许出现在文本 IR 的 `x.` 命名空间中。** 它们按最保守的策略处理：除了搬动，任何变换都会丢弃它们，也不进缓存键。这样既能实验新种类，又能拦住拼写错误。
- **类别决定默认策略，单个种类可以覆盖：**

| 事件 | 出处 | 事实 | 提示 |
| --- | --- | --- | --- |
| 复制（展开、版本化、内联） | 保留，内联时接上调用点 | 保留，因为复制体的每次执行都是原件的执行 | 保留 |
| 合并（CSE、GVN） | 取构造树上的最近公共祖先 | 取较弱者：值域取并集，两边都非空才保留非空 | 取其一 |
| 移动（外提、下沉） | 保留 | 标了 `control_dependent` 的丢弃，其余保留 | 保留 |
| 改写计算方式 | 保留 | 丢弃 | 丢弃 |
| 降低到 MIR | 保留，MIR 锚点的出处指向同一节点 | 按 `lower` 映射，没有映射就丢弃 | 按 `lower` 映射 |
| 删除实体 | 锚点标记为已删除，指向它的弱引用失效 | 同左 | 同左 |

### 1.5 接口

pass 不直接改池，只调用下面的接口。

```c
/* 建立与读写 */
AnchorId meta_anchor(MetaPool *, EntityKind, uint32_t origin);
void     meta_set(MetaPool *, AnchorId, uint32_t kind, MetaValue);
const MetaValue *meta_get(const MetaPool *, AnchorId, uint32_t kind);
uint32_t meta_node(MetaPool *, uint32_t kind, const MetaField *, unsigned count);      /* 值节点，去重 */
uint32_t meta_distinct(MetaPool *, uint32_t kind, uint32_t parent,
                       const MetaField *, unsigned count);                             /* 身份节点 */

/* 变换事件 */
AnchorId meta_clone(MetaPool *, AnchorId from, AnchorId call_site);    /* 返回新锚点 */
void     meta_merge(MetaPool *, AnchorId keep, AnchorId gone);
void     meta_move(MetaPool *, AnchorId);
void     meta_rewrite(MetaPool *, AnchorId);
void     meta_delete(MetaPool *, AnchorId);
void     meta_lower(MetaPool *, AnchorId ir, AnchorId mir);

/* 向上与反向 */
uint32_t meta_origin(const MetaPool *, AnchorId);
uint32_t meta_enclosing(const MetaPool *, uint32_t node, uint32_t construct);   /* 沿构造树向上找 */
AnchorId meta_original(const MetaPool *, AnchorId);                            /* 沿 clone_of 找原件 */
unsigned meta_find(MetaIndex *, uint32_t kind, const MetaValue *match, AnchorId *out, unsigned max);
unsigned meta_users(MetaIndex *, uint32_t node, AnchorId *out, unsigned max);   /* 出处或字段引用该节点的实体 */
int      meta_locate(MetaIndex *, AnchorId, unsigned *block, unsigned *op);     /* 锚点当前所在的位置 */
```

**默认规则：** pass 没有通知的变换，一律按"改写"处理，即丢掉事实和提示，保留出处。忘了调用接口最多少做一些优化，不会误编译。这条规则决定了容器能否长期维护。

### 1.6 四个方向的获取

| 方向 | 机制 | 代价 |
| --- | --- | --- |
| 正向 | 锚点记录的 `origin` 字段，加挂载链表 | 取出处 O(1)。其他种类沿链表查找，通常只有几条 |
| 反向 | `MetaIndex`：按需扫描挂载和实体，建立"种类或节点 → 锚点"和"锚点 → 当前位置"两张表 | 每次建立 O(实体数 + 挂载数)。结构变化后需要重建；P4 以后由分析管理器负责失效 |
| 向上 | 出处节点的 `parent` 链（构造树）、出处中的内联调用点、锚点的 `clone_of`、MIR 锚点的出处 | 沿链行走 |
| 跨编译 | 稳定键由模块路径、函数符号、构造在函数内按源码顺序的序号组成，与优化无关。`--meta-map=FILE` 输出"地址区间 → 锚点 → 稳定键"；剖析数据按稳定键读回，挂成 `prof.*` 提示 | 只在请求时生成 |

反向索引不维护持久的反向指针，变换时就不用同步两处数据。按需重建的代价与一次普通 pass 相当。

### 1.7 文本 IR 语法

语法是通用的，新增种类不需要改解析器。下例中的 `heap.at` 是拟新增的指令，语法也只是示意：

```
!1 = distinct src.construct {kind: "function", loc: "bench.ccx":38:1}
!2 = distinct src.construct {kind: "foreach", loc: "bench.ccx":41:5, parent: !1}
!3 = distinct src.construct {kind: "heap.subscript", loc: "bench.ccx":42:13, parent: !2}
!4 = distinct loop {source: !2, trip.max: 1024, unrolled: 4}

func @sum(%h: ptr, %n: i64) -> i64 !origin(!1) {
entry:
  br head(0, 0)
head(%i: i64, %s: i64) !loop(!4):
  ...
  cbr i32 %c, body, exit !origin(!2) !hint.prob(1023:1)
body:
  %p = heap.at %h, %i !origin(!3)
  %v = load i64 %p !fact.range(0..255)
  ...
}
```

- **值的写法：**
  - 整数；区间 `a..b`；比例 `a:b`；
  - 字符串 `"..."`；位置 `"文件":行:列`；
  - 值或操作 `%名称`；块 `^标签`；函数或全局 `@符号`；节点 `!N`；
  - 列表 `[...]`；记录 `{名称: 值}`；字节 `x"十六进制"`。
- **挂载与节点的位置：** 挂载写在指令、块头或函数签名之后。节点在模块级定义，可以带 `distinct`。
- **编号：** 打印时按节点首次出现的顺序重新编号，输出与池的内部顺序无关。
- **打印级别：** 用 `--ir-meta=none|code|origin|all` 控制。
  - `code` 只打印 `code_key` 种类，用于黄金文件。
  - `-O1` 输出的文本 IR 至少带 `code` 级别，这样读回后再编译，产物不变。
- **引用：** 解析时把名称引用转成锚点。验证结束后，名称不再充当身份。

### 1.8 确定性、缓存与容量

- 所有哈希只基于内容，不基于地址；遍历顺序以锚点编号为准。
- `code_key` 种类要序列化进缓存条目，并参与缓存键。
- 出处默认不影响机器码，所以不进缓存键。变异、覆盖率、宿主 C 的 `#line` 和以后的调试信息需要出处，在这几种模式下出处要进缓存键。
- 跨模块导入内联（#34）读取缓存时，要把序列化的锚点和节点重新映射到当前模块的编号空间。
- 所有表都可增长，没有固定上限。

### 1.9 验证

- **验证器检查：**
  - 种类是否允许挂在该实体上；
  - 字段是否符合 schema，例如值域不能超出位宽；
  - 引用是否有效，构造树是否无环；
  - 没有两个存活实体共用一个锚点。这一条能抓住"复制了结构体却忘了申请新锚点"的错误。
- **往返：** 打印、解析、再打印，结果逐字节相同；从打印出的 IR 编译，产物与原来相同。
- **丢弃对拍：** 在每个 pass 边界随机剥掉事实和提示，程序结果必须与完整编译一致。哪个 pass 把 meta 当成了语义，这项测试就会失败。
- **事实核查：** `--check-facts` 把每条事实降成检查指令，事实不成立就陷入，然后跑全部语料，以此定位生成了错误事实的 pass。这也是把 meta 转成 IR 指令的一条通道。
- **提示扰动：** 随机改写提示的值，程序结果必须不变。

## 2. 各层放什么

初始种类按命名空间组织，今后按需在注册表中增加。

| 命名空间 | 类别 | 写入方 | 主要读取方 | 内容 |
| --- | --- | --- | --- | --- |
| `src.*` | 出处 | 前端 | 变异、覆盖率、诊断、宿主 C、Wasm、跳转表重建 | 构造树，见下文 |
| `ty.*` | 事实 | 前端 | IR 优化、选指 | 源码类型带来的事实：原始宽度和有无符号（由此知道值已零扩展或已符号扩展），记录类型（供 SROA 和按值 ABI 判断） |
| `managed.*` | 事实、提示 | 前端、受管操作降低 | 堆外提、版本化、块布局 | 句柄及其长度来源、span 的基址和长度、边界检查的失败路径（冷） |
| `fact.*` | 事实 | IR 分析 | 后续 IR pass、选指 | `range`、`known`（已知为 0 和为 1 的位）、`nonnull`、`align`、`noalias.scope`、`nooverflow` |
| `loop` | 身份节点，挂在循环头块上 | 循环规整 | 循环 pass、MIR | 来源构造、次数上界或精确次数、已展开次数、是否已版本化、已外提的堆视图数、是否已向量化 |
| `hint.*` | 提示 | 前端、IR、外部输入 | IR、MIR | `prob`、`cold`、`align`、`no.unroll`、`inline`（always 或 never） |
| `opt.*` | 出处 | 各 pass | 调试、变异过滤 | `created.by` 记录由哪个 pass 生成，与锚点的 SYNTHETIC 标志配合使用 |
| `prof.*` | 提示 | 剖析数据，按稳定键读回 | 内联、块布局、展开 | 执行次数、分支权重 |
| `mir.*` | 视种类而定 | 选指、分配 | 后续 MIR pass、产物报告 | 块频率、可重算、循环头对齐的决定 |
| `test.*` | 出处 | 变异、覆盖率 | 测试报告 | 变异点和覆盖计数器编号到锚点的映射 |

`src.*` 构造树的节点种类与字段：

- **构造种类：**
  - 函数、作用域、赋值、调用、下标、字符串、清理调用；
  - `if`、`for`、`while`、`do`、`foreach`、`switch`、`case`、`&&`、`?:`；
  - 堆下标。
- **字段：**
  - 位置和父节点；
  - 源码运算符及其有无符号；
  - 角色：条件、循环体、回边、出口或短路；
  - 相关实体的锚点：`break` 和 `continue` 的目标、条件指令、贯穿块。

各层的读写分工：

| 层 | 写入 | 读取 |
| --- | --- | --- |
| 前端 | `src.*` 构造树和出处、`ty.*`、`managed.*` | — |
| 受管操作降低 | 新指令标 SYNTHETIC，出处指向原构造；失败路径标 `managed.check` 和 `hint.cold` | 构造树 |
| IR 优化 | `fact.*`、`loop` 节点、`opt.created.by` | 前端写入的事实。`loop` 上的累计计数让循环变换幂等：内联后重跑流水线时，上限仍按循环累计，不会翻倍 |
| 跳转表重建（可选） | 把比较链替换成多路分支 | 通过反向查询找到出处属于同一个 `switch` 构造、角色为 `case` 的全部比较 |
| 选指 | 把 `ty.*` 和 `fact.*` 映射成 MIR 的已扩展属性；一条 IR 降成多条 MI 时，各条 MI 的出处都指向原出处 | 全部 |
| MIR | `mir.*` | 块布局读 `hint.cold` 和 `hint.prob`，循环头对齐读 `loop`，删除多余的 `sxtw` 读 `fact.known` |
| Wasm | — | 构造树中的循环和 `if`，作为 Stackifier 摆放 `loop` 和 `block` 的提示 |
| 宿主 C 投影 | — | 根据出处生成 `#line` |
| 变异、覆盖率 | `test.*` | 只为非 SYNTHETIC 的出处生成变异点；复制体通过 `clone_of` 回到同一个变异点 |
| 产物 | `--meta-map` 的输出 | 出处、稳定键 |

把 meta 转成 IR 指令或语法，有三条通道：

1. 所有 meta 都能用 1.7 节的通用语法写进文本 IR。
2. 信息在哪一层变成语义，就在哪一层写成指令或关键字。例如受管下标写成 `heap.at`，不再靠标记识别。
3. 测试时，事实可以降成检查指令（`--check-facts`）。

## 3. 现有零散设计的归纳

栈顶已有多处同类信息，各自用不同方式存放。

| # | 现有设计 | 位置 | 问题 | 归入 |
| ---: | --- | --- | --- | --- |
| 1 | `source_operation`，共 18 个取值 | `src/types.ccx:213`，枚举在 `:512-517`；前端写入，`mutate.ccx` 和 `optimize.ccx` 读取 | 见表后说明 1 | 出处部分归入 `src.*` 的构造和运算符字段；受管识别改为语义指令（如 `heap.at`）；`HEAP_BOUND` 和清零改为锚点 SYNTHETIC 加 `opt.created.by` |
| 2 | `source_unsigned` | `types.ccx:216` | 只为变异保存运算符的有无符号 | `src.*` 的运算符字段 |
| 3 | `source_target`、`source_fallthrough`（块号），`source_condition`（操作号） | `types.ccx:218,220`；`mutate.ccx:379,401,848,915-964` 用 `fn->block[idx - 1]` 读取 | 见表后说明 2 | 构造节点中的锚点字段（`MV_ANCHOR`）。这样以后变异和覆盖率可以在 `-O1` 下运行 |
| 4 | `Operation.size` 兼作堆下标的元素步长 | `types.ccx:211` | 同一字段的含义随标记变化 | 作为 `heap.at` 指令的操作数 |
| 5 | `Location loc` | `Value`、`Operation`、`Definition`、`Block`、`Function`、`Global` 等十余个结构体；路径是借用指针（`location.ccx:4`） | 见表后说明 3 | 改为锚点的 `origin`，路径改为字符串编号。`Value.loc` 只保留给解析诊断，到 P4 索引化 IR 时去掉 |
| 6 | 值域和守卫事实 | `optimize.ccx:695-708`（`IntegerRange`、`ValueFact`），`:3049`（`GuardBranches`） | 每个 pass 算完就丢，后面的 pass 和后端都拿不到 | 需要跨 pass 或跨层传递时写成 `fact.range`、`fact.known`；只在 pass 内使用的仍留在 pass 内 |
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
2. **块号和操作号挺不过优化。** 这几个字段存的是下标，`optimize.ccx` 从不重映射它们。`ccx test` 不允许 `-O1` 与 `--mutate` 或覆盖率同时使用（`cli.ccx:164`），下标挺不过优化应该是原因之一（推断）。
3. **`Location` 占用多、寿命短、不进文本 IR：**
   - 每个操作数都带一份位置。一个 `Operation` 里有 32 个实参，两条边又各有 32 个实参。
   - 路径的寿命依赖源码缓冲区。
   - 文本 IR 不输出位置，只有宿主 C 输出 `#line`（`ir_write.ccx:445-450`）。

不放进 meta 的现有设计：

| 现有设计 | 位置 | 理由 | 去向 |
| --- | --- | --- | --- |
| `volatile_access`、`arg_narrow`、`Byval`、`return_layout`、`no_return`、`internal`、`link_untyped` | `types.ccx` | 属于语义或 ABI，丢了会出错。`volatile` 已经是文本 IR 的关键字（`ir_write.ccx:218`），这是正确的做法 | 保持为指令或声明的语法 |
| `frame_size`、`stack_adjust_end`、`scratch_save_end`、`scratch_offset`、`abi_shape` | `types.ccx:264-265` | 后端的输出（如 Win64 展开信息），写对象时必须用到，不能丢弃 | P5 移入 MIR 的函数记录 |
| 后端规划表：`LiveInterval`、`CompareBranch`、`BinaryFusion`、`ConditionalJump`、`VectorSum`、`LoopConstant`、`FrameSlots`、`CallLayouts` | `code.ccx` | 单个 pass 内的中间结果 | 留在 pass 内，P5 以后成为 MIR pass 的局部数据。它们需要的上层信息（冷热、循环、扩展事实）改为从 meta 读取 |
| 目标包的 `opt.*` 区块 | 目标描述 | 属于目标配置，不属于某个实体 | 留在目标包 |
| `--stats` 的 pass 统计 | #44 | 属于测量数据 | 保持现状 |

**判断标准：** 同时满足以下三条才放进 meta。
- 需要跨 pass 或跨层传递；
- 属于某个具体实体；
- 丢掉不影响正确性。

## 4. 迁移顺序

### 4.1 前提

- **记录类型容量。** 容器要新增约 10 个结构体。审核时 `C_RECORDS = 192`，在自举清单上的余量为 0（B 组实测）。`8b2290c` 已把上限提到 256，S1、S2 够用，开工前核对实际用量。张量扩展会继续增加结构体，记录表最迟在张量线 M0 改为真正可增长。
- **函数容量。** 审核时 `MAX_FUNCS = 1344`，余量约 40 个。现在函数表按稳定页分配，上限 2048（`713c367`、`f25820d`）。容器接口约需 20 到 30 个函数，已经够用。
- **不需要过渡种子。** 只改编译器内部的数据结构和文本 IR，不改 CCX 语言语法。

### 4.2 步骤

各步可独立审核。S1a 与 P4 的 pass 调度在同一阶段交付，S1b 随后实施。[meta 插入点与依赖](OPTIMIZATION_PLAN.md#meta-插入点与依赖)

| 步 | 内容 | 验收 |
| --- | --- | --- |
| S1 容器（拆成 S1a 公共底座和 S1b meta 线，见 6.5 节） | `MetaPool`、锚点、注册表、通用文本语法、验证器、按需建立的反向索引；暂不产生任何 meta | 所有产物逐字节不变；不带 meta 的文本 IR 不变；语法和验证器有正反例 |
| S2 出处 | 前端建立构造树，为实体设置出处。用出处取代 `source_operation` 中的出处取值，以及 `source_unsigned`、`source_target`、`source_fallthrough`、`source_condition`；`mutate.ccx` 改走接口；路径改为字符串编号 | `-O0` 和 `-O1` 产物逐字节不变；变异点和变异得分与迁移前完全一致 |
| S3 受管语义 | 堆句柄、下标、释放改为语义指令，`size` 不再兼作步长；用语义指令取代 `heap_origin`（`7666e29` 的窄修复）；用 SYNTHETIC 取代 `HEAP_BOUND` 和清零 | `7666e29` 的伪变异回归保持通过；受管回归覆盖三个 Linux 目标；文本 IR 往返后再优化，结果相同 |
| S4 循环节点 | 加入 `loop` 节点和累计计数，上限从按函数（`081587d` 已在初轮与内联后重跑间共享）改为按循环计算，并推广到堆视图外提和展开上限 | 内联前后同一循环的变换次数相同；#36 的副本数与文档一致 |
| S5 事实 | 值域和守卫事实写成 `fact.*`；加入 `--check-facts`；丢弃对拍进入门禁 | 事实核查在全部语料上通过；丢弃对拍结果一致 |
| S6 `-O1` 下的测试 | 变异和覆盖率可以在 `-O1` 下运行，复制体通过 `clone_of` 归到同一个变异点 | 同一源码在 `-O0` 和 `-O1` 下得到相同的变异点集合；得分差异逐项解释 |
| S7 MIR 与产物 | 随 P5 实现 `meta_lower`，块布局和对齐读取提示，加入 `--meta-map` 和剖析数据读回 | MIR 迁移本身逐字节一致；地址映射能把基准的热点指令对应回源码行 |

S1 和 S2 是纯重构。P0-3 已由 `7666e29` 窄修复，S3 在 P7 的受管循环之前从结构上取代它。S7 随 P5 的 MIR 实施。[meta 迁移验收](OPTIMIZATION_PLAN.md#meta-迁移验收)

## 5. 与 LLVM、MLIR 的对照

| 方面 | LLVM | MLIR | 本设计 |
| --- | --- | --- | --- |
| 位置 | `!dbg`，带 `inlinedAt` 链 | 每个操作必有 Location，可以融合，可以带调用点 | 锚点的 `origin` 指向构造树，带内联调用点。比行列多了一层"构造" |
| 附加数据 | metadata，节点分 uniqued 和 distinct | 属性按方言划分命名空间，分为固有属性和可丢弃属性 | 值节点去重，身份节点独立，按类别给出默认策略 |
| 变换时的维护 | 每种 metadata 在合并、外提等变换中有专门处理 | 可丢弃属性默认随操作保留，变换不保证维护 | 注册表声明每种事件的策略；没有通知的变换按"改写"保守丢弃 |
| 反向查询 | 没有通用机制 | 没有通用机制 | 按需建立的索引，加上 `clone_of` 和稳定键 |

稳定锚点、`clone_of` 和按需建立的反向索引是本设计比两者多出的部分，用来满足"以后可以反向获取"的要求。

## 6. 扩展：公共底座与语义扩展线

张量扩展（[TENSOR_GPU_DESIGN.md](TENSOR_GPU_DESIGN.md)）带来了张量类型、张量运算、内核、启动计划，以及内存与调用操作。这些都是语义，按第 0 节的规则不能放进 meta。因此要在 meta 之外再建一条同类的线，即语义扩展线，相当于 MLIR 的方言。两条线共用一个公共底座。MLIR 中固有属性与可丢弃属性的区分，正好对应语义扩展线与 meta 线。

### 6.1 三层结构

```
                    公共底座
  值模型（1.3 节的 MetaValue）、去重节点与身份节点、字符串表、锚点、
  注册机制、通用文本语法、序列化、验证框架、按需建立的反向索引
              ┌──────────┴──────────┐
         语义扩展线                  meta 线
   操作、类型、固有属性、区域        出处、事实、提示（第 0 至 2 节）
```

### 6.2 两条线的规则

两条线共用存储和语法机制，但规则相反：

| | 语义扩展线 | meta 线 |
| --- | --- | --- |
| 能否丢弃 | 不能 | 能 |
| 未注册的种类 | 报错 | 在 `x.` 命名空间内按保守策略处理 |
| 降低义务 | 离开一层之前，必须全部降成下一层的合法操作；剩下的操作报错，并按出处指出位置 | 没有义务，按策略保留、映射或丢弃 |
| 验证 | 由操作定义的验证器检查，必须通过 | 按种类的字段定义校验 |
| 缓存键 | 总是参与 | 只有 `code_key` 种类参与 |
| 文本语法 | 操作名、操作数、`{固有属性}`、类型 | 挂载写成 `!kind(值)` |
| 谁能创建 | 前端和降低 pass | 任何 pass |

### 6.3 语义扩展线的注册内容

- **操作：** 每个操作要注册以下内容：
  - 名称；
  - 操作数和结果的类型约束；
  - 固有属性的字段定义（属性值复用 `MetaValue`）；
  - 区域个数；
  - 特性：是否纯、副作用、是否为终结操作、是否可交换；
  - 验证器；
  - 常量折叠；
  - 标量参考实现；
  - 各目标层的降低规则；
  - 可选的 SIMD 实现和设备实现。
- **类型：** 带参数，按内容去重。包括 f16、bf16、f32、i8、i16、向量、`tensor<形状 × 元素>`、`buffer<形状 × 元素, 内存空间>` 和令牌。
- **区域：** 融合组和内核需要在操作内嵌套块。
- **合法性驱动的降低：** 每一层声明自己的合法操作集合，降低按模式改写，直到全部合法。这是目标包"合法化规则"的推广。
- **硬规则：** 每个操作都必须提供标量参考实现。它既是设备不可用时的最后一级回退，也是对拍的参照。SIMD 实现和设备实现都是可选的性能变体。

### 6.4 meta 线需要的 5 处扩展

1. **实体种类改为注册制（修改 1.3 节）。** `AnchorRecord.entity` 原来是固定枚举，只有函数、块、操作等几种。张量操作、融合组、内核、启动步骤、缓冲和设备变体都要能挂 meta，因此实体种类和 meta 种类一样，改为在注册表中登记。
2. **出处允许是集合（修改 1.4、1.5 节）。** 融合是多对一，降到 CPU 循环是一对多。原来的 `meta_lower(ir, mir)` 只支持一对一，合并时出处取最近公共祖先，会丢掉被融合的各个来源。改为 `meta_lower(from[], n, to[], m)`，融合时出处取并集，并新增策略 `POLICY_UNION`。
3. **随产物发布（修改 1.6、1.8 节）。** 原来只有可选的 `--meta-map` 文件。运行时的陷入诊断和剖析需要出处表随产物一起发布，因此给种类加 `emit` 标志，按确定的格式写进只读数据，供分派桩和设备错误报告使用。
4. **运行时回流（修改第 2 节的 `prof.*`）。** 运行时按稳定键记录内核耗时和实际选中的设备，下次编译时读回，挂成 `prof.*` 提示。融合内核的稳定键，取成员稳定键排序后的集合，再加上融合方案的哈希。
5. **提交边界（新增）。** 调度提示 `sched.*`（分块大小、放置、布局偏好）和设备偏好 `hint.device` 只在提交之前的层有效。提交 pass 把它们写成语义线上的操作，例如 `mem.alloc`、`mem.copy`、`dev.launch`、`dev.wait`。验证器检查提交之后不再出现 `sched.*`。"把 meta 转成 IR 指令"由此成为正式机制，是第 2 节所列三条通道之外的第四条。

张量值上的事实（例如元素非负，可以据此消去 `relu`）只需要按类型提供校验回调，值模型本身不用改。

### 6.5 对迁移顺序的影响

- **S1 拆成两步。** S1a 先建公共底座，这是纯重构，产物不变；S1b 再在底座上建 meta 线。
- **语义扩展线第一版提前。** 第一版包括操作、类型、固有属性的注册和文本语法，在 S1a 之后就可以开始。张量 M2 直接使用这一版，区域支持随融合和内核的需要再加入。
- **容量检查。** S1、S2 开工前核对现有 256 项记录容量的余量。记录表最迟在张量 M0 支持超过当前上限。[自举容量统计](OPTIMIZATION_PLAN.md#自举容量统计)
