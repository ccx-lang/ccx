# 合作说明

[AGENTS.md 的合作模式](../../AGENTS.md#合作模式)规定各角色的职责和权限。本目录规定角色之间怎样交接。每个会话加载本角色的规则文档，并先读完本文的「共同约定」和「任务的流转」。

| 文档 | 角色 |
| --- | --- |
| [lead.md](lead.md) | 开发主管：写 Issue，派审核者，放行与合并 |
| [implementer.md](implementer.md) | 实现者：领取 Issue，实现并提交 PR，处理审核意见 |
| [reviewer.md](reviewer.md) | 审核者：审核 PR，给出结论 |
| [idle-prompts.md](idle-prompts.md) | 主管监听空闲时收到的提示 |

## 共同约定

- 所有角色共用同一个 GitHub 账号。Issue 正文、评论和审核意见的第一行写 `角色：主管`、`角色：实现` 或 `角色：审核`。PR 正文用英文，第一行写 `Role: implementer` 或 `Role: lead`。维护者的评论不需要标注。
- 事件工具只认可作者与当前 `gh` 登录账号相同的评论、审核及 PR 正文中的签名。识别签名时去掉首尾空白，跳过开头的空行，接受签名后附带的文字。共用账号的未签名评论按维护者评论处理。其他账号的评论和审核只报告给主管，标明作者账号，仅供参考。
- Issue、评论和审核意见用中文。Issue 标题、提交说明和 PR 正文按 AGENTS.md 用英文。
- 任务状态用下表的标签表示。一个 Issue 或 PR 同时只带一个 `status:` 标签，换标签时去掉旧的。PR 只在带 `status:approved` 时是可评审状态，其余时候都是草稿：把 `status:approved` 换成其他标签之前，先用 `gh pr ready N --undo` 转回草稿。否则审核期间每次推送都会运行完整 CI，重新放行时也不会触发新的运行。

| 标签 | 用于 | 含义 | 由谁设置 |
| --- | --- | --- | --- |
| `status:ready` | Issue | 可以领取 | 主管 |
| `status:in-progress` | Issue | 已被领取，正在实现 | 实现者 |
| `status:blocked` | Issue、PR | 受阻，评论写明原因和需要谁处理 | 主管或实现者 |
| `status:review` | PR | 等待审核或复审 | 实现者 |
| `status:changes` | PR | 审核要求修改、主管决定在本 PR 修审核建议、完整 CI 失败，或需要与 `main` 同步 | 主管 |
| `status:approved` | PR | 审核通过，主管已放行，等待完整 CI 与合并 | 主管 |

- 分歧在对应的评论线程中讨论，写明理由和证据。实现者与审核者谈不拢时由主管裁决，主管自己提交的 PR 上的分歧直接交维护者裁决。主管的裁决写在线程或 PR 评论中，对后续复审有效。维护者的裁决是最终裁决，同样对后续复审有效。审核者或实现者对裁决仍有异议时写进总结或 PR 评论，不再列为必须修改，由主管交维护者裁决。等待维护者裁决期间，PR 标为 `status:blocked`，不放行。
- 评论线程由提出方确认后解决。审核者的线程由复审的审核者在修正到位或接受不修改的理由后解决。主管裁决为不需修改的线程，由主管在线程中写明裁决后解决；裁决为需要修改的，留给实现者修正，复审时由审核者解决。维护者的线程，以及维护者裁决为不需修改的线程，由维护者解决，或在维护者回复同意后由主管解决。实现者不解决线程。
- 各角色在自己的工作树和分支上工作，不删除、不修改其他角色的工作树和分支。PR 合并后，合并者删除它的远端功能分支，不动其他角色的本地分支和工作树。
- 各角色主动清理自己建的工作树、本地分支和临时文件，不等别人提醒：
  - 只为一次门禁、试验或修正建的工作树和分支，用完立即删除。需要边跑门禁边修改时，在为这次运行建的分离工作树中跑门禁，结束后删除，不另建命名分支。
  - PR 合并或关闭后，按[实现者的提交后步骤](implementer.md#提交之后)和[主管的结束步骤](lead.md#结束事项)清理。审核者在报告结论前删除自己的工作树和分支。
  - 每次提交、推送、审核结束或合并后，用 `git worktree list` 和 `git branch` 核对，只留下仍在进行的工作。
- 同一台主机上同时只运行一个门禁。启动 `make performance`、`make quality` 或 `local_quality.py` 前，用 `pgrep -fl 'performance_gate|quality_gate|local_quality'` 确认其他角色没有正在运行的门禁，有就等它结束。其他程序造成的负载按 AGENTS.md 的「提交门禁」处理，不必等待。

## 任务的流转

1. 主管按[排期](lead.md#排期)选定任务，维护者可以指定任务或调整优先级。主管写成 Issue，加 `type:`、`scope:` 标签，轮到它时再加 `status:ready`。
2. 实现者领取 Issue：标签改为 `status:in-progress`，评论写明分支名。一个 Issue 只由一个实现者领取，已经带 `status:in-progress` 的 Issue 不再领取。
3. 实现者按 AGENTS.md 的「推送与 PR」开草稿 PR，正文写 `Closes #N`。Issue 带子任务列表时改写 `Refs #N`，并注明完成的是哪一项，提交说明中同样不写 `Closes #N`。Change record 通过后加 `status:review`，PR 保持草稿。
4. 主管派审核者审核。审核者在 PR 上留下行内意见和总结。
5. 结论为需修改时，主管把标签改为 `status:changes`。实现者修正后改回 `status:review`，主管再派审核者复审。主管自己的 PR 由主管完成实现者的步骤，包括修正、处理 CI 失败和与 `main` 同步。
6. 结论为通过时，主管先决定总结中的建议在本 PR 修、另开 Issue 还是不改。要在本 PR 修时按第 5 步处理，否则核对合并条件中 CI 以外的各项，再把标签改为 `status:approved`，把 PR 标为可评审，由此运行一次完整 CI。CI 失败时主管把 PR 转回草稿，标签改为 `status:changes`。CI 通过后主管再确认一次合并条件并合并，发布 PR 告知维护者合并。合并后 GitHub 按 `Closes #N` 关闭 Issue。带子任务列表的 Issue 由主管勾选完成的一项并注明 PR 编号，全部完成后由主管关闭。
7. 实现中发现 Issue 的范围或验收标准不对时，实现者在 Issue 中说明，由主管修改 Issue。实现者不自行扩大或缩小范围。

## 事件工具

各角色用 [tools/collaboration_events.py](../../tools/collaboration_events.py) 得知需要自己处理的事件，不靠维护者转告。它是一个可编程 Agent 控制模型：每个事件附带该角色要执行的步骤，会话按步骤推进任务。修改它须从实际发生的问题出发，不预先增加功能。`ROLE` 为 `implementer` 或 `lead`。审核者由主管按轮派出，不使用本工具。

```sh
python3 tools/collaboration_events.py ROLE pending   # 列出现在等待本角色处理的 Issue 和 PR
python3 tools/collaboration_events.py ROLE wait      # 等到有事件时打印事件并退出
python3 tools/collaboration_events.py ROLE watch     # 持续打印事件，直到被停止
python3 tools/collaboration_events.py ROLE watch --codex   # 把需要处理的事件送进当前的 Codex 会话
```

| 会话 | 命令 | 事件怎样到达 |
| --- | --- | --- |
| Codex | `ROLE watch --codex` | 用 `codex queue` 送进启动它的会话 |
| Claude Code | `ROLE watch`，由 Monitor 运行 | 打印，由 Monitor 送进会话 |
| 其他 | 循环运行 `ROLE wait` | 在前台等到事件后打印 |

| 角色 | 报告的事件 | `pending` 列出 |
| --- | --- | --- |
| 实现者 | 加上 `status:ready`、`status:changes`、`status:approved` 或 `status:blocked`；PR 合并或关闭；Issue 关闭；共用账号下其他角色及维护者的评论和审核。PR 只限带有效实现者签名的 PR | 自己的 PR 中带 `status:changes` 的；带 `status:ready` 或 `status:in-progress` 的 Issue；带 `status:blocked` 的 Issue 和自己的 PR；自己负责事项上的新评论 |
| 主管 | 加上 `status:in-progress`、`status:review` 或 `status:blocked`；其他角色新开的 PR；PR 合并或关闭；Issue 关闭；其他角色、维护者及外部账号的评论和审核 | 带 `status:review` 或 `status:approved` 的 PR；带 `status:blocked` 的 Issue 和 PR |

- 每个角色只听通常由其他角色设置的标签，所以实现者领取和提交审核、主管排期和放行都不会报回给自己。主管在自己的 PR 上设置 `status:review` 或 `status:blocked` 时仍会收到。`status:blocked` 两个角色都会设置，所以双方都会收到。
- 标签按相邻两次轮询的差别判断：去掉标签不算事件，一个轮询间隔内加上又去掉的标签也不会报告。
- 每条事件或待处理事项的首行后是处理步骤，原文取自本角色规则文档中 `<!-- steps: 名称 -->` 与 `<!-- /steps -->` 之间的段落。工具中的表列出每个事件依次输出哪几段，改动段落的名称或增删段落时同步修改这张表，再运行一次 `pending` 核对。段落缺失、重名、为空、漏写结束标记，或者没有被表用到时，工具报错退出，不移动事件位置。`watch` 把每条事件或提示与对应的步骤一次写出。输出结尾说明如何继续等待；`pending` 无事项、`wait` 到期限仍无事件时只给出继续等待的方式。
- 主管连续 30 分钟没有收到事件时，会收到一条空闲提示。提示取自[主管空闲提示](idle-prompts.md)，按文中的顺序轮换，全部给过一遍后保持安静，有新的事件后重新计时，继续轮换。计时和轮换的位置存在位置文件中，重新启动监听不会重新计时。时长用 `--idle SECONDS` 调整，`0` 为关闭。实现者没有空闲提示。
- 审核的行内意见可采用同一账号下所属审核总结的签名；有效的评论签名优先。审核结论只采用首行 `角色：审核`、次行 `结论：通过` 或 `结论：需修改` 的有效总结，比较前去掉各行首尾空白。有正文但没有结论的审核按普通评论处理，空审核的行内意见逐条报告。
- `implementer pending` 还检查正在实现的 Issue、已回复过的受阻 Issue 及自己开放的 PR。每个事项只列出该事项上最后一次实现者回复之后的其他角色和维护者评论。代码提交和事件位置文件都不参与这个判断。查询时机见[实现与提交](implementer.md#实现与提交)。
- 工具把每个角色读到的位置记在 Git 公共目录下的 `ccx-collaboration/ROLE.json`，同一仓库的各工作树共用，下次运行时报告期间发生的事件。第一次运行只记录位置，已有的状态和此前发生的事件都不报告。`wait` 报出的事件如果没处理完会话就中断了，下次不会再报。所以会话开始时先运行 `pending`。
- `wait` 收到事件或提示后以状态 0 退出。加 `--timeout SECONDS` 时，到时限仍没有事件就以状态 3 退出，再运行一次即可；运行命令的时长有限制时使用。连续 5 次查询 GitHub 失败时以状态 2 退出。`watch` 遇到连续 5 次失败时打印一行说明，然后继续重试。
- `watch --codex` 启动监听后打印进程号和日志路径，启动命令随即返回。监听从位置文件旁的程序、规则文档和启用的空闲提示副本运行，启动它的工作树删除后仍可使用。工具或规则更新后，重新运行同一命令换成新的副本。位置文件所在的目录被删除后，监听自行退出。显式指定 `--state` 时，把文件放在持续存在的目录。它需要 `CODEX_THREAD_ID` 和支持 `queue` 的 Codex，否则改用前台的 `wait`。Codex 会话运行 `watch` 时须加 `--codex`。
- Codex 监听每次轮询最多送一条消息。GitHub 事件只带种类、编号、链接和本地规则步骤，空闲提示取自本地文档。不送的事件：实现者的 `status:approved`、用错的标签，以及带 `角色：审核` 签名的评论和审核，审核意见等 `status:changes` 到达时一起处理；主管的 `status:in-progress`、新开的 PR 和用错的标签。GitHub 事件送达失败时保留待送批次和位置并重试，已经处理过的事件可能再次送达。空闲提示送达失败时保留位置，下次轮询先查询事件，再判断是否提示。连续 5 次查询失败时送一条提醒，详情见本地日志。
- 同一位置文件同时只由一个监听使用。后启动的 `watch --codex` 会接管旧 Codex 监听。Codex 监听运行时，`wait` 和普通 `watch` 报出接收事件的会话后退出。普通 `wait` 或 `watch` 运行时，`watch --codex` 提示先停止它。`pending` 可同时运行。
- 默认每 60 秒查询一次，可用 `--interval` 调整。两个角色默认使用各自的位置文件。需要独立监听时，用 `--state FILE` 给每个进程指定不同的位置文件。`--repo OWNER/NAME` 指定仓库，默认取当前检出的仓库。

### 后台命令完成通知

实现者在 Codex 会话里用 `implementer run --codex -- COMMAND` 运行后台门禁，见[等待后台任务](implementer.md#等待后台任务)。工具保留命令的输出和退出状态，命令无法启动或被信号结束时也送一条通知。通知包含命令的简短名称、退出状态、耗时和实现者文档中的后续步骤。送达失败时在标准错误上说明，命令的退出状态照常返回。启动前校验通知中的处理步骤，缺少 Codex 或会话编号时会在启动前提醒。用 `SIGTERM` 中断时，工具将信号转发给内层进程组，最多给 10 秒清理，再强制结束仍在运行的组成员。用 `SIGKILL` 结束通知命令会让内层任务继续运行，也不会送达通知。

## 与 main 同步

`main` 要求分支与它同步才能合并。Change record 检查和推送钩子拒绝含合并提交的功能分支。GitHub 的 Update branch 要么产生合并提交，要么在服务器上变基而绕过本地门禁和性能记录，所以不使用。PR 落后于 `main` 而不能合并，或与 `main` 冲突时：

1. 主管在 PR 中说明需要同步，PR 已是可评审状态时先转回草稿，标签改为 `status:changes`。
2. 实现者把分支变基到最新的 `main`。对实现者来说，这是「不改写已审核的提交」的唯一例外。`main` 新合入的内容只有 Markdown 文件时，变基后原有的完整门禁、macOS 检查和性能记录继续有效，保留原记录，变基后运行 `python3 tools/check_markdown.py --base origin/main` 检查工作树。合入其他文件改动时按 AGENTS.md 重跑门禁，需要性能记录的提交补入新记录。完成后用 `git push --force-with-lease` 推送。
3. 实现者在 PR 中贴出变基前后的头提交和 `git range-diff` 的摘要，说明冲突怎样解决，正文中的性能结论随新记录更新，再把标签改回 `status:review`。变基后性能结论不再符合分支类型而无法推送时，标签改为 `status:blocked` 并说明，由主管决定后续。
4. `range-diff` 中除新增的性能记录外只有上下文变化时，不必复审，主管核对新记录的结论后，按[放行与合并](lead.md#放行与合并)重新放行。出现冲突解决或其他内容变化时，主管派审核者只复审这些差异。
