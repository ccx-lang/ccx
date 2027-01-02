# 名称表

`runtime.name_table` 用以 NUL 结尾的字符串查找借用的对象。将 [runtime/name_table.ccx](../../runtime/name_table.ccx) 登记到构建清单后，用 `import runtime.name_table as names;` 导入。模块需要 C ABI 的 `memset` 和 `strcmp`。Linux 静态程序可以链接仓库的 `runtime.string` 和 `runtime.bytes`。

## 存储

用零初始化的 `struct names::NameEntry` 数组提供固定存储，例如 `struct names::NameTable table = {.entries = entries, .capacity = 4};`。容量用槽数表示，任意槽数均可使用，并可存放同样多的名称。零容量或空存储指针的固定表拒绝插入。调用方须让槽数与实际数组长度一致。固定表即使已满，查找不存在的名称也会在检查完所有槽后返回。

用 `{.resize = resize}` 创建从零容量开始的可增长表。初始化时只设置 `entries` 和 `resize` 其中一种存储来源。若同时设置，扩容和 `release` 会把借来的 `entries` 交给回调释放。回调的类型是 `void *(*)(void *, unsigned long)`。扩容时传入空指针和所需字节数来分配新表。名称表会清零新分配的存储，分配回调无需清零。重建成功后，旧表以大小零交给回调释放。扩容在表占到一半后、插入下一个新名称时发生。

## 方法和寿命

| 方法 | 行为 |
| --- | --- |
| `put(name, value)` | 插入名称和值。同名项更新值，保留先前登记的名称指针。更新不需要空槽或重新分配，即使表已经装满或前一次扩容失败也可成功。成功返回 `true`。名称指针为空、新项没有可用容量、大小计算溢出或分配失败时返回 `false`，原表保持原状。空字符串可以作为名称。 |
| `find(name)` | 可在 `const` 表上查找。找到项时返回借用的 `const struct names::NameEntry *`，找不到名称或名称指针为空时返回空指针。结果只可用到同一张表的下一次 `put` 或 `release` 之前。 |
| `release()` | 释放持有的槽数组，清除表的指针、大小和容量，保留分配回调。借用的槽由调用方管理。 |

名称表借用名称字节。调用方须在名称仍在表中时保留这些字节并保持其内容不变。值统一用 `const void *` 保存调用方提供的地址，查找后转换回原类型。要存编号时，可保存调用方持有的编号对象的地址。项存在时，值本身也可以是空指针。复制一个拥有槽数组的表会共享存储，同一份分配只应有一个负责释放的表。

[扩容用例](../../tests/native/name_table.ccx)先把可增长表填到一半，再插入一个新名称。它保留的是旧项中指向外部对象的值，插入后重新查找各个项。外部对象由调用方保留，其指针可以继续使用。

## 独立示例

[示例程序](../../tests/modules/name_table_example.ccx)在栈上的固定表中用 `size` 查找一个 `int`，成功时返回 42。示例只使用运行时模块。以下清单默认生成 RV64 Linux 程序，可以用 `--target-file` 选择其他 LP64 托管目标。

```sh
./ccx build tests/modules/name_table_example.build -o build/name-table-example
```

## 当前平台范围

Windows x64 暂不支持此模块。模块以 `unsigned long` 声明 `memset` 的长度类型，该类型在 Windows 的 LLP64 数据布局下只有 32 位，平台的 `size_t` 为 64 位。Windows 支持随 [LLP64 运行时类型](../plans/todo.md) 一起处理。
