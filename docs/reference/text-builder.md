# 文本构建器

`runtime.text_builder` 是一个普通 CCX 模块。要使用它，将 [runtime/text_builder.ccx](../../runtime/text_builder.ccx) 登记到清单，然后在调用模块中写 `import runtime.text_builder as text;`。链接时提供 C ABI 的 `memcpy` 和 `strlen`。Linux 静态程序可以链接仓库的 `runtime.string` 和 `runtime.bytes`，宿主 C 和 macOS 的程序可以使用系统 C 库。

## 缓冲区

用字段名初始化 `struct text::TextBuilder`。固定缓冲区可写 `{.data = bytes, .capacity = sizeof bytes}`，可增长缓冲区可写 `{.limit = limit, .resize = resize}`。省略的字段初始化为零。

- 固定缓冲区将 `data` 设为借用的数组，将 `capacity` 设为数组的字节数。容量不足时追加失败。
- 可增长缓冲区设置 `resize`，按需设置 `limit`，从空指针和零容量开始。构建器持有分配的缓冲区。带 `resize` 的构建器不能借用数组，因为增长和释放都会把已有指针交给回调。`resize` 的参数是旧指针和新容量。旧指针为空时分配，新容量为零时释放。增长时保留原内容，失败时返回空指针并保留原分配。
- 构建器从零开始累计 `size` 个字节。初始化时可设定不可超过的字节数 `limit`，零表示可增长到 `unsigned long` 能表示的最大字节数。固定缓冲区同时受 `capacity` 限制。
- `release()` 释放持有的分配并清除指针、大小和容量，保留回调与限额。借用数组由调用方管理。缓冲区增长或释放后，先前取得的 `data` 指针可能失效。

## 追加和数字转换

| 方法 | 行为 |
| --- | --- |
| `append_bytes(bytes, size)` | 追加指定数量的字节，可含 NUL。大小为零时成功，允许传入空指针。 |
| `append(text)` | 追加以 NUL 结尾的字符串的内容。实参须为非空指针。 |
| `append_unsigned(value)` | 追加 `unsigned long long` 的十进制表示。 |
| `append_signed(value)` | 追加 `long long` 的十进制表示，负数含前导负号。 |
| `append_hex(value, width)` | 追加 `unsigned long long` 的小写十六进制表示，无前缀。最小宽度为 0 到 16，不足时用零补齐。 |

追加方法返回 `bool`。成功时返回 `true`。容量、大小计算、宽度或分配失败时返回 `false`，并保留先前的缓冲区与字节。输入须来自与构建器不同的存储。追加不隐含 NUL，调用方需要 C 字符串时可追加一个零字节。

已有固定目标缓冲区的调用方也可以用 `struct text::TextDigits` 的 `unsigned_decimal`、`signed_decimal`、`hexadecimal` 直接取得以 NUL 结尾的数字串。返回指针引用该结构体内的字节，须在下一次转换前读完，且不能超出结构体寿命。`hexadecimal` 的宽度大于 16 时返回空指针。

## 独立示例

[示例程序](../../tests/modules/text_builder_example.ccx)只链接运行时模块。它向栈上的缓冲区写入 `value=-42, hex=002a`，验证字节并以状态 42 退出。用仓库的编译器构建示例。

```sh
./ccx build tests/modules/text_builder_example.build -o build/text-builder-example
```

示例清单默认生成 RV64 Linux 程序。可加 `--target-file` 选择其他 LP64 托管目标。

Windows x64 暂不支持此模块。模块以 `unsigned long` 声明 `memcpy` 和 `strlen` 的长度类型，该类型在 Windows 的 LLP64 数据布局下只有 32 位，平台的 `size_t` 为 64 位。Windows 支持随 [LLP64 运行时类型](../plans/todo.md) 一起处理。
