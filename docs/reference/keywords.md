# 关键字

本文列出 CCX 的关键字和其他有特殊含义的单词。关键字都是保留字，不能用作名称，包括语言还没有使用的。标识符的写法见[语言参考](language.md#源文件与词法)。构建清单、目标描述和文本 IR 各有自己的语法，不在此列。

## 正在使用的关键字

以下 37 个词是语言现有语法的一部分。

| 用途 | 关键字 |
| --- | --- |
| 类型 | `void`、`bool`、`char`、`short`、`int`、`long`、`signed`、`unsigned` |
| 类型定义 | `struct`、`union`、`enum`、`typedef` |
| 限定符与存储类 | `const`、`volatile`、`static`、`extern` |
| 分支 | `if`、`else`、`switch`、`case`、`default` |
| 循环与跳转 | `for`、`foreach`、`while`、`do`、`break`、`continue`、`return`、`goto` |
| 类型查询 | `sizeof`、`alignof`、`offsetof` |
| 常量 | `true`、`false`、`nullptr` |
| 断言与控制流 | `static_assert`、`unreachable` |

其中 `foreach` 是 CCX 增加的，`offsetof` 和 `unreachable` 在 C23 中是 `<stddef.h>` 的宏，其余沿用 C23 的关键字。

编译器目前只对 `bool`、`true`、`false`、`nullptr`、`alignof`、`offsetof`、`static_assert`、`unreachable` 和 `foreach` 在所有位置报 `keyword cannot be used as an identifier`。其余关键字在某些位置用作名称时没有诊断，或在后面使用时才报语法错误，由 [#231](https://github.com/ccx-lang/ccx/issues/231) 统一。

## 尚未使用的关键字

以下 21 个 C23 关键字对应的功能 CCX 还不支持，它们同样是保留字。其中一些以后会加入语言，见[语言演进计划](../plans/language.md)，先保留可以避免那时再改名。

- `alignas`、`auto`、`constexpr`、`double`、`float`、`inline`、`register`、`restrict`、`thread_local`、`typeof`、`typeof_unqual`
- `_Alignas`、`_Atomic`、`_BitInt`、`_Complex`、`_Decimal32`、`_Decimal64`、`_Decimal128`、`_Generic`、`_Imaginary`、`_Thread_local`

编译器目前还把它们当作普通标识符，由 [#231](https://github.com/ccx-lang/ccx/issues/231) 改为报错。在那之前也不要用作名称，含有这些名称的模块输出宿主 C 后可能无法编译。

## 已退役的拼写

使用这些拼写会报错，诊断给出现在的写法。

| 旧拼写 | 现在的写法 |
| --- | --- |
| `_Bool` | `bool` |
| `_Static_assert` | `static_assert` |
| `_Alignof` | `alignof` |
| `_Noreturn` | `#attr[noreturn]` |
| `__builtin_offsetof` | `offsetof` |

## 上下文词

以下单词只在特定位置有特殊含义，其他位置可以用作名称。

| 单词 | 有特殊含义的位置 |
| --- | --- |
| `module`、`import`、`as` | 文件开头的模块声明和导入 |
| `export` | 文件作用域的声明之前 |
| `impl` | 文件作用域的方法块 |
| `heap`、`weak`、`span` | 声明中的类型之前，`weak` 之后须是 `heap` |
| `in` | `foreach` 循环头 |
| `self` | 方法的第一个形参 |
| `span_size`、`span_sub` | 内置操作的调用，同名的可见声明优先 |
| `assert` | 原生测试根模块中的断言语句。这类模块的变量、形参、字段、函数、方法、枚举常量和 `typedef` 不能以它命名 |
| `config`、`attr`、`test`、`mutate` | 紧跟在 `#` 之后，方括号中的选项同样只在那里有含义 |

`nullptr_t` 是普通标识符。文件作用域的函数和对象名不能以 `__ccx_m_` 开头，这个前缀留给方法的链接名。含有方法语法的模块输出宿主 C 时限制更严，任何位置的标识符都不能以它开头。

## 增加关键字

增加关键字会使已有的同名标识符报错，是不兼容改动。新语法优先使用上下文词，放在不会与表达式或声明混淆的位置。增加、退役或改变上述任何一类单词时，同时更新本文。
