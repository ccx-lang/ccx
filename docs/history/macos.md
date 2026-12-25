# macOS ARM64 原生输出与自举计划

本文保留 macOS ARM64 的实现计划与验收记录。当前 ARM64 和 x86-64 macOS 目标均可从 CCX 种子重建。重建产物可直接把 C、CCX 模块和文本 IR 编译成 macOS 可执行文件。[当前自举流程](../design/compiler.md#macos-自举) · [对象与链接设计](../design/compiler.md#从机器码到可执行文件)

## 完成条件

- 首个目标包采用 `aarch64-macos-lp64`，复用 AArch64 选指与编码，提供 Darwin ARM64 调用约定和 Mach-O 对象及可执行文件输出。首轮验收覆盖当前自举源码使用的 C 子集和公共 IR。
- macOS 从种子重建只需要 CCX、仓库源码、目标描述和构建清单。由 CCX 内部完成指令编码、链接和本地 ad hoc 签名。产物通过 macOS 自带的 `dyld` 和 `libSystem` 启动和执行。
- 使用同一份源码依次生成 Stage 1、Stage 2 和 Stage 3。Stage 2 与 Stage 3 原始字节一致，两代产物通过目标语义回归。记录已测试的 macOS 版本和验收所需的环境。

## 1. 建立目标与对象格式的边界

- 在目标包模型里显式表达 ISA、ABI、平台与对象格式。现有三套 Linux 描述继续选择 ELF。目标格式、ABI 和部署版本参与对象兼容性检查及构建缓存标识。测试交叉加载同架构的 Linux 与 macOS 对象、缓存条目时的诊断和隔离。
- 将机器码生成结果中的节、符号和待修补位置交给格式层。共享调用、页相对地址和全局指针等修补操作，把 ELF 或 Mach-O 的类型号和序列化规则放在对应的格式实现里。保留现有的多目标指令黄金字节、重定位及 ELF 执行测试。
- 区分运行 CCX 的宿主平台和 CCX 输出的目标平台。`#config` 继续按目标选模块。宿主构建与交叉构建用明确的目标描述或清单选择运行时。

**验收**。同一 CCX 二进制继续加载三个 Linux 目标包。调整格式接口前后，比较固定输入的 ELF 字节。对缺少格式支持或格式不匹配的目标给出含目标和位置的诊断。

## 2. 生成可链接的 Darwin ARM64 对象

- 依据 Apple ARM64 ABI 补齐当前自举所需的整数、指针与聚合调用。先验证普通 `char` 的符号性、窄整数参数扩展、寄存器耗尽后的栈参数布局、`x18` 保留和 `x29` 帧记录。ABI 规则支持由目标配置选择。[Apple ARM64 ABI](https://developer.apple.com/documentation/xcode/writing-arm64-code-for-apple-platforms)
- 从 C 和文本 IR 生成 Mach-O `MH_OBJECT`。写出代码、只读数据、可写数据、BSS、符号及字符串表。按用例实现跨对象调用、页相对地址、全局指针与加数。先覆盖 `BRANCH26`、`PAGE21`、`PAGEOFF12` 和指针重定位，并验证配对、越界及对齐。[Apple Mach-O 格式定义](https://github.com/apple-oss-distributions/xnu/blob/main/EXTERNAL_HEADERS/mach-o/loader.h)
- 用 Apple `ld` 链接 CCX 生成的对象，初期用它验证对象格式、重定位和调用约定。用 Clang 生成对拍对象，双向链接验证结构体大小与偏移、栈实参、聚合返回和函数指针。

**验收**。单文件程序和跨模块程序在 Apple Silicon 上返回预期结果。覆盖两个语言入口，并验证 Clang 调用 CCX 函数、CCX 调用 Clang 函数。使用 `otool`、`nm` 或 LLVM 对象工具检查实际生成的节、符号和重定位。

## 3. 用 CCX 实现 Darwin 运行时

- 复用 [宿主运行时](../../runtime/host.ccx) 的诊断和缓存策略。用版本化绑定描述 `libSystem` 所需符号、系统类型布局和常量，通过 CCX 的 `extern "C"` 调用。先覆盖内存分配、文件读写、目录及权限、原子缓存发布、单调时钟、可执行路径和退出。
- 在 macOS 的自举清单中链接 Darwin 运行时。入口按 Darwin 装载约定传递 `argc` 和 `argv`，并从 `main` 返回退出状态。用系统链接器验证运行时对象和完整的编译器模块集合。
- 用同一套绑定支持宿主测试时，迁移 `host_platform.c` 剩余的平台包装。用 macOS 与 Linux 的宿主 `make check` 核对诊断、权限、缓存和路径行为后，再删除该文件。

**验收**。运行时用例覆盖空文件、缺失文件、读取失败、临时文件失败清理、缓存写入与命中及退出状态。用系统链接器链接生成的首个 macOS CCX，运行 C、模块和 IR 的端到端用例，并验证它仍能交叉生成三个 Linux 目标的 ELF。

## 4. 内置链接并直接生成 Mach-O 可执行文件

- 实现 CCX 自产 Mach-O 对象的多文件链接和 `MH_EXECUTE` 输出。校验未定义与重复符号、节和段的地址及权限，按部署版本写入入口及装载命令。
- 实现项目运行时所需的最小动态导入，以目标包中版本化、可审计的 `libSystem` 符号声明为输入。处理外部函数调用槽、全局地址及装载时绑定或重定位。用第 2 阶段的参考产物逐项检验 `dyld` 所需信息。[Apple 动态装载说明](https://developer.apple.com/library/archive/documentation/DeveloperTools/Conceptual/DynamicLibraries/100-Articles/OverviewOfDynamicLibraries.html)
- 生成可复现的段布局、符号顺序和映像 UUID，写入可由系统验证的 ad hoc 签名。签名覆盖最终写出的内容，测试修改受签名覆盖的字节后系统验证的结果。[Apple 构建 UUID 说明](https://developer.apple.com/documentation/technotes/tn3178-checking-for-and-resolving-build-uuid-problems) · [Apple Silicon 可执行文件签名要求](https://developer.apple.com/documentation/macos-release-notes/macos-big-sur-11_0_1-universal-apps-release-notes)

**验收**。CCX 的单次构建直接生成可运行的 Mach-O，追踪构建进程以核对外部工具调用。用 `otool` 核对装载命令与系统依赖，用 `codesign --verify --strict` 校验签名。验证跨文件调用、全局地址、BSS、错误重定位诊断和运行时导入。

## 5. 验收 macOS 自举

1. 固定源码、目标包、部署版本、模块顺序和初始种子的摘要。用种子构建 Stage 1，再用 Stage 1 构建 Stage 2、Stage 2 构建 Stage 3。
2. 在干净的目录重跑构建，对 Stage 2 和 Stage 3 执行 `cmp`，记录 SHA-256、文件头、动态依赖和签名检查结果。追踪独立重建时执行的进程，核对所用构建输入和平台依赖。
3. 用 Stage 2 和 Stage 3 跑 macOS 运行时、ABI、IR 与模块回归，并验证两代都可交叉生成三个 Linux 目标。记录平台、实际命令和结果，作为今后发布 macOS 种子的验收依据。

## 提交与验证

每个可独立验证的阶段分别提交，机械重构、目标实现、对应测试和设计更新按范围组织。每次提交前对拟提交内容运行完整的 `make quality`，同时运行该阶段新增的 macOS 验收。LLVM 和 Apple 工具链用于开发门禁与对拍。现有 Linux 原生覆盖率继续回归，macOS 原生计数输出按 [待办清单](../plans/todo.md#原生覆盖率) 跟踪。[门禁规则](../../AGENTS.md#提交门禁)

参考环境已验证 macOS 15.7.2、SDK 26.1 和 Apple Silicon 上的对象链接与签名检查。用 `xcrun clang -arch arm64` 编译参考对象，再用 `xcrun ld` 链接，产物运行返回 42，`otool` 显示 `MH_EXECUTE` 和系统 `libSystem` 依赖，`codesign --verify --strict` 通过。该记录用于第 2 阶段对拍。

## 实施记录

- `40403f6` 完成对象格式选择、AArch64 规则复用、Darwin ABI 与 Mach-O 对象输出。固定用例的三个 Linux ELF 与迁移前字节一致。原生 Mac 上由 Apple `ld` 验证跨对象地址和双向 ABI 调用。
- `ddac5bc` 将 Linux 宿主与 Darwin 绑定迁到 CCX，接通 macOS 自举清单。由 CCX 生成完整编译器对象，再由 Apple `ld` 链接的编译器通过 macOS 本机回归。
- `2eff4b3` 将函数容量从 512 增至 1024。Linux 的过渡种子由 `40403f6` 已验收的 AArch64 Stage 3 用该版本源码分别交叉构建。
- 内置 Mach-O 链接在 macOS 15.7.2 完成三阶段自举，两代后续产物字节一致并通过签名与运行回归。验证工具通过 Darwin 进程事件核对每轮重建，目标运行时依赖为系统 `dyld` 与 `libSystem`。Linux 静态与 Mach-O 目标继续由同一个 CCX 二进制生成。[验证命令](../design/compiler.md#macos-自举)
