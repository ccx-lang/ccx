# 堆对象与只读引用的规则

本文记录维护者在 2026-12-27 和 28 日确定的规则及其依据，供实现者和审核者对照。`nullptr`、`Node{}`、省略 `struct`、返回类型中 `[]` 的位置、`heap` 引用不能用转换去掉 `const`，`T *const`、`weak heap` 形参、`void *` 与联合体的处理，以及推断的做法由主管补充，实现中发现更简单的做法时可以在 Issue 中提出。规则尚未实现，当前行为见[语言参考](../reference/language.md#受管堆与借用)和[受管堆设计](../design/managed-heap.md)。各项的实现思路和验收标准在对应的 Issue 中，两者不一致时先在 Issue 中提问。实现一项后，把规则并入参考和设计文档，并从本文删去该项的「现状」。

| 规则 | Issue |
| --- | --- |
| [借用期间保持分配存活](#借用期间保持分配存活) | [#208](https://github.com/ccx-lang/ccx/issues/208) |
| [声明与成员访问](#声明与成员访问) | [#211](https://github.com/ccx-lang/ccx/issues/211)，`[n]` 字段见 [#212](https://github.com/ccx-lang/ccx/issues/212) |
| [堆引用作形参](#堆引用作形参) | [#216](https://github.com/ccx-lang/ccx/issues/216) |
| [`const` 向下传递](#const-向下传递) | `heap` 字段见 [#216](https://github.com/ccx-lang/ccx/issues/216)，裸指针字段见 [#218](https://github.com/ccx-lang/ccx/issues/218) |

## 语法一览

这里集中列出已确定的写法，细节和依据见后面各节。「来源」为「补充」的由主管提出，实现中发现更简单的做法时可以调整，其余由维护者确定。

**声明**

| 写法 | 含义 | 来源 | Issue |
| --- | --- | --- | --- |
| 局部 `heap Node a;` | 分配一个对象，内容置零 | 维护者 | [#211](https://github.com/ccx-lang/ccx/issues/211) |
| 局部 `heap Node a[n];` | 分配 `n` 个，`n` 可以在运行时才知道 | 维护者 | 现有 |
| 字段 `heap Node next;` | 引用一个，初始为空，可以引用自己的类型 | 维护者 | 现有 |
| 字段 `heap Item items[100];` | 创建外层对象时分配 100 个，不能直接或间接包含自己 | 维护者 | [#212](https://github.com/ccx-lang/ccx/issues/212) |
| 局部或字段 `heap Node a[];` | 引用一组，初始为空，可以引用自己的类型 | 维护者 | [#211](https://github.com/ccx-lang/ccx/issues/211) |
| `heap int n;` | 任何位置都报错，写 `int n;` 或 `heap int n[];` | 维护者 | [#211](https://github.com/ccx-lang/ccx/issues/211)、[#216](https://github.com/ccx-lang/ccx/issues/216) |
| `heap int[] make(int n)` | 返回一组，`[]` 写在类型后 | 补充 | [#211](https://github.com/ccx-lang/ccx/issues/211) |
| `heap Node a` | `heap` 之后可以省略 `struct` | 补充 | [#211](https://github.com/ccx-lang/ccx/issues/211) |

**分配与清空**

| 写法 | 含义 | 来源 | Issue |
| --- | --- | --- | --- |
| `a.childs = Node[n];`、`data = int[n];` | 分配一组，目标须是堆引用 | 维护者 | [#211](https://github.com/ccx-lang/ccx/issues/211) |
| `a.next = Node{};`、`Node{3, nullptr}` | 分配一个，可按字段顺序给初值 | 补充 | [#211](https://github.com/ccx-lang/ccx/issues/211) |
| `heap Point p = {1, 2};` | 声明时分配一个并给初值 | 补充 | [#211](https://github.com/ccx-lang/ccx/issues/211) |
| `a.next = nullptr;`、`return nullptr;` | 清空引用，返回空引用 | 补充 | [#211](https://github.com/ccx-lang/ccx/issues/211) |

**访问**

| 写法 | 含义 | 来源 | Issue |
| --- | --- | --- | --- |
| `a.value`、`a.next.value` | 一个对象用 `.` | 维护者 | [#211](https://github.com/ccx-lang/ccx/issues/211) |
| `list[i].value`、`data[i]` | 一组用 `[i]`，数值直接读写 | 维护者 | 现有 |
| `a->value`、`*a` | 堆引用不支持，裸指针不变 | 维护者 | [#211](https://github.com/ccx-lang/ccx/issues/211) |

**形参与 `const`**

| 写法 | 含义 | 来源 | Issue |
| --- | --- | --- | --- |
| `f(heap Node node)`、`f(heap int data[])` | 引用一个或一组，是否只读由每次调用的实参决定 | 维护者 | [#216](https://github.com/ccx-lang/ccx/issues/216) |
| `f(heap const Node node)` | 函数承诺不修改，返回它或它的下层引用时也只读 | 维护者 | [#216](https://github.com/ccx-lang/ccx/issues/216) |
| `heap const Node b = a;` | 同一个对象的只读引用 | 维护者 | [#216](https://github.com/ccx-lang/ccx/issues/216) |
| `node.next.value = 1`，`node` 只读 | 报错，`const` 向下传递到每一层 `heap` 引用 | 维护者 | [#216](https://github.com/ccx-lang/ccx/issues/216) |
| `p->next->value = 1`，`p` 是 `const T *` | 报错，裸指针字段规则相同 | 维护者 | [#218](https://github.com/ccx-lang/ccx/issues/218) |
| `T *const p` | 与 C 相同，只限制指针变量本身 | 补充 | [#218](https://github.com/ccx-lang/ccx/issues/218) |

## 目标

- 写法接近普通的 C 结构体，不需要显式解引用。
- 同一个记号只有一种含义，尤其是 `const`。
- 不希望对象被修改时，传入只读引用即可，由编译器拦截，不需要阅读被调函数的源码。

## 借用期间保持分配存活

视图、`foreach` 的范围，以及一次表达式中已经定位、之后还要读写的元素，在借用期间持有所在分配的一份临时引用，用完释放。借用期间可以替换原来的句柄，对象推迟到最后一份引用释放时清理。命名的局部所有者已由编译期借用检查保护，不需要临时引用。

**现状。** `head[0].next[0].value = replace(head);` 先定位左侧，再调用函数。`replace` 清空 `head[0].next` 后，赋值写进已释放的内存。

**依据。** 受管堆的意义是不访问已释放的内存。另外两种做法是释放时陷入和写明为未定义行为，前者让能运行的程序终止，后者放弃了这项保证。

## 声明与成员访问

`[n]` 分配一组，`[]` 引用一组，不带方括号的是一个对象。

```c
struct Item { int value; };
struct Node {
    int value;
    heap Node next;             // 引用一个 Node，初始为空
    heap Node childs[];         // 引用一组 Node，初始为空
    heap Item items[100];       // 创建 Node 时自动分配 100 个 Item
    heap int data[4];           // 自动分配 4 个整数
};

heap Node a;                    // 创建一个 Node，内容置零
heap Node nodes[100];           // 创建 100 个
heap Node list[] = Node[n];     // 分配一组，n 可以在运行时才知道

a.value = 3;                    // 一个对象用 .
a.next = Node{};                // 分配一个，存进字段
a.next.value = 5;
a.childs = Node[4];             // 分配一组，存进字段
a.childs[2].value = 7;          // 一组用 [i]
a.data[2] = 5;                  // 数值直接读写
a.childs = nullptr;             // 清空引用

heap int[] make(int n) { return int[n]; }
```

| 写法 | 局部变量 | 结构体字段 |
| --- | --- | --- |
| `heap Node a;` | 分配 1 个 | 引用一个，初始为空 |
| `heap Node a[n];` | 分配 `n` 个 | 创建外层对象时分配 `n` 个，`n` 是常量 |
| `heap Node a[];` | 引用一组，初始为空 | 同左 |
| `heap int a;` | 报错 | 报错 |

- `heap` 不用于单个基础类型，包括形参和返回值。指针、枚举和 `bool` 相同。写普通的 `int a;`，需要一组时写 `heap int a[];` 或 `heap int a[n];`。
- `[n]` 字段不能直接或间接包含自己，否则编译报错并提示改用 `[]`。检查沿用 C 按值嵌套结构体的要求：元素类型在此处须已定义完整，自引用和间接循环都不满足，不需要另外搜索。
- 右边写 `Node[n]` 分配一组，`Node{}` 分配一个，不写 `heap`。花括号中按字段顺序给初值，其余字段与 `Node{}` 相同：内容置零，`[n]` 字段照常分配。局部声明可以写 `heap Point p = {1, 2};`。只能用在目标是堆引用的位置。
- 一个和一组不能互相赋值。堆引用不支持 `->` 和 `*`，裸指针的 `->` 和 `*` 不变。
- `list[i]` 是对象本身，不能当作引用复制或置空。需要一组独立的引用时，用含一个 `heap` 字段的结构体作元素，例如 `struct Link { heap Node to; };` 与 `heap Link links[4];`。
- `heap` 之后和分配写法中可以省略 `struct`。名为 `Node` 的变量存在时，`Node[100]` 仍是取下标。
- 返回值没有名字，`[]` 写在类型后。
- 经空引用访问成员或元素时陷入，能在编译期判定的报错。

**现状。** 局部 `heap struct Node a;` 是空句柄，建一个对象要写 `heap struct Node a[1];` 和 `a[0].value`。一个和一组都写作 `heap T`。`[n]` 不能作字段，字段不能直接分配。受管句柄不接受 `nullptr`，也不能对句柄直接用 `.`。

**依据。**

- 局部 `struct Node a;` 在 C 中创建对象，加上 `heap` 后含义应当相同，只是对象放在堆上。
- 单个的 `heap Node next;` 作字段若自动分配，每个节点都会再分配一个节点，没有尽头，所以是引用。
- 同一个 `heap Node x` 不能既表示一个又表示一组，否则看不出该用 `.` 还是 `[i]`。`[]` 本来就表示数组，不需要新的关键字。
- `[n]` 在局部变量和字段中都表示分配，含义一致。
- 单个数值放到堆上没有用处，访问时要写 `n[0]`，或者让 `n = m` 分不清是复制数值还是改变引用，只会增加复杂度。
- `->` 和 `.` 在 C 中区分指针和对象。堆引用不能做指针运算，也不能转为裸指针，没有需要区分的情况。

## 堆引用作形参

形参 `heap T name` 引用一个对象，`heap T name[]` 引用一组，都不创建对象。`heap int n` 作形参报错，单个数值写 `int n`，一组数值写 `span int n` 或 `heap int n[]`。调用期间函数持有一份引用，对象一直有效。函数读写的是调用方的同一个对象，给形参本身赋值只影响函数内部。

形参不写 `const` 时，函数是通用的，是否只读由每次调用的实参决定：

```c
heap struct Node find(heap struct Node node) { return node.next; }
void clear(heap struct Node node) { node.value = 0; }

heap struct Node a;
heap const struct Node b = a;          // 同一个对象的只读引用

heap struct Node x = find(a);          // 可修改的实参，结果可修改
heap const struct Node y = find(b);    // 只读的实参，结果只读
heap struct Node z = find(b);          // 报错
clear(a);                              // 合法
clear(b);                              // 报错，诊断指出 clear 中修改对象的位置
```

形参写 `const` 时，是函数对所有调用方的承诺，在函数体内检查：

```c
int sum(heap const struct Node node);                                               // 可传可修改或只读的引用
heap const struct Node next(heap const struct Node node) { return node.next; }      // 合法，结果总是只读
heap struct Node leak(heap const struct Node node) { return node.next; }            // 报错：去掉了 const
void bad(heap const struct Node node) { node.value = 0; }                           // 报错：在函数定义处
```

| 形参 | 谁决定不修改 | 在哪里报错 |
| --- | --- | --- |
| 不写 `const` | 调用方，传只读引用即可 | 调用处 |
| 写 `const` | 函数作者 | 函数体内 |

编译器为每个不写 `const` 的形参得出两项结论：

- **是否需要可修改。** 函数经它或它的任何下层引用写入，把它们存进声明为 `heap T` 或 `weak heap T` 的字段，借用为可写的 `span T`，或传给另一个需要可修改的形参。存进字段看字段的声明类型，不看所在对象是否 `const`。按值取出含 `heap` 字段的结构体，存入非 `const` 的对象或返回，也算在内。
- **返回值是否可能来自它。** 返回它或它的任何下层引用。多个形参都可能是来源时，其中任何一个实参只读，结果就只读。

这两项结论的性质：

- 结论与实参无关，所以函数体只分析一次，调用处只查结论。
- 互相调用的函数反复传播到不再变化。结论只会从否变为是，一定结束。
- 结论写进模块接口。接口摘要已是导入方缓存键的一部分，结论变化时调用方重新编译。
- 只读和可修改的引用表示相同，每个函数只生成一份代码，没有运行时开销。

返回新建对象的函数不受实参影响，结果可以修改，前提是新对象没有保存实参的下层引用：

```c
heap struct Node copy_value(heap struct Node node)     // copy_value(b) 合法，结果可修改
{
    heap struct Node r;
    r.value = node.value;
    return r;
}

heap struct Node shallow(heap struct Node node)        // shallow(b) 报错
{
    heap struct Node r;
    r.next = node.next;                                // 存进可修改的字段，需要 node 可修改
    return r;
}
```

`weak heap` 形参同样推断。`span` 形参不做推断，只读引用只能传给 `span const T`。从形参经裸指针字段取得的指针同样计入两项结论：`node.item->value = 1`、把 `node.item` 传给 `T *` 形参，或存进局部指针变量以外的非 `const T *` 位置，都需要 `node` 可修改，对来自 `node` 的局部指针取地址也一样，返回 `node.item` 则结果跟随实参。这一点随裸指针字段的规则在 [#218](https://github.com/ccx-lang/ccx/issues/218) 实现，在那之前裸指针字段沿用 C 的规则。

**现状。** 编译器报 `managed owners cannot be parameters`，只能用 `span` 形参传递。`heap T` 也不能赋给 `heap const T`。

**依据。**

- 查找类函数的返回值来自实参。C17 的 `strchr` 接收 `const char *` 却返回 `char *`，丢失了 `const`，C23 才改为让结果跟随实参。只允许显式 `const` 则要写两份相同的函数。
- D 语言用 [`inout`](https://dlang.org/spec/const3.html#inout) 解决同一问题，让一份函数的返回值跟随实参。这里由编译器推断，不增加关键字。维护者考虑过增加关键字和写两份函数，都没有采用，见 [#217](https://github.com/ccx-lang/ccx/issues/217)。
- 代价是修改函数体可能让传只读实参的调用报错。诊断指出原因，不会静默出错。不希望出现这种情况的导出函数写 `const`。

## `const` 向下传递

`const` 表示从这里往下都只读。经只读路径取得的引用和指针，指向的对象同样只读。

```c
struct Item { struct Item *next; int value; };

void f(const struct Item *p, heap const struct Node node)
{
    p->next->value = 1;                     // 报错
    struct Item *q = p->next;               // 报错
    const struct Item *r = p->next;         // 合法

    node.next.value = 1;                    // 报错
    node.childs[0].childs[1].value = 1;     // 报错
    node.childs[0] = node.childs[1];        // 报错：右边来自同一个对象也不行
    node.data[0] = node.data[1];            // 报错：基础类型相同
    node.next = node.next.next;             // 报错：heap 引用相同
    node.childs = Node[4];                  // 报错：新分配的也不行
    heap struct Node other = node.next;     // 报错：复制引用不能去掉 const
    node = node.next;                       // 合法：形参改为指向下一个节点，仍然只读
}
```

- 能否写入只看左边：左边在只读路径上就报错，与右边的来源无关，也不区分基础类型、结构体和 `heap` 引用。复合赋值、`++` 和 `= nullptr` 相同。左边可写、但类型是不带 `const` 的引用时，右边不能是只读引用：`b` 只读时 `a.next = b.next` 报错。
- `const T *`、`const` 结构体对象、`span const T` 和 `heap const T` 规则相同，裸指针字段（包括指针数组字段）与 `heap` 字段规则相同。
- 复制、返回、传参、弱引用提升和借用都不能去掉 `const`。`foreach` 遍历只读引用时，元素也只读。
- 含可修改指针或引用的结构体从只读路径按值复制、传参或返回时，接收方也必须是 `const`，否则复制出的指针会失去只读限制。
- `T *const p` 与 C 相同，只限制指针变量本身。元素本身是指针的 `T *const *q` 和 `span const IntPtr` 同理，向下传递只发生在经只读路径读取结构体的字段时。
- `heap T` 可以转为 `heap const T`，`T *` 可以转为 `const T *`。多级指针须从内到外各级都加 `const`：`T **` 可以转为 `const T *const *`，不能转为 `const T **`，否则能借它把只读指针存进可修改的位置。
- 裸指针仍可用显式转换 `(struct Item *)p` 去掉 `const`，用于和 C 库配合，在源码中可以搜索到。C 中经 `void *` 中转多级指针和经联合体读写指针也能去掉 `const`，这里不处理。`heap` 引用没有这种转换。
- `const` 限制的是这条路径。同一个对象仍可经其他可修改的引用改变。
- 裸指针形参 `T *` 不做上一节的推断，只读指针不能传给 `T *` 形参。

**现状。** `const` 只管一层，与 C 相同。`p->value = 1` 报 `assignment requires a modifiable lvalue`，而 `p->next->value = 1`、`struct Item *q = p->next;` 和经 `span const struct Node` 修改下层节点都能通过编译。

**依据。**

- 下层节点是这棵树或这条链表的一部分。只保护第一层时，函数声明中的 `const` 不能说明函数是否修改了传入的数据，仍要阅读源码。
- 直接嵌在结构体中的字段和数组已经随外层只读，指针和引用字段采用同样的规则后，`const` 只有一种含义。
- D 语言的 [`const`](https://dlang.org/spec/const3.html) 同样向下传递。

裸指针的规则会让现有代码报错。[#218](https://github.com/ccx-lang/ccx/issues/218) 先统计编译器、运行时、测试和示例中的数量，再决定怎样迁移。
