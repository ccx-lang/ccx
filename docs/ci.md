# CI 测试矩阵

目标为 `main` 的 Pull Request 和合并队列会触发 [CI](../.github/workflows/ci.yml)。CI 每周六 09:00 UTC 还对 `main` 完整运行一次，也可用 `gh workflow run ci.yml --ref BRANCH` 对任意分支手动运行。GitHub 的 macOS arm64 runner 容量不足，PR 的 macOS 任务常常排队数小时，最后因拿不到 runner 被取消，PR 因此无法合并。2026-12-22 起，PR 和合并队列不运行 macOS check、macOS 的自举和原生单测任务以及发布演练，这些任务只在每周运行和手动运行中执行。macOS 上的问题在本机开发和审核时解决：实现者提交前运行 macOS check，PR 改动 Mach-O、macOS 使用的运行时和目标描述或 `bootstrap-macos.ccx` 时，审核者运行 macOS 自举和 x86-64 完整原生单测，见[在本机验证 macOS](design/compiler.md#在本机验证-macos)。每周运行在 GitHub 的环境中复查 `main`，对 CI 的 macOS 任务本身的改动也由它验证。没有 Mac 可用时才手动运行。每周运行失败时，GitHub 通知最后修改定时设置的人，修复另提 PR。Change record 只在 PR 和合并队列中运行。推送到 `main` 不触发 CI：Ruleset 要求分支与 `main` 同步后才能合并，且没有绕过者，合并后的树就是 PR 中测试过的树。关闭这项要求或增加绕过者时，恢复 `push` 触发。同一分支有新推送时，CI 取消旧的运行。CI 调用可复用的 [Bootstrap](../.github/workflows/bootstrap.yml) 工作流重建被测提交。[Bootstrap each commit](../.github/workflows/bootstrap-commits.yml) 需要手动运行 `gh workflow run bootstrap-commits.yml --ref BRANCH -f head=BRANCH`，`--ref` 让它使用分支上的工作流。它对分支相对 `main` 新增的 1 到 20 个提交逐一运行 Bootstrap 的五个任务。修改工作流、开发门禁或自举验证工具时，同步更新本文件。

`gh workflow run bootstrap-commits.yml --ref BRANCH -f head=BRANCH -f x86-allocation=true` 只运行原生 x86-64 Linux 的分配评估，以 `--ref` 对应的提交为固定输入。该入口用同一份源码和宿主编译器对照无分配、R13/R14 分配及附带目标专用直接复制规则的三档。它执行 SysV 互链与各档的 `-O1` 三代自举，分别对相邻的两档配置做整数负载配对计时，并上传代码节大小、原始样本与筛选理由。 [评估脚本](../tools/benchmark_x86_allocation.sh)

加上 `-f x86-allocation-platform=macos` 可在 Intel macOS 上执行三档评估。各档运行 SysV 探针并核对 `-O0` 产物，候选档分别和基准档双向互链。三档的 `-O1` 冷自举覆盖进程追踪、签名、依赖、两代正反例及种子对拍。常规 PR CI 继续运行完整的 Stage 3 回归。整数负载在同一 Intel 宿主上完成三组直接配对，无分配档分别与两个候选档对照，两个候选档再彼此对照。[macOS 自举脚本](../tools/bootstrap_macos.py)

加上 `-f x86-allocation-platform=windows` 会用同一份 CCX 交叉生成三档 Win64 COFF 和 PE，并在 Windows x64 上执行。各档核对 `-O0` 对象字节，用 Win64 调用和 `RtlVirtualUnwind` 探针验证保存寄存器、栈指针与返回地址，候选与基准双向互链。九个整数负载先与 `-O0` 校验值对照，再做三组直接配对，记录线程 CPU、进程 CPU、墙钟和峰值工作集。Windows 采样记录宿主 CPU 空闲比例和物理内存用量，剔除内存用量达到 90% 或缺少 CPU 计时的配对。[交叉构建](../tools/build_win64_allocation.sh) · [原生评估](../tools/benchmark_win64_allocation.py)

## 目录

- [本机性能门禁](#本机性能门禁)
- [测试目录](#测试目录)
- [检查分类与放置](#检查分类与放置)
- [当前任务矩阵](#当前任务矩阵)

## 本机性能门禁

`make performance` 从 git 修订号构建编译器，逐个用例判定候选相对基线的速度，并测量编译时间和编译器自身的代码体积。候选默认取工作区内容（按 `git add -A` 的结果），基线默认取 `HEAD`；工作区与 `HEAD` 相同时基线取 `HEAD^`。每份记录衡量一个提交相对其父提交的变化。

```sh
make performance
make performance BASE=REV CANDIDATE=REV PERF_ARGS='--case vm'
```

工具用 `git archive` 导出各修订号的被测 tree，以 `make ccx` 构建宿主编译器，再用它以 `-O1` 编译该树的自举清单，之后的构建和计时都使用得到的编译器。基准清单中 `benchmarks/` 和 `tests/` 下的负载取自运行门禁的树，运行时模块和目标包取自各编译器自己的树，因此两边测量同一份负载。布局试验复制负载分片时保留其原始内容，填充函数只写入主模块。冻结基准 `9f8c980` 是 [performance_build.py](../tools/performance_build.py) 中的常量，修改它需要单独的 PR。导出的树、编译器和每次运行的报告保存在 `build/performance/`。

冻结版编译器用 `9f8c980` 的原始源码构建。编译时间和体积比较共用一份输入：重新导出该版本，并应用 [冻结源码补丁](../benchmarks/frozen-source.patch)。补丁的 SHA-256 与冻结被测 tree 一起决定迁移源码的缓存目录。计量前，门禁用冻结版、基线和候选编译器各试编 `-O0` 与 `-O1`。补丁无法应用或试编失败时，门禁退出并提示更新补丁。试编生成的基线和候选 `-O1` 产物也用于体积比较。

会让候选编译器拒绝冻结源码的语义变化，先在独立 PR 更新补丁。补丁只做等价迁移，例如调整限定符或补显式转换。用冻结版和当前 `main` 的编译器，在 AArch64 macOS 与 Linux 目标上分别以 `-O0` 和 `-O1` 编译原始及迁移后的源码，并逐字节比较对应产物。冻结修订号、冻结版编译器的构建输入和历史记录沿用原样。

用例共 35 个：11 个默认整数负载、7 个扩展用例、[integer_variants.ccx](../benchmarks/integer_variants.ccx) 中的 14 个矩阵、模板计算、细循环和前置块内核，以及 [struct_copy.ccx](../benchmarks/struct_copy.ccx) 中的 3 个聚合用例。聚合用例分别测量 48 字节结构体逐字段赋值、104 字节结构体循环赋值，以及 104 字节结构体按值传参和返回。规模写在 [performance_gate.py](../tools/performance_gate.py) 中。所有用例用线程 CPU 计时，进程启动不计入。基线单次内核计算不足 1 ms 的用例判为无法判定。用例、规模、布局数和轮数只能在单独的 PR 中调整。

判定按以下步骤进行：

1. **布局。** 每个修订号用同一种子构建 8 种布局，布局 0 不加填充。其余布局加两层填充：
   - 清单最前面加入模块 `aaa.layout_pad`，它链接在程序代码之前。含对齐循环的目标文件保持原有的行内偏移，所以这层填充让后面的代码整行移动，改变页内位置和缓存组。
   - 每个负载模块在模块行和导入之后插入导出函数 `AAA_pad_N`。同一目标文件内的函数按链接名排列，这个名字排在模块函数之前，使它之后、第一个含对齐循环的函数之前的函数按单条指令移动。工具从 `--meta-map` 读取实际地址，核对填充函数排在各模块最前，并在报告中记录各模块代码的实际偏移。
   - 两层填充都无法移动含对齐循环的函数内部，其中的位置由函数本身的代码决定，所以这些函数内部的位移按代码效应计入结论。
   - 工具要求各布局的入口偏移互不相同。某个布局与之前的布局重合时，换一组程序填充重建，最多 16 次。
   - 计时前把基线、候选、历史版本、环境对照和 C 参考的产物硬链接到等长的可执行路径，同时作为 `argv[0]`。编译计时也使用等长的编译器、清单和输出路径。每个配对共用同一份环境，从布局种子派生一组按 16 字节对齐的环境填充长度，按布局和轮次轮换。换布局复测从 `confirmation_seed` 派生另一张长度表。报告的 `settings.stack_padding_bytes` 和 `settings.confirmation_stack_padding_bytes` 分别保存两张表，每个配对记录本次所用长度，单配对补测沿用原长度。
2. **交错运行。** 每轮把每个用例的每种布局各运行一次，单元之间以及单元内基线与候选的先后都随机排列，共 3 轮。工具同时运行多个单元，默认至多为性能核心数的一半，且不超过 4 个，`PERF_ARGS=--jobs N` 可以改变这个上限，取值写入记录的 `settings`。每个单元的各个产物由同一个工作线程先后运行，一轮的每个单元都得到一对有效配对后才开始下一轮。布局 0 的单元另外运行 C 参考：由基线编译器把同一套内核投影为 C，再以宿主 Clang `-O2` 构建。所有产物的校验值必须一致。
   - 每个样本重复运行程序至少 200 ms，取各次的平均值。预热时单次内核不足 10 ms 的用例，各次运行波动较大，样本至少运行 1.2 秒。
   - 测量期间，采样线程按固定间隔读取整机 CPU 计数，Darwin 上每 1.2 秒一次，其他系统每 250 ms 一次。Darwin 每秒才更新一次 CPU 计数，所以不逐个样本读取。每个配对按它开始前的最后一次读数到它结束后开始的第一次读数之间的整机空闲率判定，低于 30% 或计数没有更新时排除。空闲率按整机计算，门禁自己同时运行的单元也算作占用。
   - 被排除的配对放回本轮队尾重测，其余检查排除的配对也一样，有效配对全部保留。每次读数后，工具按最近一个间隔的空闲率，加回门禁自己在这个间隔内平均运行的单元数，估算宿主还能容纳几个单元：每个单元占用一个 CPU，整机仍须留出 30% 空闲。容纳数少于当前上限时少开单元，一个也容纳不下时暂停开始新单元，直到最近 10 秒内没有门禁单元运行、平均空闲率至少能容纳一个单元，再按容纳数恢复。工具在暂停和恢复时输出提示。门禁不会结束或暂停其他程序。
   - 从第一个配对被排除、工具第一次暂停或开始为整项重测等待空闲这三者中最早发生的一刻算起，所有重测共用 1 小时期限。到期时仍有测量未完成，工具停止并判为无法判定，列出当前占用 CPU 最多的其他进程，提示等宿主空闲后重跑。
   - 样本各次运行的平均墙钟时间超出进程 CPU 时间的部分，大于 5 ms 与 CPU 时间的 5% 中较大的一个时，说明进程曾被挤下 CPU，排除所在配对。安静宿主上的超出部分是进程启动开销，约 1–3 ms。
   - 换页筛选沿用 [benchmark_pair.py](../tools/benchmark_pair.py)，按单元检查。
   - 基线与候选的 8 种布局产物分别逐字节相同时，跳过全部用例的运行计时和环境对照，总结论由编译时间和体积决定。报告和记录仍列出各历史修订号及对应的用例，状态为 `neutral`，原因记为 `candidate images match base (no timing)`。只要有一种基线与候选的布局产物不同，就按下述规则比较历史版本。换布局复测时，如果基线与候选在新布局中分别逐字节相同，跳过两者的复测并记为无变化。`PERF_ARGS=--measure-identical` 可强制为各版本单独计时。
3. **逐用例判定。** 以候选耗时除以基线耗时的对数为配对比值，每种布局取截尾平均，再对各布局的平均值两端各去掉 20%（8 种布局时最高和最低各一种），按 Yuen 截尾 t 分布求 95% 置信区间。个别布局因代码位置特别快或特别慢时，不会把区间撑宽到掩盖其余布局一致的变化：压力测试中 PR #126 的 vm 有 7 种布局慢约 1%、1 种因位置慢 10%，不去掉两端时区间为 [−0.46%, +4.97%]，判为无变化。区间下界大于 0 为变慢；区间上界小于 0 且效果至少提速 1% 为变快；其余为无变化。有效布局少于 6 种（每种至少 2 对有效样本）时无法判定。只按同一布局内各轮之间的差异折算，区间半宽超过 1% 时，这次运行排除不了变慢，本应判为无变化的用例改判为无法判定。各布局之间的差异来自代码位置，不计入这一项，所以位置敏感的用例仍按平均效果判定。安静的 M1 Max 上以 4 个单元同时运行时，这一半宽不超过 0.8%：多数用例约 0.2%，访问内存最多的 `hashmap` 为 0.6%–0.75%，单个单元运行时为 0.2%。
   - 采样器漏判的个别受干扰配对也会把半宽推过 1%：截至 2026-12-22，记录中判为噪声超限的 4 项比较，都是一个配对偏离所在布局 10%–14%，去掉它后半宽只有 0.16%–0.42%。因此，判为噪声超限的比较（用例对基线、对历史最快版本或环境对照），若只有一个配对偏离所在布局的中位数超过 5%（只看至少有 3 个有效配对的布局），且去掉它后半宽不超过 0.5%，就把它标为排除，原因记 `outlier`，所在单元再测一次，然后重新判定全部比较，最多两遍。补测同样经过上述负载检查，受同一个 1 小时期限约束。噪声分布在多个配对上时，单配对补测不适用。首测和复测的数据适用同一规则。
   - 单配对补测后仍因噪声超限或有效布局不足而无法判定时，工具按原布局将该比较重测完整 3 轮，只运行该比较的两个产物。连续两次未受干扰的重测都能判定且结论一致时，采用较新的一次。最多计 4 次未受干扰的重测，仍不能得到一致结论时保持无法判定。旧结果留在记录的 `voided` 中，原始样本留在报告。
   - 每次整项重测前，工具等待连续 30 秒的采样区间均有足够空闲 CPU 容纳计划并发数。计划并发数以 `--jobs` 和宿主全空闲时能容纳的单元数为上限。计时宿主至少需要两个 CPU，才能运行一个单元并留出 30% 空闲。重测中因整机负载降并发或出现被采样器排除的配对，本次作废且不计次，重新等待空闲。等待和测量共用上述期限。
4. **复测。** 判为变慢或变快的用例，由工具换新种子重建布局再测 3 轮，只用新数据重新判定。两次结论一致才成立，复测能判定但结论不同时判为无变化。复测噪声超限时按第 3 步重测该比较。各布局既有低于 −1% 又有高于 +1% 的用例标为位置敏感，这只是提示。
5. **环境对照。** 每轮把基线各布局的产物与逐字节相同的副本配对运行 `fib`。对照因噪声超限或有效布局不足而无法判定时，按第 3 步单独重测对照。对照判为变慢或变快时，等到同样的空闲条件后，将该轮对照和全部用例一起重测，最多计 2 次未受干扰的整轮重测。对照最终未通过时，整次运行无法判定。
6. **历史最快版本。** 每个用例沿 `origin/main` 的主线找出最后一份记录该用例确认提速、且总结论为 `faster` 的提交，没有时取冻结基准，与基线相同时只比较一次。需要计时时，该版本的产物与候选在同一单元内配对，判定和复测方法同上。候选与历史版本的 8 种布局产物分别逐字节相同时，历史报告列为无变化，换布局复测也按此规则处理。历史版本与基线的 8 种布局产物分别逐字节相同时，复用候选对基线的最终结论，包含换布局复测结果。报告和记录保留历史修订号，原因记为 `same images as base`。候选比任一用例的历史最快版本确认变慢时，总结论为变慢。
7. **编译时间。** 冻结基准、基线和候选编译器各以 `-O0` 和 `-O1` 冷编译应用补丁后的冻结源码，每档交错 12 轮，取进程 CPU 时间。与计时单元相同，每轮的各个编译器由同一个工作线程按随机顺序先后编译，并发上限为 `--jobs`，每个工作线程使用自己的输出目录。一轮编译作为一个单元，按第 2 步的整机空闲率、墙钟时间与进程 CPU 时间之差和换页情况决定是否排除并补测。M1 Max 上以 4 个单元并发冷编译时，测到的墙钟超出进程 CPU 时间最多为 2.6%（12.9 ms）。单次变化为候选对基线，累计变化为候选对冻结基准。`-O0` 和 `-O1` 的两项变化都不得确认变慢。某档判为变慢时，工具对该档再交错测 12 轮，只用新数据重新判定，两次都变慢才成立。`-O0` 或 `-O1` 的单次变化区间上界小于 0、效果至少提速 1%，且累计变化未变慢时，该档判为提速，同样再测 12 轮，两次都提速才成立，否则该档按未确认通过。这两档任一项的区间半宽超过 2% 且未判为变慢时，首测和复测都按第 3 步等待空闲并整档重测，每次 12 轮。安静的 M1 Max 上的区间半宽不超过 1.3%。拆分出 `-O2` 后，只有确认提速的 `-O2` 产物才可放宽其编译时间：单次的区间上界不超过 +2%，累计的不超过 +5%。
8. **体积。** 比较基线和候选编译器以 `-O1` 试编同一份迁移后冻结源码所得的代码节字节数。减少至少 1% 且编译时间未变慢为 `size_o1`，有所减少但不满足条件为 `size_local`。

总结论按表中顺序取第一项满足的结论，只有环境对照未通过时直接判为无法判定。直接运行 `python3 tools/performance_gate.py` 得到下表的退出码。`make performance` 在工具以非零状态退出时一律返回 2，结论以输出和报告为准。输出逐项列出用例的结论、效果、区间和原因，以及正式计时中被排除并重测的配对数及各项原因。因噪声超限、编译计时噪声超限或环境对照未通过而无法判定时，输出同样列出当前最忙的其他进程和重跑建议。

| 退出码 | 结论 | 条件 |
| --- | --- | --- |
| 1 | `failed` | 负载崩溃、超时或校验值不一致，不写记录 |
| 1 | `slower` | 任一用例相对基线或历史最快版本确认变慢 |
| 4 | `compile_slower` | 任一档位的编译时间超出允许范围 |
| 2 | `unreliable` | 环境对照未通过、噪声超出上限、宿主繁忙到 1 小时内测不完、内核不足 1 ms、修订号无法构建，或缺少 `origin/main` |
| 0 | `faster` | 至少一个用例确认提速 |
| 12 | `compile_faster` | 用例没有变化，`-O0` 或 `-O1` 的编译时间确认提速至少 1% |
| 10 | `size_o1` | 速度没有变化，编译器代码节减少至少 1% |
| 11 | `size_local` | 速度没有变化，编译器代码节有所减少 |
| 3 | `neutral` | 速度和体积都没有变化 |

| 分支 | 可以提交和推送的结论 |
| --- | --- |
| `perf/` | `faster`、`compile_faster`、`size_o1` |
| `size-opt/` | 只在本地提交，从不推送 |
| `release/` | 不检查 |
| 其他分支 | `faster`、`compile_faster`、`size_o1`、`size_local`、`neutral` |

标题类型为 `perf` 的提交无论在哪个分支，结论都须为 `faster`、`compile_faster` 或 `size_o1`，`release/` 分支除外。提交钩子运行时还没有提交说明，这一项由推送钩子和 CI 检查。

默认运行（候选取工作区且未指定 `--case`）正常结束后，工具把记录写入 `performance/records/<UTC 时间>-<被测 tree 前 12 位>.json`。被测 tree 是提交 tree 去掉顶层 `performance/` 目录和各级 `.md` 文件后的 tree，工具、钩子和 CI 都按它比较，因此记录与改动放在同一个提交里不会改变被测内容，`make quality` 和 `make check-macos` 的通过记录也按被测 tree 登记。记录包含结论、分支、基线提交与被测 tree、候选被测 tree、宿主、种子、各产物每种布局的入口与模块内偏移、每个用例每种布局的逐对耗时、复测、对照、历史对比、编译时间、体积和各编译器的摘要，不含绝对路径。报告和新记录的 `frozen.patch_sha256` 记录冻结源码补丁的摘要。旧记录缺少该字段时仍有效。本机的 `build/performance/run-*/report.json` 另外保留每个配对的逐次样本、所在窗口的空闲率和排除原因。首次中断后，工具等待已经开始的负载结束，以 130 退出。报告保留退出时已完成的配对，不写性能记录。再次中断可以结束等待。

确定基线和候选 tree 后，门禁立即保存初始 `report.json`，其中 `interrupted` 为 `true`，`verdict` 和 `record` 为 `null`。正常结束、响应 Ctrl-C 或报告可预期的错误时，工具用最终报告原子替换它。报告先写到同目录的临时文件，写完才替换。写入中断时，后续运行只读取上一次完整保存的报告。`attempts` 收录基线和候选 tree 都相同的其他运行中已经保存的报告，按运行目录名排序。仍在进行或终止前未能保存最终报告的运行会显示初始报告的状态。这个条目记录的是读取时尚无最终结果的尝试，只用于回顾，对计时和判定没有影响。

改动 `src/`、`targets/` 或 `runtime/` 的每个提交都要带上以父提交为基线、以自己为候选的记录，有多份时以最新的一份为准。记录只增不改，未通过的尝试也随后续提交入库：同一基线和候选 tree 的其他运行，包括中断、失败和只测部分用例的运行，都列在报告和记录的 `attempts` 中，其中写过记录的尝试，记录要与决定结论的记录一起提交，否则钩子和 CI 拒绝。分支中最后一个改变产物的代码提交必须包含历史对比，其余提交可以用 `PERF_ARGS=--skip-history`。以决定结论的记录为准，`settings.identical_images` 为 `true` 表示产物相同，为 `false` 或字段缺失时按产物改变处理。分支中所有代码提交的产物都相同时，可以全部跳过历史对比。负载和门禁工具（`benchmarks/`、基准清单引用的测试模块、`tools/performance_*`、`tools/benchmark_pair.py`、`tools/benchmark_loops.py`、`tools/benchmark_bootstrap.py` 和 `tools/hooks/`）的改动不能与代码改动放在同一分支。rebase 后各提交的被测 tree 改变，需要重新运行。修改提交（`git commit --amend`）时，pre-commit 也接受以 `HEAD^` 为基线的记录，推送时则按实际的父提交检查，所以应先 amend，在工作区与 `HEAD` 相同时运行 `make performance`（基线自动取 `HEAD^`），再 amend 加入记录。

`tools/hooks/pre-commit` 检查暂存的改动，`tools/hooks/pre-push` 检查推送分支从与 `origin/main` 的分叉点起的每个提交，并拒绝合并提交和 `size-opt/` 分支。浅克隆与 `origin/main` 没有共同历史时，钩子提示运行 `git fetch --unshallow origin`。CI 的 Change record 任务用 PR 基线修订版中的检查工具运行同样的检查，分支无法放宽评判自己的规则，基线还没有该工具时使用分支自带的版本，见 [performance_records.py](../tools/performance_records.py)。

在 Apple M1 Max 上以 4 个单元同时运行，35 个用例在不含历史对比时实测约 3.7 分钟，其中编译计时约 15 秒，每个复测用例约多 5 秒，需要计时的历史对比约使计时部分增加一半。`--jobs 1` 的约 12 分钟为 32 个用例时的测量结果。基线与候选的 8 种布局产物分别逐字节相同时，用时取决于构建、体积检查和编译计时。无历史版本参与构建时实测约 2 分钟。宿主有其他负载时也直接运行，不必先等宿主空闲：工具会少开单元或暂停，受影响的配对在宿主空闲时重测，运行时间相应延长。1 小时内仍测不完时工具判为无法判定并停止，这时再等宿主空闲后重跑。`make check` 与 `make quality` 用固定样本和临时仓库检验判定、编排、记录和钩子。[benchmark_pair.py](../tools/benchmark_pair.py) 仍可配对运行两份现有程序并报告耗时，但不给出结论。

## 测试目录

Shell 回归入口及共用的 `runner.sh` 位于 `tests/` 根目录。回归输入按被检验的契约放置。

| 目录 | 内容 |
| --- | --- |
| `language/`、`ir/` | 单文件模块回归、通用文本 IR 回归。 |
| `interop/` | ELF、Mach-O、COFF、PE 的 CCX 与外部 C 对照输入，含对象格式专用 IR。 |
| `coverage/`、`quality/` | 原生覆盖率夹具、libFuzzer 驱动和 Clang 结构体布局对照输入。 |
| `unit/`、`native/` | `unit/` 提供宿主版单测模块，`native/` 提供 `ccx test` 套件并可通过清单复用这些模块。 |
| `bootstrap/`、`tools/` | 编译器解析器和运行时的自举示例、仓库工具的 Python 单测。 |
| `modules/`、`targets/`、`virt/`、`wasm/` | 模块构建、测试目标描述、RV64 板级运行和 WebAssembly 用例。 |

输出语料扫描 `language/`、`coverage/` 和按格式分组的 `interop/` 下以 `module tests.<文件名>;` 开头的单文件模块，以及 `ir/` 和 `interop/` 下的文本 IR。其余语料在 [output_corpus.py](../tools/output_corpus.py) 中登记。

## 检查分类与放置

每项检查按它依赖的对象确定运行位置。只依赖源码和测试的检查运行一次。依赖某个编译器二进制、宿主系统或目标平台的检查，在每个对应的二进制、系统或平台上各运行一次。同一个编译器二进制不在同类 runner 上重复运行同一检查。

| 类别 | 依赖 | 检查 | CI 中的位置 | 本地门禁 |
| --- | --- | --- | --- | --- |
| 测试质量 | 源码与测试 | `src/` 与 `runtime/` 的源码行数上限、LLVM 行与分支覆盖率（排除测试源码及其 C 视图）、libFuzzer 与 ASan/UBSan、Clang 结构体布局对拍、预定义源码变异、自举、门禁与协作工具的单元测试 | Linux quality | 运行 |
| Markdown 检查 | 仓库 Markdown 和源码 | 文档链接、变更片段格式、事件工具测试和发布包测试，统一由 `tools/check_markdown.py` 运行 | 草稿 PR 和纯 Markdown PR 在 Change record 全部运行，其余在 Linux quality 运行 | `make check` 和门禁运行全部检查。钩子对含非 Markdown 改动的暂存内容运行全部四项。只改 Markdown 时检查链接，并按暂存路径选择其他三项 |
| 变更记录 | 源码与 PR 基线 | 变更片段的格式、保留已有片段及分支新增要求。汇总工具的测试使用临时 Git 仓库 | Change record 校验 PR，Linux quality 运行汇总和安装工具测试 | 片段格式随 Markdown 检查验证。与基线的比较由 `tools/changelog.py check --base` 执行 |
| 性能记录 | 源码与 PR 基线 | 改动代码的提交是否带有相符的性能记录、结论是否符合分支和提交类型、记录只增不改，以及代码与门禁改动分开 | Change record 校验 PR 的每个提交 | 提交钩子检查暂存的改动，推送钩子检查推送的分支。性能门禁本身在本机运行，不在 CI 中运行 |
| 编译器回归 | 被测编译器二进制 | `make check` 的回归脚本，以及 RV64 `virt` 和 Wasm 回归。脚本为全部目标生成产物，核对黄金字节、诊断和运行结果，并在仓库外验证已安装编译器的目标查找 | 每种宿主版各一次：Linux quality 用 Linux 宿主版，macOS check 用 macOS 宿主版。每个 macOS 自举任务用各自的 Stage 3 运行 `make check` 中除 `build/unit` 外的脚本，x86-64 的 Stage 3 经 Rosetta 运行 | 本机宿主版 |
| 宿主系统行为 | 宿主操作系统 | 运行时模块的文件、内存和进程接口，`ccx test` 的进程隔离、超时、信号、并发和进程组清理 | Linux quality 覆盖 Linux，macOS check 覆盖 macOS。Stage 3 驱动原生单测时，同时覆盖由 CCX 编译的测试驱动 | 本机系统 |
| 目标执行 | 目标平台 | 生成的程序在目标平台或其模拟器上运行。完整原生单测含变异测试，每个目标运行一次 | 完整原生单测：aarch64 Linux 在 Linux quality，x86-64 Linux 在 x86-64 自举任务，RV64 Linux 在 RV64 原生单测任务（AArch64 Linux 经 QEMU），arm64 Mach-O 在 macOS check，x86-64 Mach-O 在 macOS x86-64 原生单测任务（经 Rosetta）。经 Rosetta 运行的 x86-64 Mach-O 还在 macOS check 中执行回归程序，并在 macOS x86-64 自举任务中运行原生单测的基线、测试框架行为和变异冒烟。程序执行：x64 PE 在 Windows 任务，RV64 `virt` 和 Wasm 在 Linux quality。其余编译器二进制驱动原生单测时，只运行基线、测试框架行为和变异冒烟 | 本机可用的运行器 |
| 自举 | 目标平台 | 三代重建，Stage 2、Stage 3 与种子逐字节一致，进程边界，产物格式、依赖或签名，两代示例与错误诊断，以及 Stage 3 在 6 MiB 栈下编译最大混合嵌套用例 | 每个自举目标的 Bootstrap 任务。x86-64 macOS 在 Apple 芯片上经 Rosetta 自举 | 不运行 |
| 输出一致 | 宿主版与自举产物 | 同一 runner 上的宿主版与 Stage 3 为固定语料生成的产物和诊断逐字节一致，语料覆盖全部目标。各任务语料摘要相同 | 每个 Bootstrap 任务，以及汇总任务 | 不运行 |

表中的 macOS check、macOS 的自举和原生单测任务以及发布演练只在每周运行和手动运行中执行，PR 的 Compare outputs 只汇总三个 Linux 自举任务的语料。

草稿 PR 还在审核，只运行 Change record：它运行全部 Markdown 检查，并校验变更片段与基线的关系、分支提交和性能记录，其余任务都跳过。审核通过后标为可评审，`ready_for_review` 事件触发一次完整 CI。草稿期间跳过整个 Bootstrap 调用，三个 Linux 自举任务和 Compare outputs 的必需检查因此没有上报，标为可评审后要等完整 CI 上报它们，GitHub 才允许合并。是否为草稿在运行时向 GitHub 查询，重跑草稿期间开始的运行也按 PR 当前的状态执行，查询失败时按已标为可评审处理。

已标为可评审的 PR 只改 Markdown 时，Change record 校验同样的内容，其余任务只上报、不执行。判断以 PR 基线提交和 CI 实际检出的被测提交为准，按原路径和新路径分别计入改名，删除也按原路径计入。基线缺少判断脚本或无法比较时，运行完整 CI。纯 Markdown 路径保留必需检查名称。Linux 自举矩阵逐项上报成功，Linux quality、Windows 执行和 Compare outputs 上报跳过。合并队列、每周运行、手动运行和包含其他文件改动的 PR 沿用完整检查。

每个编译器二进制都为全部目标交叉生成产物。编译器回归核对这些产物是否正确，输出一致检查证明各平台生成的字节相同。因此产物正确性只需核对一处，执行交给对应的目标平台。自举任务中只用于生成种子和语料基准的宿主版，由输出一致检查覆盖。

命令行兼容性用例随 `tests/check.sh` 验证各个编译器二进制。完整的 `native_test.sh` 先为五个目标冷构建对应的 Linux 或 macOS 自举清单，核对各表至少剩 32 项。该检查只生成产物，Linux quality 也覆盖 Mach-O 自举清单。通用参数解析器的原生单测随 `native_test.sh` 运行，完整范围同时要求检出全部比较及分支变异。[参数解析用例](../tests/native/support/args.ccx)

macOS 的 `check.sh` 在可用的 ARM64 和 x86-64 运行架构上执行受管堆用例。每个架构对拍 CCX 原生程序与 Clang 编译的宿主 C，包括清理顺序、十万节点释放、越界信号、C 聚合 ABI 和函数地址。x86-64 同时核对整型除零信号。该脚本通过原有的 Clang 检查选项使用同一宿主编译器。

三个 Linux 目标在 `check.sh` 执行自定义分配器夹具。Linux 宿主也检查受管堆诊断的位置和 `foreach` 的地址解析，并用 Clang 执行共用的 C 聚合 ABI、函数地址、分配器及十万节点释放的宿主 C 投影。可运行 x86-64 产物时核对整型除零信号。Windows x64 PE 和 RV64 `virt` 使用相同的分配器和堆形参夹具。WebAssembly 目标检查数组视图的 32 位布局与越界陷入。

AArch64 Linux 的叶函数和跨调用寄存器回归由 `check.sh` 调用。它们用 Clang 生成独立的 ELF 调用方和探针，在 AArch64 Linux 宿主或 QEMU 中执行，并核对两档优化的结果、传统对象互链及缓存。[叶函数回归](../tests/leaf_registers.sh) · [跨调用回归](../tests/call_registers.sh)

`check.sh` 还在 AArch64 Linux 上执行条件跳转夹具，通过 LLVM 反汇编验证使用 NZCV 的短跳，以及大于短跳范围时生成的跳转组合。[条件跳转回归](../tests/compare_branches.sh)

x86-64 macOS 的自举、回归和原生单测都在 Apple 芯片上经 Rosetta 运行。GitHub 的 `macos-15-intel` 是最后一个 x86-64 macOS 镜像，预计 2027 年 8 月退役，CI 已提前停用它：Rosetta 上运行正确的 x86-64 程序在 Intel 处理器上同样正确，原生 Intel 任务只能额外发现 Rosetta 转译本身的问题。手动运行的 x86-64 寄存器池评估仍可选用 Intel macOS，见上文。

新增或调整检查时遵循以下规则：

1. 先确定检查依赖什么，再放进对应类别的脚本或任务。不依赖平台的检查放进 `make check` 或 `make quality` 调用的脚本，本地门禁随之运行。
2. 需要特定平台执行的检查用 [runner.sh](../tests/runner.sh) 选择运行器。本地缺少运行器时跳过，CI 对应任务用 `CCX_REQUIRE_RUNNERS` 要求运行。
3. 新增目标或输出格式时，加入输出一致语料，并为该目标指定完整原生单测和程序执行的位置。新增自举目标时，加入 Bootstrap 矩阵和汇总。
4. 同一编译器二进制的同一检查只放在一个任务中。在另一个二进制、系统或平台上重复运行时，按上表说明它依赖的对象。
5. 移动、合并或删除检查时，在提交说明中写明原有效果由哪项检查承接。

提交前运行的 `make quality` 覆盖测试质量、本机宿主版的编译器回归、本机系统行为，以及本机运行器可执行的目标。CI 补齐其他宿主系统、其他目标平台、自举和输出一致。macOS 的部分[在本机补齐](design/compiler.md#在本机验证-macos)，每周运行再复查 `main`。日常的 `make check` 运行同样的回归脚本，原生单测只运行基线、测试框架行为和变异冒烟，设置 `CCX_NATIVE_SCOPE=full` 时也运行变异得分。`make quality` 不受 shell 中 `CCX_NATIVE_SCOPE` 和 `CCX_NATIVE_TARGET` 的影响，总是在宿主目标上运行完整范围。

## 当前任务矩阵

| 检查 | 工作流 | Runner | 平台与执行方式 | 内容 | 超时 | 上传产物 |
| --- | --- | --- | --- | --- | --- | --- |
| Change record | CI | `ubuntu-24.04` | 无 | 校验变更片段，普通 PR 保留旧片段并新增片段。所有 PR 均校验分支提交，拒绝合并提交和 `size-opt/` 分支，改动代码的提交须带有相符的性能记录。草稿和纯 Markdown PR 运行全部 Markdown 检查。发布分支名须为 `release/vX.Y.Z` 或 `release/vX.Y.Z-rc.N`，还核对同名 tag 是否已存在、源码版本和基线变更，合并标题缺少 PR 编号时经 GitHub API 查询。合并队列检查格式。`main` 要求同名检查通过并禁用 Rebase 合并 | 5 分钟 | 无 |
| Linux quality | CI | `ubuntu-24.04-arm` | AArch64 原生运行，RV64 和 x86-64 经 QEMU 用户态运行。要求 `riscv64 aarch64 x86_64 clang` 运行器 | 完整 `make quality`：CCX 单元测试、本机门禁工具与自举工具单元测试、原生单测与 IR 变异、RV64 Linux 执行回归、RV64 `virt` 的 QEMU 系统回归、Wasm 验证与执行、IR 指令回归、整数基准的校验值、线程计时和机器码回归、Clang 结构体布局对拍、LLVM 行与分支覆盖率、libFuzzer 与 ASan/UBSan 的 20,000 次输入、预定义源码变异。随后用 Clang 20 构建宿主版，交叉生成 Windows 回归程序 | 30 分钟 | `linux-quality`：门禁日志、覆盖率报告。`windows-x64-programs`：PE 程序及 PDB |
| macOS check | 本机提交检查。CI 每周和手动运行 | 本机 macOS，或 CI 的 `macos-15`、Xcode 26.1 | ARM64 原生运行，x86-64 经 Rosetta 运行。要求 `macos-arm64 macos-x86_64 clang` 运行器 | `make check-macos` 运行安装器文件锁与中断恢复测试，以及 `CCX_NATIVE_SCOPE=full` 的宿主版 `make check`。通过后登记被测 tree 的 macOS 通过记录 | CI 为 30 分钟 | `macos-check`：检查日志、变异日志 |
| Windows x64 PE execution | CI，在 Linux quality 之后运行 | `windows-2025` | x64 原生运行 | 运行 Linux quality 生成的 `imports`、`modules`、`mixed`、`dllimport`、`boolean`、`nullptr`、`empty_initializers`、`static_assertions`、`managed-heap`、`heap-parameters-O0`、`heap-parameters-O1` 和 `call-registers`，退出状态须为 42。`call-registers` 覆盖跨调用寄存器与 Windows 展开。`pdb-symbols` 用 DbgHelp 分别在普通查找和仅公共符号模式下，按名称和实际加载地址查找 CCX 与 C 函数，退出状态须为 42。`unreachable` 须以 `STATUS_ILLEGAL_INSTRUCTION` 终止 | 10 分钟 | 无 |
| Bootstrap / Linux x86-64-linux-lp64 | Bootstrap | `ubuntu-24.04` | 原生运行 | 宿主版交叉生成种子。[`bootstrap_linux.py`](../tools/bootstrap_linux.py) 在空 `PATH` 和 `strace` 下三代重建，只允许各代编译器运行。产物须为静态 ELF。Stage 2 与 Stage 3、种子逐字节一致。Stage 3 在 6 MiB 栈下通过最大混合嵌套检查。两代分别运行单文件模块、文本 IR、模块清单、错误输入诊断和文件读写失败诊断，以及 `bare_elf.sh`、`wasm.sh --compile-only` 和 `virt` 构建，两代的 `virt.elf` 与 `memory.wasm` 一致。[`output_corpus.py`](../tools/output_corpus.py) 要求宿主版与 Stage 3 的输出语料逐字节一致。Stage 3 也从仓库外验证安装布局，再以完整范围运行 `native_test.sh` | 30 分钟 | `corpus-ID-SHA`：语料清单与 Stage 3 摘要。`bootstrap-ID-SHA`：`bootstrap.log`、进程追踪、语料清单、变异日志 |
| Bootstrap / Linux aarch64-linux-lp64 | Bootstrap | `ubuntu-24.04-arm` | 原生运行 | 同 x86-64，Stage 3 以基线范围运行 `native_test.sh` | 30 分钟 | 同 x86-64 |
| Bootstrap / Linux riscv64-linux-lp64 | Bootstrap | `ubuntu-24.04-arm` | 各代编译器经 binfmt_misc 注册的 QEMU 运行 | 自举检查和输出语料及安装布局检查同 x86-64，不运行原生单测 | 45 分钟 | 同 x86-64 |
| Bootstrap / Linux riscv64-linux-lp64 native tests | Bootstrap | `ubuntu-24.04-arm` | 测试程序经 QEMU 用户态运行 | 宿主版以完整范围驱动 `native_test.sh`，与 RV64 自举并行 | 45 分钟 | `bootstrap-ID-SHA`：变异日志 |
| Bootstrap / macOS aarch64-macos-lp64 | Bootstrap，每周和手动运行 | `macos-15` | 原生运行 | 宿主版交叉生成种子。[`bootstrap_macos.py`](../tools/bootstrap_macos.py) 用 kqueue 追踪三代重建，编译器不得创建或执行其他进程。检查 Mach-O 的 CPU 类型。Stage 2 与 Stage 3 逐字节一致。Stage 3 在 6 MiB 栈下通过最大混合嵌套检查。两代分别检查依赖仅有 `libSystem`、通过 `codesign --verify`，并运行单文件模块、文本 IR、模块清单、错误输入诊断和文件读写失败诊断。Stage 3 运行 `make check` 中除 `build/unit` 外的全部脚本，Bootstrap 另从仓库外验证安装布局，其中 `native_test.sh` 为基线范围。宿主版与 Stage 3 的输出语料逐字节一致 | 45 分钟 | `corpus-ID-SHA`：同 Linux。`bootstrap-ID-SHA`：`bootstrap.log`、语料清单、变异日志 |
| Bootstrap / macOS x86-64-macos-lp64 | Bootstrap，每周和手动运行 | `macos-15` | 经 Rosetta 运行，工具先验证 Rosetta 转译 | 同 aarch64。`native_test.sh` 以基线范围测试 x86-64 Mach-O 目标 | 45 分钟 | 同 aarch64 |
| Bootstrap / macOS x86-64-macos-lp64 native tests | Bootstrap，每周和手动运行 | `macos-15` | 测试程序经 Rosetta 运行。要求 `macos-x86_64 clang` 运行器 | 宿主版以完整范围驱动 `native_test.sh`，测试 x86-64 Mach-O 目标，与 macOS 自举并行 | 45 分钟 | `bootstrap-ID-SHA`：变异日志 |
| Bootstrap / Compare outputs | Bootstrap | `ubuntu-24.04` | 无 | 要求以上全部任务成功，PR 中不运行的 macOS 任务除外。下载各自举任务的语料，要求清单完全相同，且每个任务的 Stage 3 摘要等于清单中该目标编译器的摘要 | 10 分钟 | 无 |
| Release rehearsal / Pack Stage 3 | CI 的每周和手动运行，在 Bootstrap 后运行。真实发布和手动演练复用 | `ubuntu-24.04` | 无 | 用自举日志核对五个 Stage 3 摘要，打包并生成 SHA256SUMS | 10 分钟 | `release-packages-SHA` |
| Release rehearsal / Test archive | CI 的每周和手动运行，在打包后运行。真实发布和手动演练复用 | Linux x86-64、AArch64、经 QEMU 的 RV64、macOS ARM64 与 x86-64 | 对应目标执行，macOS x86-64 在 `macos-15` 上经 Rosetta 执行 | 从仓库外检查最终归档、运行版本命令并编译执行示例。正式版及预发布版在 Linux x86-64、AArch64 和 macOS ARM64 runner 上另用本地归档验证安装脚本。安装脚本在 Rosetta 下选择 ARM64 包，因此 x86-64 macOS 包不经安装脚本验证 | 10 分钟 | 无 |

PR 和合并队列中的 Linux quality 与 Bootstrap 在 Change record 结束后运行。CI 的每周运行和手动运行以及发布工作流请求 Bootstrap 另外上传 `stage3-ID-SHA`，内含通过验证的编译器和自举日志。打包阶段等待 Compare outputs 通过，macOS x86-64 包使用 Rosetta 任务的产物。

每个 Bootstrap 任务在摘要页记录三代编译器的 SHA-256。提交中还没有 `tools/output_corpus.py` 时，Bootstrap 照常三代自举并运行原生单测，跳过语料比较和汇总。该提交的 `native_test.sh` 不接受 macOS 目标时，Rosetta 自举任务改测 runner 架构的目标，x86-64 原生单测任务不运行测试。Ruleset 要求 PR 中运行的检查：Change record、Linux quality、Windows x64 PE execution、三个 Linux 自举任务和 Compare outputs。Linux riscv64-linux-lp64 native tests 由 Compare outputs 要求通过。macOS check 以及 macOS 的自举和原生单测任务不在 PR 中运行，不是必需检查。固定种子的迁移、过渡种子和独立重建记录不在 CI 中，按 [AGENTS.md](../AGENTS.md#自举流程与迁移验收) 在对应环境执行并记录。
