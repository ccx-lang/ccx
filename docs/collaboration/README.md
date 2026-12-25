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
| `status:blocked` | Issue、PR | 受阻，评论写明原因和需要谁处理 | 任一角色 |
| `status:review` | PR | 等待审核或复审 | 实现者 |
| `status:changes` | PR | 审核要求修改 | 主管 |
| `status:approved` | PR | 主管已放行 | 主管 |

- 分歧在对应的评论线程中讨论，写明理由和证据。实现者与审核者谈不拢时由主管裁决，对主管的裁决有异议时交维护者裁决。
- 各角色在自己的工作树和分支上工作，不删除、不修改其他角色的工作树和分支。
- 同一台主机上同时只运行一个门禁。启动 `make performance` 或 `make quality` 前，用 `pgrep -fl 'performance_gate|quality_gate'` 确认其他角色没有正在运行的门禁，有就等它结束。

## 任务的流转

1. 维护者选定任务，主管写成 Issue，加 `status:ready` 以及 `type:`、`scope:` 标签。
2. 实现者领取 Issue：标签改为 `status:in-progress`，评论写明分支名。一个 Issue 只由一个实现者领取，已经带 `status:in-progress` 的 Issue 不再领取。
3. 实现者按 AGENTS.md 的「推送与 PR」开草稿 PR，正文写 `Closes #N`。CI 通过后标为可评审，并加 `status:review`。
4. 主管派审核者审核。审核者在 PR 上留下行内意见和总结。
5. 结论为需修改时，主管把标签改为 `status:changes`。实现者修正后改回 `status:review`，主管再派审核者复审。
6. 结论为通过时，主管核对合并条件，加 `status:approved`。属于主管合并范围的 PR 由主管合并，其余告知维护者合并。合并后 GitHub 按 `Closes #N` 关闭 Issue。
7. 实现中发现 Issue 的范围或验收标准不对时，实现者在 Issue 中说明，由主管修改 Issue。实现者不自行扩大或缩小范围。
