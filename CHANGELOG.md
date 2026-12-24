# CCX 变更记录

发布前的变更记录在 `changes/` 下。

## v0.1.0（2026-12-08）

CCX 的首个正式版本。CCX 是可自举的编译器，接受带模块和结构体方法的 C 子集及文本 IR，按目标直接生成机器码或 WebAssembly，并用内置链接器生成可执行产物。此前已有的能力包括：

- 输出 Linux RV64、AArch64、x86-64 静态 ELF，macOS ARM64、x86-64 Mach-O，Windows x64 COFF 对象和 PE32+ 命令行程序，RV64 裸机 ELF 和 WebAssembly Core 1.0 模块。
- 语言提供模块、`impl` 结构体方法和 `#config` 目标配置。C 与文本 IR 共用验证器和后端，`-O1` 提供 SSA 常量传播、死代码清理和局部标量提升。
- 内置链接器可以链接 Clang 生成的 ELF 和 Mach-O 对象。
- 三个 Linux 目标和两个 macOS 目标都能从种子连续重建三代，Stage 2 与 Stage 3 字节一致。
- 模块构建按接口摘要缓存已解析的接口和对象。
- `ccx test` 运行 `#test` 原生单测和 `#mutate` IR 变异测试，`--coverage-map` 生成原生行和分支覆盖率。

本版本起提供 Linux x86-64、AArch64、RV64 和 macOS ARM64、x86-64 的发布包，包内附带全部目标描述，可用 `install.sh` 安装。下列条目中，#10 的三条"修复"是发布机制开发期间、首次发布之前已经修正的问题，使用者不会遇到。#13 的"修复"针对 0.1.0-rc.1 发布时公开 Release 的步骤。

### 构建驱动

- 新增：编译器提供 `ccx --version`，并按安装位置查找交叉编译所需的目标描述。（[#10](https://github.com/chinayangxiaowei/ccx/pull/10)，2026-12-08）
- 新增：发布工作流从通过自举验证的 Stage 3 生成五个平台的包，附带构建记录和校验和。（[#10](https://github.com/chinayangxiaowei/ccx/pull/10)，2026-12-08）
- 新增：安装脚本支持指定发布版本和安装前缀，验证新版本后原子切换命令链接并保留上一版本。（[#10](https://github.com/chinayangxiaowei/ccx/pull/10)，2026-12-08）
- 修复：同版本修复在独立目录完成，安装中断后可直接重试，补发旧版时保留默认安装版本。（[#10](https://github.com/chinayangxiaowei/ccx/pull/10)，2026-12-08）
- 修复：发布工作流使用创建草稿时返回的 Release，不再因 Release 列表稍后才出现新草稿而在公开前失败。（[#13](https://github.com/chinayangxiaowei/ccx/pull/13)，2026-12-08）

### 开发流程

- 新增：PR 通过变更片段记录用户可见的改动，发布时自动关联 PR 和合并日期。（[#10](https://github.com/chinayangxiaowei/ccx/pull/10)，2026-12-08）
- 修复：变更记录门禁保留已合并片段，并在正式发布时核对汇总内容。（[#10](https://github.com/chinayangxiaowei/ccx/pull/10)，2026-12-08）
- 修复：发布准备和发布 PR 会拒绝重用已有 tag 的版本，保留待汇总到下一版本的变更片段。（[#10](https://github.com/chinayangxiaowei/ccx/pull/10)，2026-12-08）

### 文档

- 改进：发布规则整理为 `docs/release.md`，补充维护者的发布步骤和仓库的发布保护设置。（[#11](https://github.com/chinayangxiaowei/ccx/pull/11)，2026-12-08）
- 新增：新增 `docs/plans/language.md`，记录语言的发展方向，以及对齐 C23、收紧编译期检查和引入 `span` 的分阶段计划。（[#14](https://github.com/chinayangxiaowei/ccx/pull/14)，2026-12-08）
