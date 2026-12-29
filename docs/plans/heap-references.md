# 堆对象与只读引用的规则

本文记录维护者在 2026-12-27 和 28 日确定的规则及其依据，供实现者和审核者对照。`heap` 引用不能用转换去掉 `const`，`T *const`、`weak heap` 形参、`void *` 与联合体的处理，以及推断的做法由主管补充，实现中发现更简单的做法时可以在 Issue 中提出。尚未实现的规则在各节列出与现有行为的差异。当前行为见[语言参考](../reference/language.md#受管堆与借用)和[受管堆设计](../design/managed-heap.md)。各项的实现思路和验收标准在对应的 Issue 中，两者不一致时先在 Issue 中提问。实现一项后，把规则并入参考和设计文档，并从本文删去该项的「现状」。

| 规则 | Issue |
| --- | --- |
| [声明与成员访问](#声明与成员访问) | [#211](https://github.com/ccx-lang/ccx/issues/211)，`[n]` 字段见 [#212](https://github.com/ccx-lang/ccx/issues/212) |
| [堆引用作形参](#堆引用作形参) | [#216](https://github.com/ccx-lang/ccx/issues/216) |
| [`const` 向下传递](#const-向下传递) | `heap` 字段见 [#216](https://github.com/ccx-lang/ccx/issues/216)，裸指针字段见 [#218](https://github.com/ccx-lang/ccx/issues/218) |

## 语法一览

这里集中列出已确定的写法，细节和依据见后面各节。「来源」为「补充」的由主管提出，实现中发现更简单的做法时可以调整，其余由维护者确定。

受管引用的现行规则见[受管堆与借用](../reference/language.md#受管堆与借用)。以下写法待实现。

| 写法 | 含义 | 来源 | Issue |
| --- | --- | --- | --- |
| 字段 `heap Item items[100];` | 创建外层对象时分配 100 个，不能直接或间接包含自己 | 维护者 | [#212](https://github.com/ccx-lang/ccx/issues/212) |

**形参与 `const`**

| 写法 | 含义 | 来源 | Issue |
| --- | --- | --- | --- |
| `p->next->value = 1`，`p` 是 `const T *` | 报错，裸指针字段规则相同 | 维护者 | [#218](https://github.com/ccx-lang/ccx/issues/218) |
| `T *const p` | 与 C 相同，只限制指针变量本身 | 补充 | [#218](https://github.com/ccx-lang/ccx/issues/218) |

## 目标

- 写法接近普通的 C 结构体，不需要显式解引用。
- 同一个记号只有一种含义，尤其是 `const`。
- 不希望对象被修改时，传入只读引用即可，由编译器拦截，不需要阅读被调函数的源码。

## 声明与成员访问

单对象与组的声明、分配和访问见[语言参考](../reference/language.md#受管堆与借用)。定长字段由 [#212](https://github.com/ccx-lang/ccx/issues/212) 实现。

`[n]` 字段在创建外层对象时分配固定长度的组。元素类型在字段处须已定义完整，规则与按值嵌入结构体相同。直接或间接的自包含报错并提示改用 `[]`。初始化外层对象时，未显式指定初值的定长字段仍分配并清零。

**依据。** `[n]` 在局部变量和字段中都表示分配。省略括号声明的单对象字段和写 `[]` 的组字段默认留空，以便递归引用同一类型。

## 堆引用作形参

堆形参及只读推断见[语言参考](../reference/language.md#堆引用形参与只读路径)和[受管堆设计](../design/managed-heap.md#堆形参与只读引用)。按值处理含堆字段的结构体时，推断和 `const` 检查覆盖花括号初始化、接收拥有型返回值和返回局部结构体。左值整体复制继续由所有权规则拒绝。

## `const` 向下传递

受管引用的只读传播见[受管堆设计](../design/managed-heap.md#堆形参与只读引用)。裸指针字段的后续规则由 [#218](https://github.com/ccx-lang/ccx/issues/218) 实现。

经只读结构体路径读取的裸指针字段（包括数组中的指针字段）只能用来读取其目标。只读指针不能传给 `T *` 形参。

从未写 `const` 的堆形参经裸指针字段取得的指针，也计入该形参的两项推断结论。以 `node.item` 为例，写入 `node.item->value`、把 `node.item` 传给 `T *` 形参、把它存入局部指针变量以外的非 `const T *` 位置，或对来自 `node` 的局部指针变量取地址，都要求 `node` 可修改。返回 `node.item` 时结果跟随实参。这些用法随 [#218](https://github.com/ccx-lang/ccx/issues/218) 一起实现。

```c
struct Item { struct Item *next; int value; };
void update(struct Item *item);

void read_next(const struct Item *p)
{
    p->next->value = 1;              // 报错
    struct Item *q = p->next;        // 报错
    const struct Item *r = p->next;  // 合法
    update(r);                      // 报错
}
```

带可修改指针字段的结构体从只读路径按值复制、传参或返回时，接收方须带 `const`。`T *const p` 仍只限制指针变量，`T *const *q` 和 `span const IntPtr` 同理。传播发生在经只读路径读取结构体字段时。

多级指针转换须从内到外各层都加 `const`。`T **` 可以转为 `const T *const *`，不能转为 `const T **`，否则能借它把只读指针存进可修改的位置。裸指针仍可显式转换去掉 `const`，用于和 C 库配合。经 `void *` 中转多级指针或经联合体读写指针的转换沿用 C 的规则。裸指针形参按其声明检查，不做堆形参的推断。

**现状。** `p` 为 `const struct Item *` 时，`p->value = 1` 报错，`p->next->value = 1` 和 `struct Item *q = p->next;` 仍能编译。

裸指针的规则会让现有代码报错。[#218](https://github.com/ccx-lang/ccx/issues/218) 先统计编译器、运行时、测试和示例中的数量，再决定怎样迁移。
