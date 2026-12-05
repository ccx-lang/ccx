# CCX

CCX 是一个可自举的编译器，接受带模块和结构体方法的 C 子集及文本 IR。目标包定义指令编码、选指、ABI 和平台约定。CCX 直接生成机器码，并以内置链接器生成 Linux 静态 ELF、macOS Mach-O 和 Windows PE32+。

| 输出平台 | 目标 |
| --- | --- |
| Linux 静态 ELF | `riscv64-linux-lp64`、`aarch64-linux-lp64`、`x86-64-linux-lp64` |
| macOS Mach-O | `aarch64-macos-lp64`、`x86-64-macos-lp64` |
| Windows x64 COFF 对象和 PE32+ 命令行程序 | `x86-64-windows-llp64` |

在仓库根目录运行以下命令，构建宿主版并将普通 C 子集示例编译成 RV64 Linux 程序。

```sh
make
./ccx --target=riscv64-linux-lp64 --emit=exe tests/compile.c -o build/example-rv64
qemu-riscv64 build/example-rv64
```

示例返回 42。在 RV64 Linux 上可直接执行 `build/example-rv64`。在 Apple Silicon macOS 上改用 `--target=aarch64-macos-lp64` 生成原生程序。宿主版通过 `make` 使用宿主 C 工具链构建。从可运行的 CCX 种子开始，可由 CCX 自己编译和链接各代编译器。

从 macOS 或 Linux 交叉编译 Windows x64 命令行程序时可运行 `./ccx --target=x86-64-windows-llp64 --emit=exe tests/compile.c -o build/example.exe`。将 `--emit=exe` 改为 `--emit=obj` 可生成 COFF 对象。[Windows 对象与链接](DESIGN.md#windows-x64-coff)

## 文档

- [语言参考](LANGUAGE.md) 提供可运行的模块示例、语法、类型、方法、目标配置和 C ABI。
- [编译器设计](DESIGN.md) 说明 IR、优化策略、目标描述、链接及各平台自举流程。
- [用 QEMU 测试](DESIGN.md#用-qemu-运行-linux-目标测试) 说明如何运行 Linux 目标回归、原生变异测试和完整门禁，以及如何在 macOS 上准备容器。
- [迭代记录](EVOLUTION.md) 和 [macOS 计划](MACOS_PLAN.md) 记录语言迁移与原生输出的实施过程。
- [待办清单](TODO.md) 记录后续能力。[协作指南](AGENTS.md) 说明验收和提交门禁。
- [GitHub 合并门禁](DESIGN.md#github-合并门禁) 说明 Pull Request 审核和 CI 检查。

## 开源许可

Copyright 2026 The CCX Contributors.

本仓库采用 Apache License 2.0（`Apache-2.0`）。完整条款见 [LICENSE](LICENSE)。
