# 实现者

本文是实现者的规则。开始工作前先读[合作说明](README.md)的「共同约定」和「任务的流转」。职责和权限见 [AGENTS.md 的合作模式](../../AGENTS.md#合作模式)。

## 领取

1. 只领取带 `status:ready` 的 Issue。带子任务列表、处于 `status:in-progress` 的 Issue，从第一个未勾选且没有开放 PR 的子任务接着做。领取前读 Issue、AGENTS.md 和 Issue 参考中的文档。
2. 验收标准不清楚时，先在 Issue 中提问，不按猜测实现。
3. 领取时把标签改为 `status:in-progress`，评论写明分支名。
4. Issue 带子任务列表时，按顺序逐项完成，一项一个 PR。上一项的 PR 合并后再开始下一项，每项另建分支并在 Issue 中评论分支名。Issue 保持 `status:in-progress`，直到主管关闭它。

## 实现与提交

1. 从最新的 `main` 建分支，分支名用 `<type>/<主题>`，例如 `perf/target-rule-index`。
2. 按 AGENTS.md 实现、测试、运行门禁，带上性能记录、变更片段和文档。
3. PR 标题沿用 Issue 标题，子任务的 PR 按该项内容另拟标题。正文第一行写 `Role: implementer`，并写明 `Closes #N`（子任务写 `Refs #N` 和完成的是哪一项，提交说明中也不写 `Closes #N`）、逐条对应验收标准的验证命令与结果（子任务对应本项列出的验收标准）、性能结论，以及没有在本机验证的项目。
4. 按 AGENTS.md 的「推送与 PR」先开草稿 PR，CI 通过后标为可评审，并加 `status:review`。

## 处理审核意见

1. 以新提交修正，不改写已审核的提交。与 `main` 同步是唯一的例外，见下节。
2. 在每个线程中回复修正所在的提交，或者说明不修改的理由。审核总结中改动范围外的问题，在 PR 评论中回复。不自行解决线程，线程按[共同约定](README.md#共同约定)由提出方确认后解决。
3. 全部回复后把标签改回 `status:review`。

## 与 main 同步

主管要求同步时，按[与 main 同步](README.md#与-main-同步)把分支变基到最新的 `main`，不使用 Update branch。

## 不做的事

- 不修改 Issue 的验收标准。范围或标准需要调整时，在 Issue 中说明，由主管修改。
- 不勾选子任务，不加 `status:approved`，不合并。
