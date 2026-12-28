# 堆对象与只读引用的规则

本文记录维护者在 2026-12-27 和 28 日确定的规则及其依据，供实现者和审核者对照。`nullptr`、`heap` 引用不能用转换去掉 `const`，以及推断的做法由主管补充，实现中发现更简单的做法时可以在 Issue 中提出。规则尚未实现，当前行为见[语言参考](../reference/language.md#受管堆与借用)和[受管堆设计](../design/managed-heap.md)。各项的实现思路和验收标准在对应的 Issue 中，两者不一致时先在 Issue 中提问。实现一项后，把规则并入参考和设计文档，并从本文删去该项的「现状」。

| 规则 | Issue |
| --- | --- |
| [借用期间保持分配存活](#借用期间保持分配存活) | [#208](https://github.com/ccx-lang/ccx/issues/208) |
| [声明与成员访问](#声明与成员访问) | [#211](https://github.com/ccx-lang/ccx/issues/211)，字段数组见 [#212](https://github.com/ccx-lang/ccx/issues/212) |
| [堆引用作形参](#堆引用作形参) | [#216](https://github.com/ccx-lang/ccx/issues/216) |
| [`const` 向下传递](#const-向下传递) | `heap` 字段见 [#216](https://github.com/ccx-lang/ccx/issues/216)，裸指针字段见 [#218](https://github.com/ccx-lang/ccx/issues/218) |

## 目标

- 写法接近普通的 C 结构体，不需要显式解引用。
- 同一个记号只有一种含义，尤其是 `const`。
- 不希望对象被修改时，传入只读引用即可，由编译器拦截，不需要阅读被调函数的源码。

## 借用期间保持分配存活

视图、`foreach` 的范围，以及一次表达式中已经定位、之后还要读写的元素，在借用期间持有所在分配的一份临时引用，用完释放。借用期间可以替换原来的句柄，对象推迟到最后一份引用释放时清理。命名的局部所有者已由编译期借用检查保护，不需要临时引用。

**现状。** `head[0].next[0].value = replace(head);` 先定位左侧，再调用函数。`replace` 清空 `head[0].next` 后，赋值写进已释放的内存。

**依据。** 受管堆的意义是不访问已释放的内存。另外两种做法是释放时陷入和写明为未定义行为，前者让能运行的程序终止，后者放弃了这项保证。

## 声明与成员访问

代码里的声明创建对象，结构体里的声明只是引用。

```c
struct Node { heap struct Node next; heap struct Node child[4]; heap int data; int value; };

heap struct Node a;         // 创建一个 Node，内容置零，其中的引用为空
heap struct Node b;
heap int items[8];          // 创建 8 个 int

a.value = 3;                // 成员统一用 .
a.next = b;                 // 保存引用
a.next.value = 5;
a.child[2] = b;             // 字段数组是 4 个引用，不分配对象
a.child[2].value = 7;
a.data = items;
a.data[2] = 5;              // 数值直接读写
a.next = nullptr;           // 清空引用
```

- 局部 `heap T a;` 分配一个对象。`heap T a = b;` 取得引用，不分配。`heap T a = nullptr;` 是空引用。`weak heap T` 不分配。
- 字段 `heap struct Node next;` 初始为空。字段 `heap struct Node child[n];` 是 `n` 个引用。
- 局部 `heap struct Node list[8];` 创建 8 个连续的对象，`list[i]` 是对象本身，不能当作引用复制、传参或置空。字段 `child[i]` 是引用，这些都可以。
- 局部 `heap int n;` 分配一个 `int`，用 `n[0]` 读写。
- 数值数组字段写 `heap int data;`，它引用任意长度的数组。字段写成 `heap int data[4];` 报错并提示这种写法。
- `heap` 引用不支持 `->` 和 `*`，裸指针的 `->` 和 `*` 不变。
- 经空引用访问成员或元素时陷入，能在编译期判定的报错。

**现状。** 局部 `heap struct Node a;` 是空句柄，建一个对象要写 `heap struct Node a[1];` 和 `a[0].value`。受管句柄不接受 `nullptr`，也不能对句柄直接用 `.`。

**依据。**

- 局部 `struct Node a;` 在 C 中创建对象，加上 `heap` 后含义应当相同，只是对象放在堆上。
- 字段若自动分配，`Node` 中的 `next` 会让每个节点再分配一个节点，没有尽头，所以字段只能是引用。
- `->` 和 `.` 在 C 中区分指针和对象。`heap` 引用不能做指针运算，也不能转为裸指针，没有需要区分的情况，一种写法就够。
- `heap int data[4];` 作字段若表示 4 个引用，读写数值就要多一次解引用，若表示一个引用，又与 `child[4]` 含义不同，所以不提供。

## 堆引用作形参

形参 `heap T name` 是引用，不创建对象。调用期间函数持有一份引用，对象一直有效。函数读写的是调用方的同一个对象，给形参本身赋值只影响函数内部。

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

- **是否需要可修改。** 函数经它或它的任何下层引用写入，把它们存进可修改的字段或借用为可写的 `span T`，或传给另一个需要可修改的形参。
- **返回值是否可能来自它。** 返回它或它的任何下层引用。多个形参都可能是来源时，其中任何一个实参只读，结果就只读。

这两项结论的性质：

- 结论与实参无关，所以函数体只分析一次，调用处只查结论。
- 互相调用的函数反复传播到不再变化。结论只会从否变为是，一定结束。
- 结论写进模块接口。接口摘要已是导入方缓存键的一部分，结论变化时调用方重新编译，不变时不受影响。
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

`span` 形参不做推断，只读引用只能传给 `span const T`。从形参经裸指针字段取得的指针同样计入两项结论：`node.item->value = 1`、把 `node.item` 存进可修改的位置或传给 `T *` 形参，都需要 `node` 可修改，返回 `node.item` 则结果跟随实参。这一点随裸指针字段的规则在 [#218](https://github.com/ccx-lang/ccx/issues/218) 实现，在那之前裸指针字段沿用 C 的规则。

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
    node.child[0].child[1].value = 1;       // 报错
    heap struct Node other = node.next;     // 报错：复制引用不能去掉 const
    node = node.next;                       // 合法：形参改为指向下一个节点，仍然只读
}
```

- `const T *`、`const` 结构体对象、`span const T` 和 `heap const T` 规则相同，裸指针字段与 `heap` 字段规则相同。
- 复制、返回、传参、弱引用提升和借用都不能去掉 `const`。`foreach` 遍历只读引用时，元素也只读。
- `heap T` 可以转为 `heap const T`，`T *` 可以转为 `const T *`。多级指针须从内到外各级都加 `const`：`T **` 可以转为 `const T *const *`，不能转为 `const T **`，否则能借它把只读指针存进可修改的位置。
- 裸指针仍可用显式转换 `(struct Item *)p` 去掉 `const`，用于和 C 库配合，在源码中可以搜索到。`heap` 引用没有这种转换。
- `const` 限制的是这条路径。同一个对象仍可经其他可修改的引用改变。
- 裸指针形参 `T *` 不做上一节的推断，只读指针不能传给 `T *` 形参。

**现状。** `const` 只管一层，与 C 相同。`p->value = 1` 报 `assignment requires a modifiable lvalue`，而 `p->next->value = 1`、`struct Item *q = p->next;` 和经 `span const struct Node` 修改下层节点都能通过编译。

**依据。**

- 下层节点是这棵树或这条链表的一部分。只保护第一层时，函数声明中的 `const` 不能说明函数是否修改了传入的数据，仍要阅读源码。
- 直接嵌在结构体中的字段和数组已经随外层只读，指针和引用字段采用同样的规则后，`const` 只有一种含义。
- D 语言的 [`const`](https://dlang.org/spec/const3.html) 同样向下传递。

裸指针的规则会让现有代码报错。[#218](https://github.com/ccx-lang/ccx/issues/218) 先统计编译器、运行时、测试和示例中的数量，再决定怎样迁移。
