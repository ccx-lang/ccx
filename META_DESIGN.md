# CCX 跨层元信息（meta）设计

本文设计贯穿前端、IR、MIR 和产物的元信息结构。

1. **通用容器**：能存放任意数据，经过任意变换之后仍能从多个方向找回，新增种类不需要修改核心代码（第 1 节）。
2. **各层放什么**：初始的种类和各层的读写分工，今后按需扩展（第 2 节）。
3. **归纳现有设计**：栈顶散落的同类信息如何迁入，以及迁移顺序（第 3、4 节）。
4. **公共底座与语义扩展线**：两条线共用存储和文本语法，分别验证各自的数据（第 6 节）。

代码均为示意，审核时的源码行号指 `8af3202`。文中的 P0 至 P7 沿用仓库的阶段编号。[优化计划](OPTIMIZATION_PLAN.md#审核后的实施顺序)

## 0. 安全规则

容器能放任何数据，但每种 meta 都要声明自己的类别，变换时按类别处理。

| 类别 | 含义 | 丢失或出错的后果 | 例子 |
| --- | --- | --- | --- |
| 出处（ORIGIN） | 实体从哪里来 | 诊断、变异、覆盖率和调试信息变差，产物不变 | 源码位置、来源构造、内联链、复制来源 |
| 事实（FACT） | 编译器证明成立，可用于去除冗余运行时检查或补充诊断细节的性质 | 丢失会保留检查或减少诊断细节。错误事实可能移除必要的检查 | 值域、已知位、非空 |
| 提示（HINT） | 不保证成立，只影响取舍 | 只影响性能 | 冷热、分支概率、对齐、剖析计数、已展开次数 |

**语义不放进 meta。** 丢掉后会生成错误代码的信息，必须写成指令或指令上的关键字，例如 `volatile`、陷入和受管下标的边界检查。检验方法是 1.9 节的"丢弃对拍"：剥掉全部 meta 后，程序结果必须不变。

**源码合法性由前端判定。** 编译期接受、拒绝和错误条件都按未优化的 CCX 语义判定。优化档、目标和 meta 事实的有无都不得改变这一判定。事实仅用于证明已有运行时检查冗余和补充已有诊断的细节。语言类型、布局和 ABI 约束由已验证的类型、声明和 IR 指令承载。[语言演进原则](LANGUAGE_PLAN.md#取舍原则)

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

语法是通用的，新增种类不需要改解析器。下例示意 `loop` 节点和挂载：

```
!1 = distinct src.construct {kind: "function", loc: "bench.ccx":38:1}
!2 = distinct src.construct {kind: "foreach", loc: "bench.ccx":41:5, parent: !1}
!3 = distinct src.construct {kind: "heap.subscript", loc: "bench.ccx":42:13, parent: !2}
!4 = distinct loop {heap.views: 0, unrolled: 0, versions: 0}

func @sum(%h: i64, %n: i64) -> i64 !origin(!1) {
entry:
  br head(0, 0)
head(%i: i64, %s: i64) !loop(!4) !origin(!2):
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
  - 值 `%名称`；操作 `op(%名称)` 或 `op(^块:序号)`（块内从零起算）；块 `^标签`；函数或全局 `@符号`；节点 `!N`；
  - 列表 `[...]`；记录 `{名称: 值}`；字节 `x"十六进制"`。
- **挂载与节点的位置：** 挂载写在指令、块头、函数签名或全局定义之后，SSA 结果挂载写在名称与等号之间，参数挂载跟在类型后面。节点在模块级定义，可以带 `distinct`。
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
- **接受与拒绝对拍。** 对同一批源码，在 `-O0` 和 `-O1`、各目标上分别保留或剥离事实。核对前端接受或拒绝的结果和编译期错误条件，并执行有检查的成功和陷入用例。
- **事实核查：** `--check-facts` 把每条事实降成检查指令，事实不成立就陷入，然后跑全部语料，以此定位生成了错误事实的 pass。这也是把 meta 转成 IR 指令的一条通道。

S5 实现 `fact.range(LOW..HIGH)` 和 `fact.guard(true|false)` 的核查。值域可附在整数定义或产生整数的指令上，也包括函数及块参数。`i64` 端点按有符号解释。`i32` 的上界超过有符号上限时，区间同时容纳落在端点内的无符号表示。守卫附在条件分支上，记录实际条件应为真或假。合法声明的真假在启用核查时由程序运行判定。常规编译只使用从已验证指令及控制流证明的事实，文本声明只供输出和显式核查。生成的核查指令沿用原实体的出处并标记为合成指令。[运行时核查](DESIGN.md#ir-优化策略)

在普通 IR 容量不足时，文本事实转成独立的语义检查记录，按函数入口、块参数绑定后、结果定义后或条件分支求值前的顺序执行。该表独立于可剥离的事实挂载，文本 IR 和 Wasm 对象保留其运行时行为。[核心检查语法](DESIGN.md#ir-优化策略)
- **提示扰动：** 随机改写提示的值，程序结果必须不变。

## 2. 各层放什么

初始种类按命名空间组织，今后按需在注册表中增加。

| 命名空间 | 类别 | 写入方 | 主要读取方 | 内容 |
| --- | --- | --- | --- | --- |
| `src.*` | 出处 | 前端 | 变异、覆盖率、诊断、宿主 C、Wasm、跳转表重建 | 构造树，见下文 |
| `ty.*` | 出处 | 前端 | 诊断 | 源码中声明的类型及其有无符号。布局、按值 ABI 和扩展语义由核心 IR 的类型和操作表达 |
| `managed.*` | 事实、提示 | 前端、受管操作降低 | 去除冗余检查、诊断、块布局 | 句柄和 span 的已证实长度、边界检查的失败路径（冷） |
| `fact.*` | 事实 | IR 分析 | 去除冗余检查、诊断 | `range`、`known`（已知为 0 和为 1 的位）、`nonnull` 等用于证明运行时检查冗余的性质 |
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
| IR 优化 | `fact.*`、`loop` 节点、`opt.created.by` | 用已证实的事实消除冗余运行时检查。`loop` 的累计计数限制内联后重跑时的循环变换次数 |
| 跳转表重建（可选） | 把比较链替换成多路分支 | 通过反向查询找到出处属于同一个 `switch` 构造、角色为 `case` 的全部比较 |
| 选指 | 一条 IR 降成多条机器指令时，各条指令的出处都指向原出处 | 类型与扩展由已验证的 IR 操作和选指分析决定 |
| MIR | `mir.*` | 块布局读 `hint.cold` 和 `hint.prob`，循环头对齐读 `loop`。随降低保留的事实只用于运行时检查和诊断 |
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

**判断标准：** 同时满足以下三条才放进 meta。
- 需要跨 pass 或跨层传递；
- 属于某个具体实体；
- 丢掉不影响正确性。

## 4. 迁移顺序

### 4.1 前提

- **记录类型容量。** 容器预计新增约 10 个结构体。审核时 `C_RECORDS = 192`，自举清单的余量为 0（B 组实测）。`8b2290c` 已把上限提到 256。开工前按实际清单核对余量。
- **函数容量。** 审核时 `MAX_FUNCS = 1344`，余量约 40 个。现在函数表按稳定页分配，上限 2048（`713c367`、`f25820d`）。容器接口约需 20 到 30 个函数，已经够用。
- **不需要过渡种子。** 只改编译器内部的数据结构和文本 IR，不改 CCX 语言语法。

### 4.2 步骤

各步可独立审核。S1a 与 P4 的 pass 调度在同一阶段交付，S1b 随后实施。[meta 插入点与依赖](OPTIMIZATION_PLAN.md#meta-插入点与依赖)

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

**S1a、S1b、S2 的纯重构契约。** 每一步分别固定源码、目标包、种子和参数，逐目标对比同档的 `-O0`、`-O1` 迁移前后产物字节，要求逐字节一致，并核对变异点集合和得分不变。新增结构体或函数后，按协作指南用固定宿主种子重新生成宿主 C，用驱动原生套件验证完整模块集合的容量。按 P1 配对记录冷整编墙钟时间、CPU 时间和峰值 RSS。[meta 迁移验收](OPTIMIZATION_PLAN.md#meta-迁移验收)

`src.operation` 记录操作的 `kind`、`loc`、`unsigned` 和可缺省的 `target`、`fallthrough`、`condition`。前两个控制引用指向块，后一个指向指令。`parent` 指向 `src.construct` 构造树。源码路径存为池内字符串编号。前端完成函数降低后才给实体分配锚点并转换引用，类型探测回滚时丢弃暂存的出处。实体移动沿用原锚点，引用目标退役时对应字段变为 `none`。

S2 通过源码 IR 的显式出处输出和 `-O0` 变异使用该结构。S6 把块转发时跨过的 `break` 和 `continue` 记录在对应分支边的 `src.jump.0` 与 `src.jump.1`。线性合并和展开吸收的跳转记录在后继首条不可丢弃指令的 `src.jump.before` 上。遇到内联调用时，该位置延伸到展开后的首条不可丢弃指令。合并后的目标或贯穿引用可指向这条指令。有唯一无参后继的转发块可以迁移引用。失去对应位置的引用变为 `none`。[出处回归](tests/ir_attributes.sh)

变异计划从原始 IR 登记位置和编号。`-O1` 在各批插入守卫后重新推导事实和优化，守卫携带登记时分配的编号。回归对照两档的源位置、变异结果和得分，并验证外层守卫变化后仍能触发内层检查。覆盖率探针在优化前获得位置编号，展开后的复制体写入同一计数项。适合直接选择结果的单一位运算替换保留循环原有的边。固定次数的循环展开后，32 位和 64 位夹具中的多个探针仍使用原位置的同一变异编号。[变异回归](tests/native_test.sh) · [覆盖率夹具](tests/coverage/native_coverage_test.ccx)

S3 把分配、句柄读取、下标、长度和释放保留为核心 IR 操作，选指及宿主 C 输出前再降低为普通访存或运行时调用。外提只复用在循环中保持稳定的所有者。栈槽的非空赋值都来自步长一致的受管分配时，外提使用已证实的常量步长，其余情况从运行时取得实际步长。每次访问检查无符号下标。循环中有可能改变句柄状态的调用时，只有来源能追溯到分配的句柄才可外提，每个访问点也检查快照的句柄代次。外提生成的比较以 `heap.length` 为长度来源，普通循环版本化由此识别已展开的受管检查。合成锚点记录来历，剥离 meta 后仍可按同样规则优化。[受管 IR](DESIGN.md#文本-ir)

S4 将 `loop` 作为独立节点挂在循环头块上。`heap.views`、`unrolled` 和 `versions` 分别记录已成功完成的外提、展开和版本化次数。循环出处沿同一锚点的 `origin` 读取。原地改写和移动保留循环身份，版本化副本引用同一节点。跳过仍有自然回边的转发头时，后继沿用原节点。涉及两个活跃循环身份的转发保留原控制流。回边消失后，旧身份不会转给后续循环。`code`、`origin` 和 `all` 保留循环计数，`none` 可丢弃计数并保留程序语义。输入中的计数只参与预算判定，循环结构、边界证明和容量仍由优化器核对。[循环边界回归](tests/span_loop_versioning.sh)

P0-3 已由 `7666e29` 窄修复，S3 在 P7 的受管循环之前从结构上取代它。S7 随 P5 的 MIR 实施。

MIR 首版在逐函数选指时分配模块内单调递增的机器组锚点。出处降低由 `machine_meta_lower` 完成。它在函数范围表中将机器组锚点关联到来源 IR 锚点和同一源码节点，连续同源的组共享范围。每次复用聚合参数复制序列时，按序列实际包含的规则组分配新锚点。范围只借用原 IR 池的编号，函数布局重试时丢弃。对象视图借用产生这些锚点的 IR 池直到完成编码。事实和提示的降低按后续 MIR pass 所需规则接入。[原生基本块布局](DESIGN.md#原生基本块布局)

S7 的地址映射首版覆盖直接编译源码得到的原生对象、裸码和托管 Linux ELF 可执行文件。前端在优化前登记输入路径、定义函数链接符号和函数内词法构造序号。内联出处沿用被内联函数的键。后端按最终偏移采集有效机器组，侧车摘要绑定实际写出的主产物。清单及链接入口接入实际节放置后再翻译各对象的偏移。文本 IR 的稳定键往返、冷热与对齐提示及剖析读回仍按 S7 后续交付。[侧车格式](DESIGN.md#原生源码地址映射)

## 5. 与 LLVM、MLIR 的对照

| 方面 | LLVM | MLIR | 本设计 |
| --- | --- | --- | --- |
| 位置 | `!dbg`，带 `inlinedAt` 链 | 每个操作必有 Location，可以融合，可以带调用点 | 锚点的 `origin` 指向构造树，带内联调用点。比行列多了一层"构造" |
| 附加数据 | metadata，节点分 uniqued 和 distinct | 属性按方言划分命名空间，分为固有属性和可丢弃属性 | 值节点去重，身份节点独立，按类别给出默认策略 |
| 变换时的维护 | 每种 metadata 在合并、外提等变换中有专门处理 | 可丢弃属性默认随操作保留，变换不保证维护 | 注册表声明每种事件的策略；没有通知的变换按"改写"保守丢弃 |
| 反向查询 | 没有通用机制 | 没有通用机制 | 按需建立的索引，加上 `clone_of` 和稳定键 |

稳定锚点、`clone_of` 和按需建立的反向索引是本设计比两者多出的部分，用来满足"以后可以反向获取"的要求。

## 6. 扩展：公共底座与语义扩展线

语义扩展可复用 S1a 的存储、锚点、注册与文本语法，用于保存操作、类型和固有属性。编译器根据各操作的语义和合法化规则验证与降低。MLIR 的固有属性和可丢弃属性提供了同类的区分。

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
  - 可选的目标实现。
- **类型。** 允许类型带参数，按内容去重。
- **区域。** 需要嵌套控制流的操作可包含区域。
- **合法性驱动的降低：** 每一层声明自己的合法操作集合，降低按模式改写，直到全部合法。这是目标包"合法化规则"的推广。
- **参考实现。** 需要跨目标执行的操作提供标量参考路径，用于回退与执行对拍。
