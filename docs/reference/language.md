# CCX 语言参考

CCX 以 C 的声明、类型、表达式和语句为基础，加入模块、结构体方法和目标配置。本文描述当前编译器接受的模块源码。CCX 不编译 C 源码，C 编译器生成的对象可按[与 C 对象链接](#与-c-对象链接)的约定与 CCX 产物链接。项目按自身源码与运行时的需求实现语言特性，未以完整 C99 或 C11 为验收目标。编译流程和运行时见 [docs/design/compiler.md](../design/compiler.md)。

## 目录

- [命令行版本与目标查找](#命令行版本与目标查找)
- [第一个模块程序](#第一个模块程序)
  - [单个模块文件](#单个模块文件)
- [源文件与词法](#源文件与词法)
- [模块与名称](#模块与名称)
  - [私有定义的引用检查](#私有定义的引用检查)
  - [目标配置](#目标配置)
- [类型、声明与初始化](#类型声明与初始化)
- [函数与结构体方法](#函数与结构体方法)
  - [`impl` 块](#impl-块)
  - [结构体内声明与 `Tag::name`](#结构体内声明与-tagname)
  - [受管堆与借用](#受管堆与借用)
- [表达式与语句](#表达式与语句)
- [与 C 对象链接](#与-c-对象链接)
  - [裸机构建](#裸机构建)
  - [WebAssembly](#webassembly)
- [原生单元测试](#原生单元测试)
  - [IR 变异测试](#ir-变异测试)

## 命令行版本与目标查找

`ccx --version` 输出一行版本号并以状态 0 退出，后续参数不参与解析。
`ccx --help` 在标准输出列出所有命令形式的用法并以状态 0 退出，后续参数也不参与解析。

按目标 ID 编译时，发布包或安装目录中的编译器先使用自带的目标描述：编译器的实际路径为
`DIR/bin/ccx` 且存在 `DIR/BUILDINFO` 时，读取 `DIR/lib/ccx/targets/ID.target`。
其他位置的编译器，例如仓库中的 `./ccx` 和自举各代编译器，以及包内缺少该文件时，查找当前目录下的
`targets/ID.target`。通过符号链接启动编译器时，按实际可执行文件的位置判断。
`--target-file=FILE` 和构建清单中的 `target` 继续使用显式路径。

## 第一个模块程序

在仓库根目录执行 `make` 构建宿主版。创建以下三个文件。

`counter.ccx`

```c
module example.counter;

export struct Counter {
    int value;
};

impl Counter {
    void add(int delta) {
        self->value += delta;
    }

    int get(void) const {
        return self->value;
    }
}
```

`main.ccx`

```c
module example.main;
import example.counter as counter;

struct Meter {
    struct counter::Counter counter;
};

int main(void) {
    struct Meter meter = {{0}};
    meter.counter.add(42);
    const struct counter::Counter *view = &meter.counter;
    return view->get() == 42 ? 0 : 1;
}
```

`example.build`

```text
target targets/riscv64-linux-lp64.target
module example.counter counter.ccx
module example.main main.ccx
entry example.main
output build/example
```

```sh
./ccx build example.build
qemu-riscv64 build/example
```

在 RV64 Linux 上可直接运行 `build/example`。在 Apple Silicon macOS 上可用以下命令生成并运行原生版本。两种程序成功时都返回 0。

```sh
./ccx build example.build --target-file=targets/aarch64-macos-lp64.target -o build/example-macos
build/example-macos
```

### 单个模块文件

只导入 `target.layout` 或 `target.linux` 的模块可以不写清单，直接交给 `ccx` 编译。

`hello.ccx`

```c
module example.hello;

int main(void) {
    return 0;
}
```

```sh
./ccx --emit=exe hello.ccx -o build/hello
qemu-riscv64 build/hello
```

省略 `--input=module|ir|obj` 时，`ccx` 按第一个输入的扩展名推断格式。`.ccx` 按模块编译，`.o` 和 `.obj` 按对象文件处理，`.c` 报错，其他文件名按文本 IR 读取。使用其他文件名的模块须加 `--input=module`。支持 `--emit=ir|obj|exe|bin`，省略时默认生成对象文件。编译模块时可用 `--target=ID` 或 `--target-file=FILE` 选择目标，两个选项都省略时使用 `riscv64-linux-lp64`。文本 IR 使用其中声明的目标，链接对象时须指定 `--emit=exe` 和目标选项。

支持 `-O1` 以及对应目标的裸机和 WebAssembly 选项。`--coverage-map=FILE` 用于生成带覆盖率插桩的宿主可执行文件。该模块是程序入口，未被 `main`、其他定义或 `--wasm-export` 引用的私有定义同样报错。WebAssembly 没有程序入口，与清单构建相同，`main` 是保留模块限定名的普通私有函数，和其他私有函数一样须被其他定义或 `--wasm-export` 引用。例如只导出调用 `main` 的函数即可；宿主需要直接调用 `main` 时，用限定名导出它，例如 `--wasm-export=run=example.hello::main`。生成 Wasm 对象或 IR 时也可给出 `--wasm-export`，它只把点名的私有函数标记为引用根，链接时仍须指定导出项。导入其他源码模块时报错，程序由多个模块组成时改用清单和 `ccx build`。

## 源文件与词法

- 模块源码约定使用 `.ccx`。单个模块可以直接交给 `ccx` 编译，多个模块由清单登记，再交给 `ccx build`。未指定模式的 `.c` 输入、`--input=c` 和清单的 `source` 指令会报错，C 源码由 C 编译器编译后以对象链接。
- 标识符以 ASCII 字母或下划线开头，后续可以包含数字，区分大小写。[关键字](keywords.md)不能用作标识符。空白分隔记号。非 ASCII 字符，以及既不属于空白也不能组成记号的 ASCII 字符，只能出现在注释和字面量中。行注释用 `//`，块注释用 `/* ... */`，块注释不嵌套。源码中的 `#` 引入指令，在构建清单中的行首 `#` 表示注释。
- 整数字面量支持十进制、前导 `0` 的八进制，以及 `0x` 或 `0X` 开头的十六进制。可用 `u`、`l`、`ll` 及大写形式指定无符号或长整型，例如 `42U`、`0xffUL` 和 `1LL`。负号是一元运算符。
- 字符字面量表示一个字节，表达式类型为 `int`。字符串由字节和末尾零字节构成，相邻的字符串字面量会拼接。支持 `\a`、`\b`、`\f`、`\n`、`\r`、`\t`、`\v`、`\\`、`\'`、`\"`、`\?`，以及最多三位的八进制和 `\x` 十六进制转义。数字转义须在一个字节范围内。
- 源码不接受 `#include`、`#define`、`#if` 等 C 预处理指令。公共声明用模块共享，整型编译期常量用枚举表达，目标差异用 `#config` 选择导入。
- 诊断详情用 `\n` 和 `\t` 显示换行和制表符，用 `\xNN` 显示其余 ASCII 控制字节、DEL 和非法 UTF-8 字节，用 `\uNNNN` 显示 C1 及双向控制字符，其余字符和原有反斜杠照原样显示。

## 模块与名称

下文的语法片段用引号标记字面记号，`[ X ]` 表示可选，`{ X }` 表示重复，`|` 表示选择。

```ebnf
module-file         = "module" module-name ";" { module-import } { file-item } ;
module-name         = identifier { "." identifier } ;
module-import       = [ configuration ] "import" module-name "as" identifier ";" ;
file-item           = [ function-attributes ] [ "export" ] declaration-or-definition
                    | impl-block
                    | static-assertion ;
function-attributes = "#" "attr" "[" [ function-attribute { "," function-attribute } [ "," ] ] "]" ;
function-attribute  = "noreturn" ;
qualified-name      = identifier [ "::" identifier ] ;
```

模块名由点分段，须与清单中登记的名称一致。每个模块源码文件声明一个模块，清单可用 `module-part` 把一个模块分成几个文件。导入位于所有文件作用域声明之前。启用的导入别名在本模块内须唯一，依赖图不能有环。构建从 `entry` 与 `link` 指定的根选择可达模块，两项均省略时以清单中登记的模块为根。

模块内仍按 C 的词法作用域查找当前模块的声明。普通顶层名称在模块内可见。文件作用域的 `export` 公开类型、枚举常量、函数和对象。导入方写 `alias::name`，有 tag 的类型还需要相应的类型关键字，例如 `struct counter::Counter` 或 `enum options::Mode`。公开具名结构体的定义，或公开指向本模块已完整定义结构体的 `typedef`，会公开其布局。布局公开后，按值包含的字段类型及数组元素类型也一并公开，包括匿名结构体和未导出的结构体，因此导入方可以访问嵌套字段，可以复制外层对象，也可以用 `{0}` 将其初始化为零。导入方仍不能用 tag 命名未导出的结构体，经指针字段引用的结构体也不随之公开。只公开前置声明可向导入方提供不透明类型，导入方可保存或传递指针。

清单每行一个指令。路径相对于运行 `ccx build` 的工作目录。

| 指令 | 用途 |
| --- | --- |
| `target 路径` | 指定目标描述文件。可用 `--target-file=FILE` 覆盖。 |
| `output 路径` | 指定默认产物位置。可用 `-o OUTPUT` 覆盖。 |
| `module 模块名 路径` | 登记模块源码。 |
| `module-part 模块名 路径` | 过渡指令。把文件接在已登记模块的源码之后，如同一个文件编译。可以重复登记，按清单顺序拼接。 |
| `entry 模块名` | 为可执行程序选择提供 `main` 的模块。 |
| `link 模块名` | 将模块纳入构建，即使入口模块没有导入它。常用于纳入 C ABI 的实现。 |
| `test 模块名` | 将独立模块登记为测试根。 |
| `test-source 模块名 路径` | 为已登记的模块指定一个可访问其私有声明的测试文件。 |
| `import-library 路径` | 在目标默认库之外，为可执行构建或测试运行链接添加库导入清单。可以重复登记。 |

`module-part` 供把超长的模块源码按职能拆成几个文件。模块源码之后按清单顺序接上各分片，整体与拼接成的单个文件相同：私有名称、`typedef`、结构体和 `impl` 在分片之间可见，先声明后使用按拼接顺序判定，生成的产物逐字节相同。分片以同名的 `module` 声明开头，不写导入，使用模块源码中的导入。同一文件只能登记一次。诊断按分片自己的路径和行号报告。模块的 `test-source` 文件在全部分片之后解析。这条指令以后会收紧，或由语言层面的多文件模块取代。

产物路径以及 `--stats`、`--coverage-map` 的输出不能与清单、目标描述、库导入清单、登记的源码或彼此相同。构建在写出任何文件前检查这些路径。`--stats=FILE` 的 `capacity <name> <used> <limit>` 行给出源码分析结束时各表的用量和上限。[输出写入与路径检查](../design/compiler.md#零依赖与自举)

单文件和对象链接使用 `--import-library=FILE` 添加相同格式的导入清单。模块构建及测试通过 `import-library` 登记路径。目标默认清单的路径相对于 `.target`，显式选择的清单路径相对于工作目录。生成对象时可保留尚未解析的外部符号，只在最终链接时读取库符号。[库导入格式](../design/compiler.md#平台库导入清单)

### 私有定义的引用检查

CCX 模块中的私有函数、方法和对象必须从本次构建的根可达。根包括导出定义、C ABI 定义、选中的入口函数和显式点名的输出符号。检查沿调用、取地址、初始化器和 `sizeof` 等源码引用查找定义。对象声明符与方法签名中的引用各自归属对应的定义。文件作用域的类型声明和静态断言也可通过 `sizeof` 引用对象。编译器按源码名称和位置列出所有不可达的定义，包括只互相引用的一组定义。

`#test` 函数和测试文件的文件作用域类型声明可引用测试辅助定义。测试文件对被测模块私有定义的引用只用于测试，生产定义仍须从生产根可达。有私有 `main` 的模块若作为程序入口，测试清单也须用 `entry 模块名` 选中它。否则 `main` 和仅由它引用的私有定义会报未引用。

生成 Wasm 模块对象时，可用 `wasm-export` 将私有函数标记为引用根。构建最终 Wasm 模块时，清单中的 `wasm-export` 决定宿主可见的导出项。直接链接对象时，用 `--wasm-export` 指定导出项。持久缓存恢复模块的引用关系，按当次清单重新检查。

### 目标配置

`#config[条件]` 在导入列表中独占一行，作用于紧随的一条 `import`。条件求值基于输出目标包的 `platform OS ARCH ABI;` 声明。条件为假时仍检查导入语法，构建不查找该模块，也不添加依赖边。可以给互斥的导入使用同一个别名，条件组合应保证当前目标至多启用其中一个。

```ebnf
configuration = "#" "config" "[" condition "]" ;
condition     = conjunction { "||" conjunction } ;
conjunction   = predicate { "&&" predicate } ;
predicate     = "!" predicate | "(" condition ")"
              | "target" "." property ( "==" | "!=" ) string-literal ;
property      = "os" | "arch" | "abi" ;
```

以下片段放在模块声明之后，普通声明之前。`target.layout` 提供 `CHAR_BIT`、`CHAR_MIN` 和 `CHAR_MAX`。Linux 目标的 `target.linux` 提供目标描述中声明的系统调用号，例如 `linux::SYS_WRITE`。`#config` 的字符串值按原始字节同属性值比较，使用诸如 `"linux"` 的直接拼写。

```c
import target.layout as layout;
#config[target.os == "linux"]
import target.linux as linux;

static_assert(layout::CHAR_BIT == 8, "CCX uses 8-bit bytes");
```

| 目标 ID | `target.os` | `target.arch` | `target.abi` |
| --- | --- | --- | --- |
| `riscv64-linux-lp64` | `linux` | `riscv64` | `lp64` |
| `aarch64-linux-lp64` | `linux` | `aarch64` | `aapcs64` |
| `x86-64-linux-lp64` | `linux` | `x86_64` | `sysv` |
| `aarch64-macos-lp64` | `macos` | `aarch64` | `darwin` |
| `x86-64-macos-lp64` | `macos` | `x86_64` | `darwin` |

## 类型、声明与初始化

变量、类型别名和函数声明沿用 C 的声明方式。以下片段展示常见声明形式。文件作用域可在声明前加链接或存储说明，具体适用范围见表。

```ebnf
object-declaration = type-specifiers init-declarator
                     { "," init-declarator } ";" ;
init-declarator    = declarator [ "=" initializer ] ;
initializer        = assignment-expression
                   | "{" [ initializer { "," initializer } [ "," ] ] "}"
                   | "{" field-initializer { "," field-initializer } [ "," ] "}" ;
field-initializer  = "." identifier "=" initializer ;
function-signature = return-type identifier "(" [ parameter-list ] ")" ;
parameter-list     = "void" | parameter { "," parameter } ;
parameter          = type-specifiers [ declarator ] ;
```

| 语法 | 当前支持 |
| --- | --- |
| 基础类型 | `void`、`bool`，以及 `char`、`short`、`int`、`long`、`long long` 和相应的有符号、无符号整数写法。 |
| 限定符 | `const` 和 `volatile`，可用于对象类型及指针各层。 |
| 指针与声明符 | `int *p`、`const int *p`、`int (*callback)(int)` 和 `int (*row)[4]` 等。括号声明符支持这种单层指针形式。 |
| 数组 | `int table[2][4]` 等定长数组，维度是正整数常量表达式。外层长度可由初始化列表或字符数组的字符串初始化推导。数组参数调整为指针。 |
| 聚合 | `struct` 与 `union` 支持数据字段、嵌套、整体复制和受目标 ABI 支持的按值参数及返回。具名定义在文件作用域。结构字段按目标布局排列，联合体字段共享起始地址。函数内可用复合字面量 `(struct P){1, 2}` 创建无名对象，含受管字段的结构体不支持。 |
| 枚举与别名 | 文件作用域的 `enum`，枚举项值在 `int` 范围内。文件或块作用域的 `typedef`。 |
| 存储与链接 | 文件作用域支持 `static` 和 `extern`。块作用域可声明自动对象和 `static` 对象。静态对象跨调用保留值。 |

初始化支持标量表达式、按字段或元素顺序书写的花括号列表，以及字符数组的字符串字面量。给嵌套聚合的各级分别写花括号。列表省略的字段和元素零初始化，定长堆字段按[默认规则](#受管堆与借用)自动分配。按位置的非空列表初始化联合体时，先初始化第一个字段，再清零联合体中该字段所占存储之外的字节。字段内部的填充遵循该字段自身的初始化规则。这也适用于数组元素、嵌套字段、堆对象和复合字面量。空花括号 `= {}` 将对象整体清零，包括填充字节，适用于标量、指针、定长数组、结构体和联合体，也适用于静态对象和嵌套聚合的成员。含定长堆字段的对象用 `= {}` 初始化时，清零后自动分配这些字段。长度未知的数组不能用 `{}` 推断长度。`{0}` 将聚合的各成员初始化为零，定长堆字段同样自动分配，局部对象的填充字节不保证为零。宿主 C11 的源码投影将静态对象的空初始化和不含填充或联合体尾部的自动对象空初始化写成 `{0}`。自动对象的 `{}` 需要清零填充或联合体首字段存储之外的字节时，宿主 C 从 IR 生成，包含整块清零操作。自动对象的嵌套字段和数组元素按同样条件处理。自动联合体的非空列表需要清零首字段之外的字节时，宿主 C 也从 IR 生成。显式 `{0}` 和因省略而零初始化的联合体字段或数组元素同样适用。静态存储对象的初始化在编译期完成，例如整型常量表达式、空指针、函数地址和静态对象地址。静态对象地址后可依次加减整型常量。对于 `int table[4]`，`&table[4] - 1` 合法。编译器对数组地址完成所有常量加减后，检查结果是否落在所选数组内或恰在末尾之后。局部自动对象的初始化随声明执行。

结构体和联合体的花括号列表也可以用 `.field = value` 按字段名写初值。同一层列表须统一按字段名或按位置书写。按名初始化时，每个名字须是直接的数据字段，且须按声明顺序出现，每个字段只写一次。嵌套字段应逐层写成 `.point = {.x = 1}`。联合体只写一个字段，可以选任意数据字段，初值写入后清零该字段存储之外的字节。结构体省略的字段沿用补零和定长堆字段的默认分配规则。有副作用的初值按书写顺序各求值一次。

按名初始化可用于自动、静态和全局对象、数组元素、嵌套字段、复合字面量和受管堆对象，导入模块公开布局中的字段也适用。类型检查和受管引用规则沿用按位置初始化。宿主 C 源码投影保留字段名。需要清零自动联合体所选字段存储之外的字节时，从 IR 生成宿主 C。

函数按值返回等产生的无名聚合临时对象在包含它的完整表达式结束时失效。完整表达式包括表达式语句、每个初始化器、`if`、`switch`、`while` 和 `do` 的条件、`for` 的各子句、`foreach` 的范围表达式以及 `return` 的值。可以直接读取临时对象的成员和元素，也可以在它上面调用方法。即使只在同一个完整表达式中使用，临时对象的数组成员也不能转换为指针，成员和元素也不能取地址。需要指针时，先把聚合存入具名对象。方法传出的接收者指针仍遵守完整表达式的寿命规则，表达式结束后通过该指针访问对象或其成员是未定义行为。需要让存储跨函数长期存在时，可使用 `heap`。函数体内的复合字面量有效到所在代码块结束，可以对其成员和元素取地址。

```c
struct Packet { int data[8]; };

static struct Packet make_packet(int value)
{
    struct Packet packet = {{value}};
    return packet;
}

impl Packet {
    int total(void) { return self->data[0] + self->data[1]; }
}

int main(void)
{
    int first = make_packet(1).data[0];  // 读取临时对象中的值
    int total = make_packet(2).total();  // 在临时对象上调用方法
    struct Packet packet = make_packet(3);
    const int *kept = packet.data;      // 指向具名对象
    // const int *invalid = make_packet(4).data; // 编译错误，先存入具名对象
    return first + total + kept[0];
}
```

`char`、`signed char` 和 `unsigned char` 数组可用字符串字面量初始化，字面量外可再加一层花括号。字面量的字节依次填入数组，其后的元素为零。字面量恰好填满数组时省略末尾零字节，超出数组长度时报错。未写长度的数组取字面量长度加一。结构体字段和多维数组的元素也可这样初始化。局部数组的字符串初始化用有界的字节循环复制长字面量并清零尾部，生成的 IR 操作数不随数组长度和字面量长度增长。

布局计算使用输出目标的数据布局。仓库内的 Linux 和 macOS 目标使用 LP64，`long` 为 64 位。目标描述可用 `layout.long 4;` 将 `long` 设为 32 位，以表达 LLP64。两种布局下 `short` 为 16 位，`int` 为 32 位，`long long` 与指针为 64 位，`bool` 占一个字节并保存 0 或 1。整数字面量的类型和混合整数运算的转换也按目标宽度确定。普通 `char` 的符号性由目标定义。可用 `sizeof(type)`、`sizeof expression`、`alignof(type)`、`offsetof(type, member)` 检查布局。`offsetof` 返回完整结构体或联合体中数据成员的字节偏移，结果类型与 `sizeof` 相同。成员路径可包含嵌套字段和常量数组下标。`sizeof` 的表达式操作数只用于查询类型。`alignof` 要求完整对象类型名，返回目标布局规定的对齐字节数，结果类型与 `sizeof` 相同。它是保留关键字，旧拼写 `_Alignof` 会报错。`offsetof` 也是保留关键字，无需头文件。旧拼写 `__builtin_offsetof` 会报错，请改用 `offsetof`。已有同名标识符需要改名。宿主 C11 输出使用 `__builtin_offsetof`。上述查询可参与整型常量表达式。用 `static_assert(条件);` 或 `static_assert(条件, "消息");` 在文件作用域、代码块或聚合定义中检查编译期约束。条件为零时，诊断使用断言的源码位置，并显示提供的消息。`static_assert` 是保留关键字。旧拼写 `_Static_assert` 会报错，迁移时改用 `static_assert`。

普通表达式中的隐式转换、比较、条件表达式和指针相减遇到类型不匹配时，诊断会显示双方类型，例如 `expected int, found char *`。类型按声明的写法显示，展开 `typedef`，外模块的具名结构体、联合体和枚举使用定义模块的名称。过长的类型以 `...` 结束。

`true` 和 `false` 是 `bool` 类型的常量，分别表示 1 和 0。与其他整型操作数一起运算时，适用通常的整型提升。`bool`、`true` 和 `false` 是保留关键字。旧的类型拼写 `_Bool` 会报错，请改用 `bool`。已有名为 `_Bool` 的标识符需要改名。宿主 C11 输出使用 `_Bool`。将布尔值隐式或显式转换为指针会报类型错误。

`nullptr` 是空指针字面量，可隐式或显式转换为对象或函数的空指针。只有写成 `(bool)nullptr` 才能得到布尔值 `false`。条件、`!`、`&&` 和 `||` 的操作数，以及对 `bool` 对象的初始化、赋值、传参和返回都不接受 `nullptr`。`sizeof(nullptr)` 等于目标的指针大小。它可与指针或空指针常量做 `==`、`!=` 比较。条件表达式的一支是指针、另一支是 `nullptr` 时，结果采用指针类型。两支都是 `nullptr` 的条件表达式和结果为 `nullptr` 的逗号表达式会报错。将 `nullptr` 显式转换为目标指针类型即可保留其余操作数的求值，例如 `(++calls, (Callback)nullptr)`。算术和顺序比较拒绝直接使用该字面量。指针目前仍可接收非布尔的整数零常量。`(int)(bool)nullptr`、`(++calls, 0)` 和 `(calls = 0)` 即使求值为零，也不能用作空指针常量。整数零转换将按[语言演进计划](../plans/language.md#4-指针转换)移除，空指针请写 `nullptr`。

`nullptr` 是保留关键字，无需头文件。`nullptr_t` 可作用户定义的标识符。受管句柄和 `span` 沿用各自的空值规则。宿主 C11 输出将 `nullptr` 写成 `((void *)0)`。

数组长度、`case` 标号、枚举值、静态断言条件、静态存储对象的初始值和 `offsetof` 的数组下标使用整型常量表达式。操作数可以是整数常量、布尔常量、字符常量、枚举常量和上述布局查询。可用的运算有括号、一元 `+`、`-`、`~`、`!`、类型转换，二元算术、移位、比较和位运算，以及 `&&`、`||` 和 `?:`，优先级与普通表达式相同。

- 类型转换的目标须是整数、`bool` 或枚举类型。转为 `bool` 时，零转换为 `false`，非零值转换为 `true`。转为其他整数类型时，结果按目标布局截断到目标宽度，再按目标类型的符号性扩展。普通 `char` 的符号性由输出目标决定，枚举类型按 `int` 处理。转换为指针、`void`、数组或聚合类型时报错。
- `&&` 和 `||` 的结果为 `int` 类型的 0 或 1。`?:` 的第二和第三操作数按常用算术转换取得共同类型，结果取条件所选分支的值。
- 被求值的运算出现除以零、有符号溢出或无效移位时报错。`&&` 和 `||` 短路跳过的右操作数，以及 `?:` 未选中的分支，仍须是整型常量表达式，但不求值，因此 `0 && 1 / 0` 和 `1 ? 2 : 1 / 0` 合法。这些操作数中嵌套的数组长度等独立常量表达式仍照常求值。

## 函数与结构体方法

普通函数使用 C 风格的原型与定义。参数列表写 `(void)` 或 `()` 均表示零个参数；有参数的定义须给出参数名。调用依据原型检查参数个数与类型。函数指针使用对应的原型间接调用。文件作用域可在完整的函数声明或定义之前写 `#attr[noreturn]`。导出函数的属性写在 `export` 之前。带该属性的函数在可达路径上执行 `return` 或到达函数体末尾时报错。属性列表可为空。非空列表以逗号分隔，允许一个结尾逗号。重复属性和未知属性均报错。宿主 C 输出将 `#attr[noreturn]` 转换为 C11 的 `_Noreturn`。旧的 `_Noreturn` 源码声明会报错并提示改用 `#attr[noreturn]`。已有名为 `_Noreturn` 的标识符需要改名。可执行入口使用 `int main(void)` 或 `int main(int argc, char **argv)`。

### `impl` 块

模块可在文件作用域给本模块已完整定义的具名结构体添加一个或多个 `impl` 块。每个方法在块中同时声明与定义。同一个块先登记所有签名，再分析方法体，因此块内方法可互相调用。分开的块遵循文件声明顺序。

```ebnf
impl-block  = "impl" identifier "{" { impl-method } "}" ;
impl-method = function-signature [ "const" ] compound-statement ;
```

`self` 是编译器在方法中提供的首个参数。普通方法中的 `self` 为 `struct Tag *`，尾置 `const` 的方法中为 `const struct Tag *`。在 `impl` 中只列出调用者实际写出的参数，`self` 为方法保留。方法的导出随结构体布局。布局按[模块与名称](#模块与名称)的规则公开后，导入方即可调用该结构体的方法。这一结果与 `impl` 块和导出声明在文件中的先后顺序无关。

- `obj.f(x)` 通过静态类型查找方法，把可取地址的对象地址作为首个实参。`ptr->f(x)` 直接传入指针。接收者只求值一次，其他实参仍按 C 的求值规则处理。
- 函数返回值，以及结构体类型的 `?:`、赋值和逗号表达式结果，都不是左值。在这类接收者上调用方法时，方法作用于临时副本，不修改原对象，因此也可以对 `const` 对象的副本调用非 `const` 方法。
- 字段和方法共享成员名。每个方法名只有一个签名。函数指针字段依照普通 C 间接调用，只接收显式实参。
- 数据布局、初始化和复制只处理字段。用 `meter.counter.add(42)` 这类字段路径组合类型。语言提供静态调用，无继承与虚派发。需要传递方法作为回调时，可用普通包装函数形成函数指针。

### 结构体内声明与 `Tag::name`

兼容写法在具名结构体中声明方法，在文件作用域用 `Tag::name` 提供匹配定义。首个参数可写成名为 `self` 的结构体指针，也可省略，并可用尾置 `const` 声明只读接收者，与 `impl` 的规则相同。

`counter.ccx`

```c
module example.counter;

struct Counter {
    int value;
    int get(void) const;
};

int Counter::get(void) const {
    return self->value;
}

int main(void) {
    struct Counter counter = {42};
    return counter.get() == 42 ? 0 : 1;
}
```

```sh
./ccx --target=riscv64-linux-lp64 --emit=exe counter.ccx -o build/counter
qemu-riscv64 build/counter
```

### 受管堆与借用

堆引用分为单个对象和一组元素，均用 8 字节句柄保存。拥有型引用在作用域退出时释放，最后一份引用释放时清理对象。返回可以把持有的引用交给调用方。观察引用不增加引用计数，访问前须提升为拥有型引用。

| 写法 | 局部变量 | 结构体字段 |
| --- | --- | --- |
| `heap Node node;` | 分配并清零一个对象 | 声明初始为空的单对象引用 |
| `heap Node nodes[n];` | 分配并清零一组对象 | 创建外层对象时分配并清零一组对象，`n` 为正的整数常量 |
| `heap Node nodes[];` | 声明初始为空的组引用 | 同左 |

`Node` 可以是结构体或联合体。基础类型、指针、枚举和 `bool` 只能用作组元素。单个数值使用普通变量，例如 `int n;`。需要堆存储时写 `heap int data[];` 或 `heap int data[n];`。返回组引用时把 `[]` 写在函数名前，例如 `heap int[] make(int n)`。单对象字段和 `[]` 字段可以引用尚未定义完整的类型，也可以递归引用自身类型。创建外层对象时这两种字段默认为空。

定长字段的元素类型在声明处须已定义完整。直接或间接包含自身类型的定长字段会报错，此类引用应写成 `[]`。长度乘以元素大小须在目标的一次分配范围内。定长声明只用于拥有型堆字段，联合体仍不能含受管字段。

创建自动结构体、堆对象或堆组时，每个对象及其按值嵌套的子对象都会分配各自的定长字段。花括号中显式提供引用或 `nullptr` 时使用该初值，省略的定长字段照常分配。单个定长字段不能用 `{}` 作为初值。省略该项会自动分配，写 `nullptr` 会保留空引用。返回或接收现有对象只转交已有引用。单个字段分配失败时该字段为空，其余字段继续初始化。字段之后可以换成任意长度的兼容组，也可以置空，旧引用按既有规则释放。访问范围以当前分配为准。编译器在同一基本块内能从初始化或最近一次写入证明当前分配长度时，会诊断越界的常量下标。显式引用和 `nullptr` 初值不沿用字段声明中的长度。调用、可能经别名的写入和控制流合流会使这项证明失效，访问时仍检查当前句柄和下标。

```c
struct Node { int value; heap Node next; heap int data[]; };
heap Node head;
head.next = Node{42};
head.next.value = 20;
head.data = int[2];
head.data[0] = 22;

heap int copy[] = head.data;
weak heap int observer[] = copy;
heap int owner[] = observer;
```

单对象用 `.` 访问成员，组用 `[i]` 访问元素，随后可访问元素的字段。组元素是对象本身。需要保存一组独立引用时，让元素类型包含堆引用字段。堆引用禁止 `->` 和 `*`。裸指针仍可使用这两种写法。已知为空的引用不能访问成员或元素，其余情况在访问时检查句柄及范围，失败时陷入。

赋值先取得右侧引用，再定位左侧和释放旧引用。单对象引用与组引用不能互相赋值。强引用和弱引用均可用 `= nullptr` 初始化或清空，返回可写 `return nullptr;`。弱引用声明从不分配存储。要保留原先空局部句柄的含义，单对象写 `heap Node node = nullptr;`，组写 `heap Node nodes[];`。

`T[n]` 和 `T{}` 可作为对应强堆引用的初始化值、赋值右侧或返回值。前者分配一组，长度可在运行时确定，只求值一次。后者分配一个结构体或联合体对象，可在花括号内按位置或字段名写初值。局部单对象也可直接写 `heap Point point = {1, 2};` 或 `heap Point point = {.x = 1, .y = 2};`。两种分配都在左侧定位和旧引用释放之前完成。源与目标的元素类型须相同，目标元素可多带 `const`。

`heap` 或 `weak heap` 后的类型及分配写法中的类型可以省略 `struct` 或 `union`。普通名称优先，例如可见变量 `Node` 使 `Node[0]` 按原有规则取下标。找不到普通名称时查找可见记录标签。

组初值列表要求显式常量长度，例如 `heap int data[3] = {1, 2};`。分配成功后直接写入初值，省略项补零，初值过多报错。分配失败时句柄为空，初值表达式跳过求值。清单提供受管堆运行时和分配器。[macOS 清单](../../tests/language/managed_heap_macos.build) · [自定义分配器示例](../../tests/language/managed_heap_allocator.build)

`span T` 可作自动变量或函数形参。它借用命名数组、堆所有者和其他视图，也可借用已定位的受管元素中的定长数组。单个存活对象可借用为长度为 1 的视图。字符串字面量可借给只读视图，长度包括末尾零字节。视图支持受检查的下标、`span_size` 与 `span_sub`。通过裸指针访问的数组没有可用于绑定 `span` 的长度保证。数组视图可以单文件编译。结构体可以包含受管句柄，按声明逆序清理字段，也可以通过 CCX 函数返回转交。含受管字段的结构体在初值中引用自身会报错。`typedef` 可以为这类结构体声明别名。作用域清理和跳过初始化的检查只考虑对象声明。使用受管类型的清单可用 `--emit=host-c` 将已选模块投影为同一个 C 编译单元。[语法设计](../design/managed-heap.md)

从受管元素或视图中的句柄定位分配后，借用保证已定位的分配存活。局部视图保持到块退出，`foreach` 的范围保持到循环退出，表达式中已定位的元素保持到相应的读写或调用完成。期间可以替换或清空原句柄，访问仍落在原分配上，弱引用在最后一份拥有型引用释放前可以提升。借用命名局部所有者时，替换或转交该所有者须等借用结束。

`foreach (item in items)` 从前向后遍历 `span` 或拥有型堆组。范围表达式进入循环时求值一次，空范围跳过循环体。`item` 借用当前元素，作用域限于本轮，写入可修改的元素会更新原存储。`foreach (i, item in items)` 同时绑定从零开始的只读 `unsigned long long` 下标。范围借用保证源分配在迭代期间存活。

被遍历的局部变量可以用本轮绑定的下标直接访问。例如在 `foreach (i, item in items)` 内，`items[i]` 和 `item` 共用已经验证的元素地址。`items[i + 1]`、`other[i]` 等访问沿用各自的下标检查。`foreach` 是保留关键字，`in` 在循环头连接绑定和范围表达式。

### 堆引用形参与只读路径

`heap T name` 和 `heap T name[]` 作形参时分别拥有一个对象和一组对象的引用。调用时取得一份拥有型引用，退出函数时释放。对象与调用方共享，形参变量可改为引用另一个对象。实参可以是局部引用、字段、拥有型返回值、`T{}`、`T[n]` 或 `nullptr`。从弱引用取得拥有型实参时，过期的引用得到空值。`weak heap` 形参接收观察引用。参数按现有的调用求值顺序各求值一次。组形参写 `[]`。`heap T name[n]` 和 `heap int n` 作形参会报错。单个基础值用普通形参，一组基础值用 `span T name` 或 `heap T name[]`。

`heap const T` 形参接受可修改引用或只读引用，由函数作者承诺只读地访问这条路径。返回形参或其下层引用时用 `heap const T`。函数体试图修改对象或丢掉 `const` 时，在函数体内报错。希望以后修改函数体也不会影响调用方的导出函数，可显式写 `const`。带堆形参的函数使用 CCX 直接调用，也可跨模块调用，或用作方法。

省略 `const` 的 `heap T` 和 `weak heap T` 形参按每次调用的实参决定是否只读。经形参或下层引用写入，把它们存入声明为可修改的堆字段，借用为可写的 `span`，或传给需要可修改的形参，都要求原实参可以修改。用该引用初始化受管结构体的可修改字段时也遵守这条规则。仅遍历 `foreach` 可以接受只读实参，经迭代绑定写入必须使用可修改的实参。不求值的操作数（如 `sizeof(node.value = 1)`）和不会执行的语句中的写入同样计入推断。只有声明的函数要求可修改实参。调用方希望保护对象时传入 `heap const T`，编译器会在需要可修改实参的调用处报错，并给出函数内的位置。

返回形参或沿其路径取得的下层引用时，结果跟随实参。如果多个形参都可能成为来源，其中任何一个实参只读，结果就只读。新分配的结果可修改，除非返回类型显式写了 `const`。局部强引用的下层引用可以返回，函数先取得一份返回用的引用，再清理局部对象。

```c
struct Node { int value; heap Node next; };

heap Node find(heap Node node) { return node.next; }
void clear(heap Node node) { node.value = 0; }

int main(void)
{
    heap Node root;
    root.next = Node{42};
    heap const Node readonly = root;
    heap Node mutable_child = find(root);
    heap const Node readonly_child = find(readonly);
    clear(mutable_child);
    return readonly_child.value;
}
```

把 `find(readonly)` 存入可修改的堆引用，或调用 `clear(readonly)` 都会报错。仅读取对象的接口可以显式承诺 `const`，也可以省略它，让返回的引用跟随调用方。

经 `heap const T`、`span const T` 和 `const` 结构体读到的堆引用也只读。比如 `node` 是只读引用时，`node.next` 能读取，`node.next.value = 1` 和 `node.next = nullptr` 都会报错。赋值的许可由左侧路径决定。复制、传参、返回、弱引用提升和借用都保留只读限制，可修改的引用可以转为只读引用。从只读路径取得的受管结构体值只能交给带 `const` 的对象或返回类型。经另一个可修改引用仍可修改同一对象。

从只读结构体或联合体读取裸指针字段时，读取结果指向只读对象。该规则适用于 `const T *`、`const` 局部对象、`span const T` 和 `heap const T`，也适用于经堆字段再访问裸指针字段。字段为多级指针或指针数组时，各级指针目标都保留只读限制。`T *` 读为 `const T *`，`T **` 读为 `const T *const *`。函数指针仍可调用。通过 `extern "C"` 使用的类型沿用同样的源码检查和目标 ABI。

从只读路径按值复制、传参或返回含可修改指针的结构体时，接收类型须带 `const`。检查也覆盖嵌套字段和数组。三目表达式和逗号表达式产生的结构体值保留这些只读限制。指针类型的三目表达式同样保留各分支的只读限制。

含可修改指针字段的结构体按值传递或返回时，顶层 `const` 是函数类型和 ABI 标识的一部分。函数的声明与定义须在对应的形参和返回值上使用一致的 `const`。函数指针的隐式转换也要求一致。显式转换可更改函数指针类型中的限定。其他按值形参的顶层 `const` 限定形参在函数体内的用法，比较函数类型时忽略。

`T *const p` 中的 `const` 限制指针绑定，`*p` 仍可修改。`T *const *q` 和 `span const IntPtr` 的指针元素同样只限制绑定。隐式转换可从 `T **` 得到 `const T *const *` 或 `T *const *`。向更深一级添加限定时，中间各级指针也须有 `const`，因此 `T **` 转为 `const T **` 会报错。显式转换可以解除裸指针的只读限定。指向数组的指针与 `void *` 转换时，按数组元素的限定检查。例如 `const int (*)[3]` 可隐式转为 `const void *`，转为 `void *` 须显式转换。经 `void *` 中转多级指针以及经联合体不同成员访问指针仍沿用 C 的规则。

省略 `const` 的堆形参经裸指针字段取得的指针也参与只读推断。经它写入、传给可修改的形参、存入可修改的非局部绑定或对带来源的局部指针取地址，都要求原实参可修改。给局部指针赋值时合并来源。从这种堆形参返回裸指针时，结果随实参保留只读限制。把源于堆形参且含可修改指针的结构体复制到非 `const` 对象或从函数返回，同样要求原实参可修改。

WebAssembly 当前可在函数内用 `span` 借用普通数组。传递 `span` 形参需要聚合参数支持，堆运行时需要通过函数指针调用分配器和清理函数，这些用法受当前 WebAssembly 后端能力限制。

## 表达式与语句

运算符优先级从高到低如下。前缀、条件和赋值按右结合，其余同级二元运算符按左结合。优先级决定表达式如何分组，实参求值顺序仍沿用 C 的规则。

| 层级 | 运算符或写法 |
| --- | --- |
| 后缀 | 调用 `()`、下标 `[]`、成员 `.` 和 `->`、后缀 `++` 和 `--` |
| 一元与转换 | 前缀 `++`、`--`、`+`、`-`、`!`、`~`、取地址 `&`、解引用 `*`、`(type)`、`sizeof`、`alignof` |
| 乘除余 | `*`、`/`、`%` |
| 加减 | `+`、`-` |
| 移位 | `<<`、`>>` |
| 关系 | `<`、`<=`、`>`、`>=` |
| 相等 | `==`、`!=` |
| 位与、异或、或 | `&`、`^`、`\|`，三者依次降低 |
| 逻辑与、或 | `&&`、`\|\|`，两者依次降低 |
| 条件 | `? :` |
| 赋值 | `=`、`+=`、`-=`、`*=`、`/=`、`%=`、`<<=`、`>>=`、`&=`、`^=`、`\|=` |
| 逗号 | `,` |

`&&`、`||` 与 `?:` 只执行需要的分支。整数运算做相应的提升与转换。指针加减整数按元素大小移动，兼容指针相减得到元素间距，指向同一对象类型且仅限定不同的指针也可相减。赋值需要可修改的左值，复合赋值只求值一次左操作数。结构体类型的 `?:`、赋值和逗号表达式产生右值，与函数返回值相同。可以读取这类右值的成员，读取的是结构体副本，但不能给其成员赋值或取其地址。

长度为 `N` 的数组用常量下标 `i` 访问元素时，要求 `0 <= i < N`。这也适用于数组成员、字符串字面量、经指向数组的指针取得的数组和多维数组的每一维。常量下标可由字面量、枚举常量、布局查询、类型转换和纯标量运算得到。变量下标（包括读取 `const` 变量）不做这项检查。数组形参调整为指针后没有可检查的长度。

`&a[i]`、`a + i` 和 `a - i` 可形成数组内的地址，也可形成末尾之后一个位置的地址。若 `a` 有 4 个元素，`a + 4` 合法，`*(a + 4)` 和 `(a + 4)[0]` 报错。检查在当前表达式内识别直接使用的地址，指针存入变量或连续加减后不再追踪。对于 `int m[2][3]`，`&m[2][0]` 会报错，因为它先取下标为 2 的行。取得外层数组的末尾地址可写 `m + 2` 或 `&m[2]`。

用作变长尾部的声明 `int tail[1]` 仍只有一个元素，`tail[1]` 会报错。需要访问多个元素时，声明能够容纳它们的数组，或用指针和实际长度表示另行分配的存储。

条件或 `switch` 控制值是整型常量表达式时，按表达式的值判断哪些分支会执行，包括 `&&`、`||` 和 `?:` 的结果参与后续运算的情况。已知跳过的分支不做越界检查。含变量的组合条件仍可能触发检查，例如 `(0 && z) == 1`。短路跳过的操作数和 `sizeof` 等不求值的操作数也不做越界检查，其中的类型仍须合法。

内置的 `unreachable()` 无需头文件，不接收参数，表达式类型为 `void`。执行到它时，程序在所有目标上触发陷阱，当前控制流在此终止。宿主 C11 输出使用 `__builtin_trap()`。`unreachable` 是保留关键字，已有同名标识符需要改名。

解析器限制递归嵌套的深度，超出上限时报告所在的文件、行和列。单个完整表达式（含初始化器）的嵌套深度上限为 256。进入下列语法成分时深度各加一：赋值表达式（包括每个实参，以及括号和下标中的表达式），一元表达式（包括一元运算符、类型转换和 `sizeof` 的操作数），`?:` 的第三个操作数，优先级更高的二元运算右操作数，以及每层初始化花括号。例如，`return` 语句中的括号或函数调用最多嵌套 127 层，连续的一元运算符最多 254 个。函数体内语句的嵌套深度同样以 256 为上限。函数体最外层的花括号不计入，代码块、选择、循环、带标号的语句以及其中的语句各计一层。整型常量表达式中的括号、一元运算、类型转换和 `?:` 的分支另以 64 层为上限。

支持代码块、空语句、表达式语句、`return`、`if/else`、`for`、`foreach`、`while`、`do/while`、`switch/case/default`、`break`、`continue` 和函数内标签与 `goto`。`for` 可在首项声明局部变量。`switch` 的控制表达式为整数，`case` 需要常量表达式，未退出时按源码顺序贯穿。`break` 退出最近的循环或 `switch`，`continue` 转到最近的循环的下一次迭代。`goto` 或 `case` 跳入 `foreach` 循环体会报错。

```ebnf
compound-statement = "{" { block-item } "}" ;
block-item         = declaration | static-assertion | statement ;
statement          = compound-statement | [ expression ] ";"
                   | "if" "(" expression ")" statement [ "else" statement ]
                   | "while" "(" expression ")" statement
                   | "do" statement "while" "(" expression ")" ";"
                   | "for" "(" for-init [ expression ] ";" [ expression ] ")" statement
                   | "foreach" "(" [ identifier "," ] identifier "in" expression ")" statement
                   | "switch" "(" expression ")" statement
                   | ( identifier | "case" constant-expression | "default" ) ":" statement
                   | "return" [ expression ] ";" | "goto" identifier ";"
                   | ( "break" | "continue" ) ";" ;
for-init           = declaration | [ expression ] ";" ;
static-assertion   = "static_assert" "(" constant-expression
                     [ "," string-literal { string-literal } ] ")" ";" ;
```

浮点类型、变参函数、变长数组、位字段、指定数组下标的初始化器，以及 `_Generic`、`_Atomic`、`_Alignas` 等特性不在当前语言范围内。

## 与 C 对象链接

模块中用 `extern "C"` 在函数或对象的单条声明中绑定普通 C 链接名称，也可用它声明模块内的 C ABI 定义。`export extern "C"` 同时让导入模块通过别名访问该绑定。普通模块名称按模块编码，`extern "C"` 绑定沿用输出平台的 C 符号约定。

```c
module example.bridge;

extern "C" int increment(int value);

export int next(int value) {
    return increment(value);
}
```

`increment` 可由同一清单中的另一个模块用 `extern "C"` 定义。也可由目标平台的 C 编译器生成实现对象，再和 CCX 生成的对象一起交给 `ccx --input=obj --emit=exe`。跨对象调用的符号、类型布局及调用约定须匹配。可接受的 ELF 和 Mach-O 对象及重定位范围见 [对象与链接设计](../design/compiler.md#从机器码到可执行文件)。

### 裸机构建

选用 `riscv64-none-lp64` 目标可生成裸机对象，再和提供入口的可重定位对象一起链接。下面假设 `entry.o` 定义全局文本符号 `_start`，并负责处理启动时的 CPU 状态。

```sh
./ccx --target=riscv64-none-lp64 --emit=obj app.ccx -o build/app.o
./ccx --target=riscv64-none-lp64 --emit=exe \
    --runtime=none --startup=none --entry-symbol=_start \
    --memory-layout=tests/targets/bare_elf.layout entry.o build/app.o -o build/board.elf
```

若 `app.ccx` 用 `extern "C"` 定义了 `_start`，可在清单中登记该模块并交给 `ccx build`。已有的 `entry` 继续指定构建入口模块，`entry-symbol` 指定 ELF 入口符号。

```text
target targets/riscv64-none-lp64.target
runtime none
startup none
entry-symbol _start
memory-layout tests/targets/bare_elf.layout
module app app.ccx
```

使用入口代码时可声明 `extern "C" char __bss_start, __bss_end, __stack_top;`，取各符号的地址作为边界。选择 `startup none` 时由调用者提供入口。原生测试执行和覆盖率插桩要求宿主目标。[裸机 ELF 布局](../design/compiler.md#裸机-elf)

构建 QEMU RV64 `virt` 程序时，可在清单中使用 `startup rv64.virt`，将 `entry-symbol` 设为 `_start`。CCX 生成这个入口，并在初始化栈和 BSS 后调用应用的 `extern "C" void ccx_boot(void)`。单文件模块或文本 IR 也可用 `--startup=rv64.virt`。以下命令使用仓库内的板级布局及测试运行时。

```sh
./ccx build tests/virt/boot.build -o build/rv64-virt.elf
make check-rv64-virt
```

应用可通过自己的运行时结束执行。若 `ccx_boot` 返回，启动桩会原地停驻。[RV64 virt 验收记录](../plans/freestanding-wasm.md#rv64-virt-启动验收记录)

### WebAssembly

`wasm32-none` 采用 ILP32。指针、`int` 和 `long` 占 4 字节，`long long` 占 8 字节。支持整数运算、指针访问、静态数据、BSS、栈对象、直接调用、分支和循环。输出采用 Core 1.0，实例化后由宿主调用导出函数。

```sh
./ccx --target=wasm32-none --emit=exe --wasm-export=sum=sum tests/wasm/core.ccx -o build/sum.wasm
./ccx build tests/wasm/memory.build --cache-dir=build/wasm-cache --stats=build/wasm.stats -o build/memory.wasm
```

选项 `--wasm-export=NAME=SYMBOL` 和清单指令 `wasm-export NAME SYMBOL` 都可重复。用 `app.math::answer` 指定 CCX 模块中的函数，用 `@memory` 显式导出线性内存。Wasm 导出可显式选择私有函数，源码中的 `export` 控制 CCX 模块间可见性。链接多个对象时，导出表优先选择同名公开定义，其次选择唯一的同名私有定义。

以 `--emit=obj` 从单文件模块、文本 IR 或构建清单生成 CCX Wasm 对象，再用 `--target=wasm32-none --emit=exe` 链接并指定导出项。每个对象携带目标、布局和符号类型，可用 CCX 链接其他采用同一布局的 CCX Wasm 对象。模块清单生成可执行文件时可用 `--cache-dir` 保存每个模块的对象与接口。[构建清单示例](../../tests/wasm/memory.build) · [Wasm 后端设计](../design/compiler.md#webassembly)

```sh
./ccx --target=wasm32-none --emit=obj provider.ccx -o build/provider.o
./ccx --target=wasm32-none --emit=obj consumer.ccx -o build/consumer.o
./ccx --target=wasm32-none --emit=exe --wasm-export=run=run build/consumer.o build/provider.o -o build/app.wasm
```

间接调用、函数指针、聚合按值调用 ABI、标准 Wasm 可重定位对象互操作和 WASI 留待后续阶段。[WebAssembly 计划](../plans/freestanding-wasm.md#5-补齐-wasm-线性内存和跨模块链接)

## 原生单元测试

在测试模块或 `test-source` 文件的文件作用域，用独占一行的 `#test` 标记一个 `void name(void)` 定义。每个测试在独立进程中运行，从自己的全局状态开始。独立测试模块可导入公开接口。验证其他模块的私有实现时，使用归属于该模块的 `test-source` 文件。

```c
#test
void starts_empty(void) {
    int count = 0;
    assert(count == 0);
}
```

私有实现测试可以通过 `test-source 模块名 路径` 登记。测试文件的 `module` 声明须与被测模块同名，每个模块至多登记一个测试文件。登记了 `test-source` 的模块以该文件提供用例，清单不可再为同一模块登记 `test`。

测试文件可直接使用被测模块的私有函数、类型、数据和导入别名，也可声明自己的导入和辅助定义。测试文件中的名字不能覆盖被测模块的名字。测试文件禁止 `export` 和 `extern "C"` 声明。生产源码按普通语义编译且看不到测试文件中的定义。WebAssembly 构建拒绝带有 `test-source` 的清单。

清单用 `test 模块名` 登记独立测试模块。测试模块和 `test-source` 文件的任意函数都可以写 `assert(表达式);`，包括供多个测试调用的辅助函数和方法。条件只求值一次。条件为假时报告断言的源码位置和表达式，并立即结束当前测试进程。测试代码将 `assert` 保留给断言语句。

普通构建跳过 `test-source` 文件及其导入。生产源码使用 `#test` 或 `#mutate` 时，`ccx build` 以状态 1 报错。显式选入普通构建的独立测试模块也遵循这条规则。`ccx test` 中，非测试根的模块使用测试指令时以状态 2 报错。生产模块中的 `assert` 按普通标识符处理。

`#test[exit=N]` 声明测试应在返回前以状态 `N` 结束进程，`N` 是 0 到 255 的整型常量表达式。该写法用于检验经 `abi::fail` 或其他退出路径结束的代码。测试函数正常返回、以其他状态退出、收到信号、超时或断言失败时均判为失败。

`#test[exit=N, stderr="诊断片段"]` 同时要求捕获的标准错误包含指定的连续字节。片段使用非空字符串字面量，可用转义表示换行，且不得含 NUL 字节。普通运行和变异运行都匹配退出状态及标准错误。

```c
#test[exit=1, stderr="unterminated comment"]
void rejects_unterminated_comment(void) {
    types::Parser p;
    types::CSource source = {0};
    char text[] = "/* never closed";
    source.text = text;
    abi::c_parser_init(&p, "main.c", &source);
}
```

用 `ccx test MANIFEST` 编译并运行，测试构建使用模块源码。`--list` 列出测试全名。`--timeout-ms=N` 设置单个测试的运行时限，从测试程序写下启动记录、开始执行该测试时算起，默认 10000 毫秒。`--start-timeout-ms=N` 另行限制从创建进程到写下启动记录的时间，默认 10000 毫秒，超出时报告框架错误 `the test program did not start: timeout`，驱动在启动时限之后才看到的启动记录也按未启动处理。进程创建、装载、macOS 首次运行新程序时的签名检查和运行器自身的启动因此只计入启动时限。变异运行另按原逻辑耗时缩短运行时限，见下文。`--target-file=FILE` 可覆盖目标描述，交叉执行时可通过 `--runner=PROGRAM` 指定运行器，运行器收到测试程序及其参数。普通测试可用 `--coverage-map=FILE` 生成覆盖率映射，并在测试目录为各工作进程生成独立计数文件。[原生覆盖率](../design/compiler.md#ccx-原生覆盖率)

普通单测可用 `ccx test MANIFEST -O1` 验证优化后的行为，沿用 `ccx build -O1` 的 IR 优化序列。默认使用 `-O0`。带 `--list`、`--mutate` 或 `--coverage-map` 的测试命令只接受 `-O0`，与 `-O1` 同用时报错。

`--jobs=N` 设置同时运行的测试进程数，取 1 到 64。默认取 `ccx test` 可用的处理器数，macOS 读取 `hw.activecpu`，Linux 统计 `sched_getaffinity` 返回的处理器集合，超过 64 时取 64。结果行仍按测试在清单中的顺序输出，`--jobs=1` 逐个运行。测试本来各在独立的进程中运行，并行时还应避免写入同一文件。经运行器执行时，每个测试各自启动一个运行器进程，模拟器或容器的启动开销同样分摊到并行的进程上。

`--filter=PATTERN` 按测试全名 `模块名::测试名` 选择测试。`*` 匹配任意长度的字符，`?` 匹配单个字符。不含通配符的模式须与全名完全相同，例如 `--filter=tests.bytes::compares_bytes`。`--filter='tests.bytes::*'` 选择一个模块的全部测试，`--filter='*compar*'` 按名称片段选择。没有测试匹配时命令报错。

| 结果 | 含义 |
| --- | --- |
| `PASS` | 测试函数正常返回且进程以 0 退出，或者满足 `#test[exit=N]` 及指定的 `stderr` 匹配条件。 |
| `FAIL` | 断言失败、超时、收到信号、以非 0 或不符合 `exit=` 的状态退出、在测试函数返回前退出，或者 `exit=` 测试正常返回。括号内给出原因。 |
| `ERROR` | 测试框架故障。测试进程无法创建，运行器或测试程序没有在时限内启动，例如找不到运行器或目标架构不符，或者测试留下的结果记录缺失或损坏。测试程序进入入口后先写下启动记录，此后的超时才计为测试失败。 |

每次运行在 `build/test/run-*/` 下新建目录，保存测试程序、各测试的结果记录，以及测试写到标准输出和标准错误的内容。输出写入 `result-测试编号-变异编号.stdout` 和 `.stderr`，变异编号 0 表示原逻辑，不与结果行交错，未写内容的文件会删除。失败行下方列出该测试的输出文件。每个测试在独立的进程组中运行，各有自己的时限。超时后，`ccx test` 向整个进程组发送 `SIGTERM`，等待 0.5 秒后发送 `SIGKILL`，运行器派生的进程一并结束，其他测试照常运行。`ccx test` 收到 `SIGINT`、`SIGTERM` 或 `SIGHUP` 时，先结束所有正在运行的测试进程组。运行器若通过 `docker run` 等客户端在其他进程空间启动测试，要让客户端把信号转发给测试程序，并避免测试程序成为容器中的 1 号进程。Linux 不为 1 号进程执行 `SIGTERM` 的默认动作，客户端被 `SIGKILL` 结束后容器会继续运行。使用 `docker run --init` 时，`--init` 提供的初始化进程占用 1 号，测试程序收到 `SIGTERM` 后照常结束。

| 退出状态 | 含义 |
| --- | --- |
| 0 | 所选测试全部通过。使用 `--mutate` 时还要求没有 `ERROR` 变异，且检出率不低于门槛。 |
| 1 | 有测试失败，或者检出率低于 `--min-mutation-score`。 |
| 2 | 用法、清单、编译或链接错误，或者测试框架故障。 |

[仓库原生测试示例](../../tests/native/bytes.build)

### IR 变异测试

在 `#test` 和测试函数定义之间可写一条或多条 `#mutate[范围]`。范围可以是本模块的函数、以导入别名限定的公开函数，或作为模块范围的 `module 别名`。模块范围包括私有辅助函数。选择 C ABI 函数时，根据链接符号查找本次构建中的实际定义。可在范围后用逗号指定算子组，默认启用 `arithmetic`、`comparison` 和 `bitwise`，其余各组须显式选取。某条 `#mutate` 在所选算子组中找不到变异点时，测试命令报告该标记的位置。不带 `--mutate` 的 `ccx test` 同样检查范围，未知函数、未导出或没有 CCX 定义的目标在两种模式下给出相同诊断。

| 算子组 | 变异 | 示例 |
| --- | --- | --- |
| `arithmetic` | `+` 与 `-` 互换，`*` 改为 `+`，`/` 改为 `*` | `a + b` → `a - b` |
| `comparison` | `==` 与 `!=` 互换，整数的严格与含等号边界互换 | `i < n` → `i <= n` |
| `bitwise` | `&` 与 `\|` 互换，`^` 改为 `\|` | `a & m` → `a \| m` |
| `branch` | 交换条件分支的两个后继 | `if (c)` 的两侧互换 |
| `return` | 整数返回值改为 `0` 或 `1` | `return n;` → `return 0;` |
| `shift` | `<<` 改为逻辑右移，右移改为 `<<`，逻辑与算术右移互换 | `x >> 1` → `x << 1` |
| `remainder` | `%` 改为同符号的 `/` | `x % 3` → `x / 3` |
| `unary` | 去掉一元 `-`、`~` 或 `!` | `-x` → `x`，`!p` → `p != 0` |
| `constant` | 运算中的整数字面量和只读整型常量对象改为 `c+1`、`c-1` 和 `0` | `x + 2` → `x + 3` |
| `delete` | 删除源码中的赋值和无返回值调用 | 跳过 `count = n;` 或 `log(n);` |
| `pointer` | 指针的严格与含等号边界互换，指针返回值改为空指针 | `return p;` → `return 0;` |
| `function` | 在函数入口直接返回：无返回值函数直接返回，整数结果返回 `0`、`1` 和 `-1`，指针结果返回空指针 | `int f(int n) { … }` 一进入就 `return -1;` |
| `condition` | `if`、循环和 `?:` 的条件恒真或恒假 | `if (n > 9)` → `if (1)`，`while (i < n)` → `while (0)` |
| `case` | `switch` 中的一个 `case` 不再匹配，控制落到后续比较或 `default` | `case 2:` 的值为 2 时也不进入 |
| `call` | 不执行有标量结果的调用，结果取 `0` 或空指针 | `n = parse(s);` → `n = 0;` |
| `call_result` | 照常执行有标量结果的调用，再把结果改为 `0` 或空指针 | `n = parse(s);` → `parse(s); n = 0;` |
| `assignment` | 源码赋值和复合赋值存入 `0` 或空指针 | `total += n;` → `total = 0;` |
| `parameter` | 函数入口把参数存入的值改为 `0` 或空指针 | `f(int n)` 的函数体看到 `n == 0` |
| `constant_one` | `constant` 组的各个位置改为 `1` | `x * 3` → `x * 1` |
| `direction` | 关系比较的方向翻转：`<` 与 `>` 互换，`<=` 与 `>=` 互换 | `i < n` → `i > n` |
| `arithmetic_extra` | `+` 改为 `*`，`-` 和 `*` 改为 `/`，`/` 改为 `%`，`%` 改为 `*` 和 `+` | `x * 4` → `x / 4` |
| `bitwise_extra` | `&` 与 `^` 互换 | `a & m` → `a ^ m` |
| `negate` | 作为值使用的关系比较、`&&` 和 `\|\|` 的结果取反 | `ok = a < b;` → `ok = a >= b;` |
| `boundary` | 比较的一个操作数加 1 或减 1，数组下标加 1 或减 1 | `i < n` → `i + 1 < n`，`v[i]` → `v[i - 1]` |
| `logical` | 忽略短路运算的一侧真值，或者互换 `&&` 和 `\|\|` | `a && b` → `a \|\| b` |
| `loop_jump` | 互换循环中的 `break`、`continue`，或让条件分支中的跳转顺序落下 | `if (n) break;` → `if (n) continue;` |
| `string` | 把表达式中的字符串字面量换成空串或固定的 `"ccx"` | `return "hello";` → `return "";` |

各组以源码中显式写出的运算为变异点。`constant` 跳过会使除数为 `0` 或 `-1`、带符号被除数为最小值，以及移位数超出位宽的取值，这些操作在各目标上的陷阱行为不一致。返回值归 `return` 组，`constant` 不改写 `return` 中的字面量。位于控制流环上的块，即循环体、循环条件和循环步进中的运算，不生成使运算变为恒等的变异：加、减、按位或、异或和移位的操作数改为 `0`，乘、除的操作数改为 `1`，按位与的操作数改为 `-1`，以及运算符替换后得到的同类运算。例如循环步进 `i + 1` 不生成 `i + 0`，循环外的 `x + 1` 仍生成。这类变异多半使循环无法结束，只能等到超时才检出。`delete` 不删除写入函数自身局部对象的赋值，也不删除接收局部对象地址、返回聚合或不返回的调用，避免变异体读取未初始化的栈内容。

`function` 至 `constant_one` 八组同样按需启用。`function` 跳过返回聚合和不返回的函数，函数体以字面量开头返回时不生成相同的值。`condition` 按条件构造选择分支，`&&` 和 `||` 的分支交由 `branch` 与 `logical` 处理。强制为真的循环条件常常使循环无法结束，这类变异在测试时限处检出。`call` 和 `call_result` 跳过返回聚合与不返回的调用，无返回值的调用由 `delete` 删除。`call` 像 `delete` 一样不处理接收局部对象地址的调用，`call_result` 不处理结果未被使用的调用。`assignment` 不处理 `++`、`--` 和存入字面量 `0` 的赋值，转换为 `char` 等类型的 `0` 也算，赋值写入的位置照常初始化，因此局部对象也参与。`parameter` 不改方法接收者 `self`，按值传递的结构体参数不经存储，也不参与。`constant_one` 沿用 `constant` 的除数和移位规则，原值已是 `1` 时不生成。同时选择 `constant` 时，`c+1`、`c-1` 或 `0` 已经给出的 `1` 不再重复。

这些变异在结果行中写作 `entry -> ret 0`、`if -> always true`、`loop -> always false`、`?: -> always true`、`case 3 -> never matches`、`call @f -> skip call, 0`、`call @f -> call, then 0`、`store i32 -> store 0` 和 `parameter -> 0`。`function` 的位置是函数定义，`parameter` 的位置是对应的参数声明。

`direction` 至 `boundary` 五组也按需启用。`<`、`<=`、`>`、`>=` 都降低为 `lt.s` 或 `lt.u`：`>` 和 `<=` 交换两个操作数，`<=` 和 `>=` 再对结果取反。`direction` 交换 `lt` 的两个操作数，因此 `<` 与 `>`、`<=` 与 `>=` 各自互换，与 `comparison` 的含等号边界和 `negate` 的取反都不重复。`==` 和 `!=` 没有方向，指针比较也参与。

`arithmetic_extra` 新引入的除法只用 `0` 以外的字面量作除数，带符号时还排除 `-1`，各目标都不会因此陷入。除数不是字面量的 `a - b`、`a * b` 不改为除法。`+`、`-`、`*` 的 IR 名称不含符号性，前端为源码运算记录类型是否无符号，新的除法据此取 `div.s` 或 `div.u`。`/` 改为 `%` 沿用原除法的两个操作数，只在原除法也会陷入时陷入。替换后与原运算相同时不生成，如 `x * 1` → `x / 1`。替换后成为恒等运算时，例如 `x + 1` → `x * 1`，循环中按上文规则不生成；同时选择 `constant` 时也不生成，因为它与 `constant` 的 `x + 0` 相同。`bitwise_extra` 沿用这两条规则，如 `x & 0` → `x ^ 0`。

`negate` 只改写结果作为值使用的关系比较和短路运算。结果直接用作 `if`、循环、`?:` 或 `&&`、`||` 左侧的条件时，取反与 `branch` 交换后继相同；作为 `!` 的操作数时，取反与 `unary` 去掉 `!` 相同；`==`、`!=` 的取反就是 `comparison` 的互换，`!` 的取反就是 `unary` 的去掉 `!`。这些情形都不生成。`&&` 和 `||` 的值是汇合块的参数，`negate` 在唯一读取它的运算处对这个操作数取反，值只传往其他块时不生成，例如作为 `?:` 的一侧。

`boundary` 只改整数比较和下标。比较的一侧是字面量、只读整型常量或带字面量的加减时不生成，下标是这几种形式时也不生成，这些位置由 `constant` 改写，例如 `i < n - 1`、`v[i + 1]` 和 `v[2]`。`==` 和 `!=` 的右操作数加 1 和减 1。关系比较只把 `lt` 的左操作数加 1，因为左操作数减 1 或右操作数加 1 等同于 `comparison` 的含等号边界，右操作数减 1 又与左操作数加 1 等价。下标移动一个元素，越过数组的读取结果取决于内存布局，测试要让被测范围两侧仍有元素，结果才在各目标上一致。

这些变异在结果行中写作 `lt.s -> swap operands`、`mul.wrap.i32 -> div.s.i32`、`and.i32 -> xor.i32`、`lt.s -> negate`、`&& -> negate`、`lt.s -> left + 1`、`eq -> right - 1` 和 `subscript -> index + 1`。`left` 和 `right` 指降低后的操作数，`a > b` 的 `lt` 是 `b < a`。`&&` 和 `||` 的取反报告在运算符的位置。

`logical` 的 `ignore left` 保留左操作数的求值和副作用，并让右操作数始终求值。右操作数是无副作用的字面量时，`ignore left` 与原表达式或短路互换等价，因此跳过。`ignore right` 沿用原短路条件，右侧执行时保留求值和副作用，再让汇合块收到 `&&` 的真值 1 或 `||` 的假值 0。忽略右操作数时跳过与原表达式或短路互换等价的候选，以及未使用的逻辑结果。互换 `&&` 与 `||` 同时改变短路条件和短路结果，用同一变异编号控制，与 `branch` 的单纯交换后继是两种变异。

`loop_jump` 在两个目标均存在且无需块参数时互换循环的 `break` 与 `continue`。无 `else` 的 `if` 分支在入口块以该跳转结尾时，还可生成 `fall through`，执行 `if` 后面的代码。将 `continue` 替换为 `break` 时采用源码位置最近的循环或 `switch` 出口。`switch` 自身的 `break` 跳过。对 `if (c) break;` 这类只有跳转的分支，若也选择 `condition`，将落空与 `always false` 合并为一个候选。删除最后一条可达退出路径的 `break` 或直接落到原跳转目标的 `continue` 变异跳过。

`string` 只选中 IR 中直接取字符串字面量地址的位置。数组的逐字节初始化和静态重定位沿用原字符串。每批至多创建两个内部只读对象，补零到各自替换的最长字面量长度。与替换相同的字面量跳过。字符串地址只被直接传给 `fail` 的第二或第三个实参时也跳过。日志把字符串变异写作 `string -> empty string` 和 `string -> other string`，报告字面量的位置。

```c
#test
#mutate[module bytes, comparison]
void compares_different_bytes(void) {
    assert(ccx_runtime_memcmp("b", "a", 1) > 0);
}
```

`ccx test MANIFEST --mutate` 自动枚举候选并把选择开关编入测试程序。它先执行原逻辑，再以独立进程验证各变异。测试进程在首次到达每个变异位置时立即写下到达记录，因此变异后崩溃、退出或超时的进程仍能确认执行过该变异。

| 结果 | 判定 |
| --- | --- |
| `KILLED` | 某个到达该位置的测试失败，括号内给出首个检出测试的原因：断言位置、`timeout`、`signal N`、`exit N`、在测试函数返回前退出，或与 `exit=` 不符。最近检出过同一函数变异体的测试先运行，其余测试按清单顺序，因此首个检出测试可能不是清单中的第一个。 |
| `SURVIVED` | 至少一个测试执行了该变异，所有参与判定的测试均通过。 |
| `UNCOVERED` | 所选测试在原逻辑中都没有到达该位置。 |
| `ERROR` | 测试框架故障：测试没有启动、结果记录损坏、变异运行未到达原逻辑已到达的位置，或者后续批次的原逻辑运行失败。 |

检出率为「检出数 ÷（检出数 + 存活数 + 未到达数）」。`ERROR` 不计入检出率，出现时命令以状态 2 结束。原逻辑运行失败时停止变异判定。结果行同时写入命令输出和 `build/test/run-*/mutation.log`。日志开头记录清单、目标、运行器、筛选模式、时限、所选测试及各自的变异范围和算子组，每行附带耗时，函数以 `模块名::函数名` 或 `类型::方法名` 显示。各测试的运行结果一致时，输出和日志中的判定及顺序与 `--jobs` 无关。

原逻辑和变异体都使用 `--jobs` 作为进程数上限。同一 IR 函数的变异体按编号依次判定，因为先运行哪个测试取决于前一个变异体的检出测试。不同函数的变异体同时运行。某个变异体等待的运行尚未结束时，空闲进程按当前的先运行测试，提前运行同一函数后续变异体可能需要的测试，离判定位置最近的先启动。判定只使用每次运行的结果，与运行结束的先后无关，提前运行的结果若与实际顺序不符就不采用，因此结果行和检出测试与逐个运行相同。结果行按编号输出，较早的变异体判定前，后续结果暂存。

变异运行的时限由原逻辑推导。每个测试取它在原逻辑运行中耗时的 K 倍，至少 200 毫秒，至多 `--timeout-ms`。原逻辑耗时包含测量当时的主机争用。变异体较多时，实际并行数可能高于原逻辑运行。K 由 `--timeout-multiplier=K` 指定，默认 10，为 0 时变异运行也使用 `--timeout-ms`。超过推导时限的运行以四倍时限复核一次，仍不超过 `--timeout-ms`，复核启动后也超时才记为 `timeout` 检出，此时是否到达变异位置以首次运行为准，因为繁忙主机上的复核可能还没执行到该位置。复核未在启动时限内启动时不能说明变异体的行为，记为 `ERROR`。若首次运行在到达变异位置前就已超时，复核使用完整的 `--timeout-ms`。复核降低负载波动造成误判的概率。复核运行的结果记录和输出写入 `result-测试编号-变异编号.retry` 及其 `.stdout`、`.stderr`。复核的次数和其中按时结束的次数随主机负载变化，只统计判定用到的运行，与进程数和提前运行而未用到的运行次数一起只写在 `mutation.log` 的 `Time:` 行。原逻辑耗时与运行时限一样从启动记录算起，不含进程启动，各次运行的启动都受 `--start-timeout-ms` 限制。

IR 的块数、操作数或 SSA 定义达到容量前会自动拆批。字符串替换还按全局对象数和只读数据段的剩余空间拆批。单个替换超出剩余空间时，诊断指出该字面量的位置。`--mutation-batch-size=N` 可设置每个测试二进制包含的变异数上限，`--min-mutation-score=PERCENT` 可为检出率设置门槛。[仓库字节模块测试](../../tests/native/bytes.ccx) · [算子组示例](../../tests/native/operators.ccx) · [按需算子组示例](../../tests/native/operators_batch1.ccx) · [第 2 批算子组示例](../../tests/native/operators_batch2.ccx) · [第 3 批算子组示例](../../tests/native/operators_batch3.ccx) · [变异测试设计](../design/native-tests.md)

变异编号按清单中全部 `#mutate` 范围统一枚举，与 `--filter` 和批次大小无关。相同的编译器、源码和目标输入下，同一编号始终指向同一处变异。`--filter` 只决定运行哪些测试，不含所选测试变异体的批次不编译。报告为每个批次记录编号区间和对应的测试程序，例如 `Mutation batch 2: IDs 6-10 (batch-2/suite)`。测试程序拒绝不属于本批次的编号，以退出状态 `125` 报告启动错误。
