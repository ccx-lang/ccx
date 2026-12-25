# 实现者

本文是实现者的规则。开始工作前先读[合作说明](README.md)的「共同约定」和「任务的流转」。职责和权限见 [AGENTS.md 的合作模式](../../AGENTS.md#合作模式)。

## 领取

1. 会话开始时先运行 `python3 tools/collaboration_events.py implementer pending`。标题为 `revert(…)` 的 Issue 用来撤销挡住 `main` 的合并，最先领取，已领取的最先完成。有带 `status:changes` 的 PR 先按「处理审核意见」处理。有带 `status:in-progress` 的 Issue 时，还没开 PR 就接着实现，PR 已在审核中就按「提交之后」等待。都没有时再领取。没有可领取的 Issue 时，按[事件工具](README.md#事件工具)运行 `implementer wait` 等待，收到事件后按事件处理。
2. 只领取带 `status:ready` 的 Issue。带子任务列表、处于 `status:in-progress` 的 Issue，从第一个未勾选且没有开放 PR 的子任务接着做。领取前读 Issue、AGENTS.md 和 Issue 参考中的文档。
3. 验收标准不清楚时，先在 Issue 中提问，不按猜测实现。
4. 领取时把标签改为 `status:in-progress`，评论写明分支名。
5. Issue 带子任务列表时，按顺序逐项完成，一项一个 PR。上一项的 PR 合并后再开始下一项，每项另建分支并在 Issue 中评论分支名。Issue 保持 `status:in-progress`，直到主管关闭它。

## 实现与提交

1. 从最新的 `main` 建分支，分支名用 `<type>/<主题>`，例如 `perf/target-rule-index`。
2. 按 AGENTS.md 实现、测试、运行门禁，带上性能记录、变更片段和文档。每次启动门禁前先运行一次 `implementer pending`，出现回退 Issue 时先做回退。
3. PR 标题沿用 Issue 标题，子任务的 PR 按该项内容另拟标题。正文第一行写 `Role: implementer`，并写明 `Closes #N`（子任务写 `Refs #N` 和完成的是哪一项，提交说明中也不写 `Closes #N`）、逐条对应验收标准的验证命令与结果（子任务对应本项列出的验收标准）、性能结论，以及没有在本机验证的项目。
4. 按 AGENTS.md 的「推送与 PR」开草稿 PR，Change record 通过后加 `status:review`。PR 保持草稿，审核通过后由主管标为可评审并运行完整 CI。

## 提交之后

1. Change record 失败时，按 AGENTS.md「推送与 PR」第 3 步查日志并修正。完整 CI 失败时，主管会把 PR 转回草稿并加 `status:changes`，同样按第 3 步查日志。
2. 标上 `status:review` 后不结束工作。循环运行 `python3 tools/collaboration_events.py implementer wait`，按收到的事件处理，处理完再运行：
   - PR 加上 `status:changes`：按「处理审核意见」修正。主管要求与 `main` 同步时，按「与 main 同步」处理。
   - 加上 `status:blocked`：读评论中写明的原因，需要实现者处理的就处理，否则继续等待。
   - 评论：回复主管或维护者的提问和要求。审核意见等主管把标签改为 `status:changes` 后再处理。
   - PR 合并或关闭：删除自己的工作树和本地分支。Issue 还有未完成的子任务时接着做下一项，否则回到「领取」。
   - `status:ready`：标题为 `revert(…)` 的立即领取，其余的等当前任务完成后再领取。

## 处理审核意见

1. 以新提交修正，不改写已审核的提交。与 `main` 同步是唯一的例外，见下节。
2. 在每个线程中回复修正所在的提交，或者说明不修改的理由。审核总结中改动范围外的问题，在 PR 评论中回复。不自行解决线程，线程按[共同约定](README.md#共同约定)由提出方确认后解决。
3. 全部回复后把标签改回 `status:review`，回到「提交之后」继续等待。

## 与 main 同步

主管要求同步时，按[与 main 同步](README.md#与-main-同步)把分支变基到最新的 `main`，不使用 Update branch。

## 不做的事

- 不修改 Issue 的验收标准。范围或标准需要调整时，在 Issue 中说明，由主管修改。
- 不勾选子任务，不把 PR 标为可评审，不加 `status:approved`，不合并。
