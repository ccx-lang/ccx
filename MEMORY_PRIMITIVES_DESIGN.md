# CCX 受管堆与借用语法设计

本文记录受管堆的语法与平台接入方式。实现包含堆声明、所有者返回、控制流清理、共享与弱引用、`span` 借用、受管结构体字段和递归清理。macOS 提供宿主分配器及宿主 C 对拍，自定义分配器用例覆盖 Linux 和 Windows 的原生接口与 RV64 裸机启动。[语言演进计划](LANGUAGE_PLAN.md#当前优先项受管堆和借用) · [受管堆运行时](DESIGN.md#受管堆运行时)

## 声明、分配与借用

`heap T` 持有一份独占所有权，`shared heap T` 持有一份强引用，`weak heap T` 观察分配，`span T` 借用一段连续元素。声明沿用类型在前、名字在后的顺序。

```ebnf
owning-prefix   = "heap" | "shared" "heap" ;
heap-prefix     = owning-prefix | "weak" "heap" ;
heap-type       = heap-prefix element-type ;
allocation      = owning-prefix element-type identifier
                  ( "[" assignment-expression "]"
                  | "[" integer-constant-expression "]" "=" braced-initializer ) ";" ;
heap-local      = heap-type identifier [ "=" assignment-expression ] ";" ;
span-local      = "span" element-type identifier "=" assignment-expression ";" ;
span-parameter  = "span" element-type [ identifier ] ;
```

`element-type` 使用已有的普通类型说明符，允许限定词、结构体 tag 和 `typedef` 名。前缀只在当前语法允许类型说明符、且后面能开始一个元素类型时生效。若首个单词已经绑定到可见的 `typedef`，按原有类型名解析。`int heap;`、`obj.span`、模块名中的 `shared` 和普通的 `span(x)` 调用仍按普通名字处理。

声明符使用一个名字。`heap int *p` 会混淆句柄与指针声明符，首版要求先写 `typedef int *IntPtr;`，再写 `heap IntPtr p[n];`。这样元素仍可为普通指针，声明的 `p` 明确是句柄。

| 写法 | 含义 |
| --- | --- |
| `heap int data[n];` | 分配 `n` 个零初始化元素，由当前作用域中的 `data` 独占 |
| `shared heap int data[n];` | 分配元素并取得第一份强引用 |
| `heap int data;` | 声明空的独占槽，之后可接收拥有型返回值 |
| `shared heap int owner;`、`weak heap int observer;` | 声明空的强引用或观察引用 |
| `span const int view = data;` | 从命名对象借用只读元素，直到 `view` 所在块退出 |
| `int sum(span const int data);` | 在调用期间借用数据，调用方保留所有权 |

分配声明只用于自动局部对象，也可写在 `for` 初始化部分。每条分配声明只声明一个名字，采用一个长度后缀。接收既有值时采用初始化器，例如 `heap int data = make(8);`。字段只声明句柄类型，例如 `heap int data;`。返回类型也只写 `heap int`，长度来自实际返回的分配。普通的 `int data[8];` 仍声明定长数组。

`[n]` 只决定载荷长度。长度表达式求值一次，先检查非负及目标能表示的尺寸，再计算 `n * sizeof(T)`。已知无效长度编译时报错，其余尺寸错误在运行时陷入。零长度及分配失败产生空句柄。省略初值时，分配成功后将整个载荷置零。空句柄可用 `!data` 检查。`span_size(data)` 返回元素个数，空独占槽或空强引用返回零。`sizeof(data)` 返回句柄的 8 字节大小。

`heap const struct Pair items[2] = {{1, 20}, {2, 22}};` 和对应的 `shared heap` 声明接受普通数组的花括号初值。长度须是正的整数常量表达式。分配成功后，按已有的数组和字段初始化规则直接写入载荷，省略的元素和字段补零，过多初值在编译时报错。初值表达式在句柄变量绑定前求值，分配失败时跳过求值。

## 所有权与观察引用

赋值和初始化采用同一组规则。三种堆类型之间的转换要求元素类型匹配，包括元素限定词。

| 左侧 | 右侧 | 结果 |
| --- | --- | --- |
| `heap T` | `heap T` 的函数返回值 | 接收该分配并负责清理 |
| `shared heap T` | `heap T` 的可写局部槽或函数返回值 | 接管同一分配并建立第一份强引用。具名源槽变为空 |
| `shared heap T` | `shared heap T` 左值 | 取得一份新的强引用 |
| `shared heap T` | `shared heap T` 的函数返回值 | 接收返回的那份强引用 |
| `weak heap T` | `heap T` 或 `shared heap T` 左值 | 记录该分配的身份，强计数保持原值 |
| `weak heap T` | `weak heap T` | 复制观察引用 |
| `shared heap T` | `weak heap T` | 对共享且存活的对象取得强引用。空、失效或仍独占时得到空强引用 |

`heap int b = a;` 会留下两个看似独占的名字，首版拒绝这种写法。独占槽可以由 `return a;` 交给调用方，也可以赋给 `shared heap` 接管。返回具名所有者时转交当前引用并清空源槽，随后按原顺序清理其他局部对象。直接返回同类型的调用结果可以转发所有权。使用左侧类型转换时，先用对应的局部类型接收结果，再返回该局部变量。

管理类型的赋值作为独立语句。先求右值并取得新引用，再定位左侧、清理旧值并写入新值。共享自赋值也遵循这个顺序。首版拒绝把管理赋值嵌入条件运算、逗号表达式或连等赋值。任何替换都须等相应的借用结束。

堆句柄在条件位置转换为 `bool`。`if (observer)` 只观察分配当前是否存活，包括仍独占的分配。要访问载荷，先写 `shared heap T owner = observer;`，并检查 `owner`。弱引用自身不能取下标或借用。地址只在编译器生成的访问或借用内部解析。

首版句柄表和强引用计数由单线程访问。共享对象的强引用环须由程序拆开，可用弱引用表示回指。

```c
heap int make_data(unsigned count)
{
    heap int data[count];
    if (data)
        data[0] = 42;
    return data;
}

int first(span const int data)
{
    return span_size(data) != 0 ? data[0] : 0;
}

int demo(void)
{
    heap int data = make_data(4);
    if (!data)
        return 1;

    weak heap int observer = data;
    shared heap int owner = data;
    shared heap int acquired = observer;
    if (!acquired)
        return 2;
    return first(acquired);
}
```

## 访问与生命周期

- `data[i]` 访问第 `i` 个元素，支持现有的普通字段访问，如 `points[i].x`。编译器可以在同一基本块内检查已知的分配长度，并在独占转共享及共享复制时追溯该长度。访问时仍检查当前句柄和下标。裸指针加减、将句柄强制转换为裸指针，以及直接对受管载荷取地址均报错。普通裸指针声明和 C ABI 独立保留。
- `span T` 可从命名数组、命名独占槽、命名强引用或已有视图构造。可写视图可以转为同元素类型的只读视图。字符串字面量可以借给兼容的只读视图，长度按字面量的数组长度计算，包括末尾零字节。`span_sub(s, start, count)` 构造子视图，检查 `start <= len` 和 `count <= len - start`，并检查两项都非负。已知无效范围在编译期报错，`start == len` 时可以构造零长度视图。
- 局部视图必须初始化，绑定范围在该块中固定。视图只能作自动局部变量或形参，可传递给另一个接受视图的函数。借用期间不能替换或转交其根对象。直接传给 `span` 形参的借用在调用返回时结束，因此当 `grow` 接收视图并返回独占分配时，`data = grow(data);` 可以先借用、再替换。已有局部视图仍在借用时，这条赋值报错。
- 受管句柄及包含它们的结构体可作自动局部对象、结构体字段和返回值。堆类型及包含堆字段的结构体不能作形参。首版禁止静态受管对象、受管类型的普通数组、含受管字段的联合体、受管结构体的整体复制，以及把这些类型放进 C ABI 签名。带 `span` 形参或受管返回值的函数采用 CCX 模块接口并直接调用。
- 未写初始化器的局部结构体会将其受管字段置为空。普通字段沿用已有初始化规则。返回局部受管结构体或其受管字段时，转交被返回值中的全部所有权，源槽清空，未转交的字段仍参与退出清理。用拥有型返回值替换现有受管结构体时，先取得返回结果，再清理目标的旧值。
- 离开块时按声明逆序清理。包含受管字段的结构体按字段声明逆序清理，堆中的受管元素按下标逆序清理，最后归还载荷。普通块退出、`return`、`break`、`continue` 和离开作用域的 `goto` 都执行相应清理；跳入需要初始化的范围并跳过该声明时报错。

`foreach (value in values)` 对 `heap`、`shared heap` 或 `span` 建立一次借用，从前向后提供本轮元素。`foreach (i, value in values)` 同时提供从零开始的只读下标。元素绑定只在本轮作用域内有效。处理 `continue`、`break` 或 `return` 时，遵循现有的局部清理规则。循环控制内置于语句，首版提供这两种语法。

可运行的示例覆盖初始化、嵌套遍历和引用失效，也提供堆分配和遍历的性能对照。[示例与基准运行方式](README.md#受管堆示例)

## 分阶段验收

| 阶段 | 在 macOS 先验证的可观察结果 |
| --- | --- |
| 声明与下标 | 常量和变量长度使用相同句柄类型。验证长度只求值一次、零初始化、空分配、越界及错误声明位置 |
| 独占所有权 | 块退出、早返回、循环和跳转恰好释放一次。返回分配后由调用者清理 |
| 共享与弱引用 | 独占转共享前后观察同一对象。最后一份强引用释放后提升失败，槽位复用后旧观察引用仍失效 |
| 视图借用 | 数组与堆经 `span` 形参传入，调用前后所有权相同。局部借用阻止替换，调用结束后可替换 |
| 借用遍历 | 验证空范围、范围单次求值、元素写回、同一迭代地址复用、偏移下标越界和离开循环时的清理 |
| 受管结构体 | 局部结构体和其字段跨模块返回。原值替换及部分返回时只释放仍由原对象持有的字段。通过自定义分配器核对逆序清理，核对暖缓存产物和运行结果 |
| 宿主 C 投影 | 从同一份已验证的 IR 生成 C。用 Clang 编译，比较逆序清理、弱引用失效、越界陷入和普通 C 聚合 ABI 的执行结果 |

前端记录元素类型、所有权类别和清理边；向运行时传递内部句柄。使用堆原语的接口要保留这些类型信息，宿主 C 投影也须保留相同清理与范围检查。源码级语义完整后再做跨目标验证、自举和 PR 门禁。

macOS 构建清单用 `link runtime.heap_abi` 引入编译器调用的堆运行时，用 `link runtime.heap_hosted` 引入宿主分配器，并将 `runtime.heap_clear` 指向调用 libSystem `memset` 的实现。自定义分配器的构建清单用提供 `__ccx_heap_resize` 的模块替换宿主分配器，也可以选用独立的按字清零实现。普通源码可通过受管类型使用分配与借用，`extern "C"` 不能声明内部地址解析符号。[macOS 清单](tests/language/managed_heap_macos.build) · [源码回归脚本](tests/language/managed_heap_macos.sh)

裸机的启动代码、链接布局和设备访问可以使用普通静态存储、裸指针、`volatile` 和链接器提供的符号。`span` 从普通数组借用时不调用堆分配器。启用受管分配时，平台通过构建清单为 `runtime.heap_abi` 提供 `__ccx_heap_resize`，并在第一次分配前准备好分配器。当前全局句柄表须由单线程访问，内核的中断处理程序或其他 CPU 若要访问同一张表，需要额外的并发设计。[分配器接口](DESIGN.md#受管堆运行时)

同一份自定义分配器夹具用于三个 Linux 目标、Windows x64 PE 和 RV64 `virt` 裸机。它检查分配失败、跨模块的受管结构体返回、`span` 借用、弱引用过期和逆序释放。WebAssembly 回归使用数组支持的局部 `span` 验证 32 位指针布局及越界陷入。当前 WebAssembly 后端的间接调用和聚合 ABI 限制了堆运行时与 `span` 形参。[分配器夹具](tests/language/managed_heap_allocator.build) · [裸机清单](tests/virt/managed_heap.build)
