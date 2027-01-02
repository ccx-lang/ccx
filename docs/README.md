# 文档索引

根目录的 [README.md](../README.md) 介绍项目、构建和用法，[AGENTS.md](../AGENTS.md) 是协作规范，[CHANGELOG.md](../CHANGELOG.md) 是变更记录。文档的存放位置和写法见 [AGENTS.md 的「文档」一节](../AGENTS.md#文档)。

| 文档 | 性质 | 内容 |
| --- | --- | --- |
| [reference/language.md](reference/language.md) | 参考 | CCX 语言的源码语法与语义 |
| [reference/keywords.md](reference/keywords.md) | 参考 | 正在使用和尚未使用的关键字、已退役的拼写和上下文词 |
| [reference/text-builder.md](reference/text-builder.md) | 参考 | 文本构建器、缓冲区和数字转换的用法 |
| [reference/name-table.md](reference/name-table.md) | 参考 | 名称的查找、插入和存储寿命 |
| [design/compiler.md](design/compiler.md) | 设计 | 编译器总体设计：数据流、IR 契约与优化、目标描述、对象与链接、自举、模块构建、受管堆运行时、覆盖率和开发门禁 |
| [design/meta.md](design/meta.md) | 设计 | 贯穿前端、IR、MIR 和产物的元信息结构 |
| [design/managed-heap.md](design/managed-heap.md) | 设计 | 受管堆的语法与平台接入 |
| [design/native-tests.md](design/native-tests.md) | 设计 | 原生单元测试与 IR 变异测试，含尚未归档的迁移顺序 |
| [plans/language.md](plans/language.md) | 计划 | 语言演进计划 |
| [plans/heap-references.md](plans/heap-references.md) | 计划 | 堆对象的声明、成员访问与形参，以及 `const` 向下传递的规则和依据 |
| [plans/optimization.md](plans/optimization.md) | 计划 | 分层优化计划，后半部分是尚未归档的实施记录 |
| [plans/freestanding-wasm.md](plans/freestanding-wasm.md) | 计划 | 平台库、裸机与 WebAssembly |
| [plans/evolution.md](plans/evolution.md) | 计划 | 编译器自身的迭代计划和过渡种子记录 |
| [plans/tensor-gpu.md](plans/tensor-gpu.md) | 计划 | 张量与 GPU 领域扩展的独立提案 |
| [plans/todo.md](plans/todo.md) | 计划 | 待办清单 |
| [history/meta-migration.md](history/meta-migration.md) | 历史 | meta 容器的迁移计划，已完成 |
| [history/macos.md](history/macos.md) | 历史 | macOS ARM64 原生输出与自举计划，已完成 |
| [history/test-build.md](history/test-build.md) | 历史 | 测试构建与发布隔离计划，已完成 |
| [release.md](release.md) | 流程 | 版本号、变更记录和发布步骤 |
| [ci.md](ci.md) | 流程 | CI 测试矩阵、检查分类与放置、本机性能门禁 |
| [../.agent-control/github/ccx-rules.md](../.agent-control/github/ccx-rules.md) | 流程 | CCX 的协作规则：共同约定，以及开发主管、实现者和审核者各自的规则 |
| [../.agent-control/github/README.md](../.agent-control/github/README.md) | 流程 | 协作工具的安装、部署和更新。同一目录下还有各角色的流程、命令步骤和监听说明 |
| [collaboration/](collaboration/README.md) | 流程 | 已停用的旧协作规则和空闲提示，新工具试用结束后删除 |
