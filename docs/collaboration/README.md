# 合作说明

[AGENTS.md 的合作模式](../../AGENTS.md#合作模式)规定各角色的职责和权限。本目录规定角色之间怎样交接。每个会话加载本角色的规则文档，并先读完本文的「共同约定」和「任务的流转」。

| 文档 | 角色 |
| --- | --- |
| [lead.md](lead.md) | 开发主管：写 Issue，派审核者，放行与合并 |
| [implementer.md](implementer.md) | 实现者：领取 Issue，实现并提交 PR，处理审核意见 |
| [reviewer.md](reviewer.md) | 审核者：审核 PR，给出结论 |

## 共同约定

- 所有角色共用同一个 GitHub 账号。Issue 正文、评论和审核意见的第一行写 `角色：主管`、`角色：实现` 或 `角色：审核`。PR 正文用英文，第一行写 `Role: implementer` 或 `Role: lead`。维护者的评论不需要标注。
- Issue、评论和审核意见用中文。Issue 标题、提交说明和 PR 正文按 AGENTS.md 用英文。
- 任务状态用下表的标签表示。一个 Issue 或 PR 同时只带一个 `status:` 标签，换标签时去掉旧的。

| 标签 | 用于 | 含义 | 由谁设置 |
| --- | --- | --- | --- |
| `status:ready` | Issue | 可以领取 | 主管 |
| `status:in-progress` | Issue | 已被领取，正在实现 | 实现者 |
| `status:blocked` | Issue、PR | 受阻，评论写明原因和需要谁处理 | 主管或实现者 |
| `status:review` | PR | 等待审核或复审 | 实现者 |
| `status:changes` | PR | 审核要求修改，或需要与 `main` 同步 | 主管 |
| `status:approved` | PR | 主管已放行 | 主管 |

- 分歧在对应的评论线程中讨论，写明理由和证据。实现者与审核者谈不拢时由主管裁决，对主管的裁决有异议时交维护者裁决。主管的裁决对后续复审有效，复审的审核者仍有异议时写进总结，不再列为必须修改，由主管交维护者裁决。
- 评论线程由提出方确认后解决。审核者的线程由复审的审核者在修正到位或接受不修改的理由后解决。主管裁决为不需修改的线程，由主管在线程中写明裁决后解决；裁决为需要修改的，留给实现者修正，复审时由审核者解决。维护者的线程由维护者解决，或在维护者回复同意后由主管解决。实现者不解决线程。
- 各角色在自己的工作树和分支上工作，不删除、不修改其他角色的工作树和分支。PR 合并后，合并者删除它的远端功能分支，不动本地分支和工作树。
- 同一台主机上同时只运行一个门禁。启动 `make performance` 或 `make quality` 前，用 `pgrep -fl 'performance_gate|quality_gate'` 确认其他角色没有正在运行的门禁，有就等它结束。其他程序造成的负载按 AGENTS.md 的「提交门禁」处理，不必等待。

## 任务的流转

1. 维护者选定任务，主管写成 Issue，加 `status:ready` 以及 `type:`、`scope:` 标签。
2. 实现者领取 Issue：标签改为 `status:in-progress`，评论写明分支名。一个 Issue 只由一个实现者领取，已经带 `status:in-progress` 的 Issue 不再领取。
3. 实现者按 AGENTS.md 的「推送与 PR」开草稿 PR，正文写 `Closes #N`。CI 通过后标为可评审，并加 `status:review`。
4. 主管派审核者审核。审核者在 PR 上留下行内意见和总结。
5. 结论为需修改时，主管把标签改为 `status:changes`。实现者修正后改回 `status:review`，主管再派审核者复审。
6. 结论为通过时，主管核对合并条件，加 `status:approved`。属于主管合并范围的 PR 由主管合并，其余告知维护者合并。合并后 GitHub 按 `Closes #N` 关闭 Issue。
7. 实现中发现 Issue 的范围或验收标准不对时，实现者在 Issue 中说明，由主管修改 Issue。实现者不自行扩大或缩小范围。

## 与 main 同步

`main` 要求分支与它同步才能合并。Change record 检查和推送钩子拒绝含合并提交的功能分支，GitHub 的 Update branch 会产生合并提交，所以不使用。PR 落后于 `main` 而不能合并，或与 `main` 冲突时：

1. 主管在 PR 中说明需要同步，标签改为 `status:changes`。
2. 实现者把分支变基到最新的 `main`。这是「不改写已审核的提交」的唯一例外。改动代码的提交按 AGENTS.md 重跑门禁并补入新的性能记录，再用 `git push --force-with-lease` 推送。
3. 实现者在 PR 中贴出变基前后的头提交和 `git range-diff` 的摘要，说明冲突怎样解决，再把标签改回 `status:review`。变基后性能结论不再符合分支类型而无法推送时，标签改为 `status:blocked` 并说明，由主管决定后续。
4. `range-diff` 中除新增的性能记录外只有上下文变化时，主管核对合并条件即可，包括新记录的结论，不必复审。出现冲突解决或其他内容变化时，主管派审核者只复审这些差异。
