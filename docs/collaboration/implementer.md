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
2. 按 AGENTS.md 实现、测试、运行门禁，带上性能记录、变更片段和文档。每次启动门禁前、开 PR 前和加上 `status:review` 前都运行 `python3 tools/collaboration_events.py implementer pending`，先读完并处理列出的新评论。出现回退 Issue 时先做回退。
3. PR 标题沿用 Issue 标题，子任务的 PR 按该项内容另拟标题。正文第一行写 `Role: implementer`，并写明 `Closes #N`（子任务写 `Refs #N` 和完成的是哪一项，提交说明中也不写 `Closes #N`）、逐条对应验收标准的验证命令与结果（子任务对应本项列出的验收标准）、性能结论，以及没有在本机验证的项目。
4. 按 AGENTS.md 的「推送与 PR」开草稿 PR，Change record 通过后加 `status:review`。PR 保持草稿，审核通过后由主管标为可评审并运行完整 CI。

## 提交之后

1. Change record 失败时，按 AGENTS.md「推送与 PR」第 3 步查日志并修正。完整 CI 失败时，主管会把 PR 转回草稿并加 `status:changes`，同样按第 3 步查日志。
2. 标上 `status:review` 后保持会话运行，按下面的事件步骤循环等待。

## 事件处理

### Issue 待领取

<!-- event: ready -->
手上有任务时先完成。标题为 `revert(…)` 的 Issue 立即领取并优先完成。
`N` 为事件中的 Issue 编号。运行 `gh issue view N --comments`，读完整正文、评论和所引规范，核对仍是 `status:ready`。运行 `gh issue edit N --remove-label status:ready --add-label status:in-progress`，在 Issue 评论中用首行 `角色：实现` 报告分支名。从最新 `origin/main` 建工作树和分支，按验收标准开始实现。
验收标准不清楚时先在 Issue 中问主管。按 AGENTS.md 验证并提交，带上 `changes/` 片段与适用的门禁记录。启动门禁、开 PR 和设置审核标签之前，用 `python3 tools/collaboration_events.py implementer pending` 检查并处理新评论。用 `gh pr create --draft` 开草稿 PR，正文以 `Role: implementer` 开头，单项任务写 `Closes #N`，子任务写 `Refs #N` 并注明完成项。Change record 通过后将草稿 PR 标为 `status:review`。
<!-- /event -->

### Issue 仍在实现

<!-- event: in-progress -->
读 Issue 正文和新评论，接着实现已经领取的任务。已有审核中的 PR 时继续监听。带子任务的 Issue 从第一个未勾选且没有开放 PR 的子任务接着做，每项另建分支并在 Issue 中评论分支名。
<!-- /event -->

### PR 需要修改

<!-- event: changes -->
`N` 为事件中的 PR 编号。运行 `gh pr view N --comments`，读最新的审核总结、行内线程和主管评论。按裁决修正，运行门禁通过后以新提交推送，并在线程中分别回复修正提交或说明理由。线程留给审核者确认。
主管要求与 `main` 同步时，用 `git fetch origin main` 和 `git rebase origin/main`，重跑适用门禁，用 `git push --force-with-lease` 推送，并回复变基前后的头提交、差异及冲突解决情况。
确认草稿 PR 的 Change record 通过，运行 `python3 tools/collaboration_events.py implementer pending` 并处理新评论，然后用 `gh pr edit N --remove-label status:changes --add-label status:review` 请求复审。
<!-- /event -->

### PR 已放行

<!-- event: approved -->
不需要处理。主管跟进完整 CI 和合并。
<!-- /event -->

### Issue 或 PR 受阻

<!-- event: blocked -->
打开事件链接读评论中的原因和处理人。需要实现者处理时按评论执行并回复，否则继续等待。
<!-- /event -->

### PR 合并或关闭

<!-- event: pull-ended -->
确认这是自己的 PR，核对该工作树和分支中的改动后删除自己的工作树、本地分支和临时文件。再运行 `python3 tools/collaboration_events.py implementer pending`，接着做 Issue 的下一项，或按 `status:ready` 事件领取下一个任务。
<!-- /event -->

### Issue 关闭

<!-- event: issue-closed -->
正在做这个 Issue 时停下，核对并清理自己的工作树、本地分支和临时文件，再运行 `python3 tools/collaboration_events.py implementer pending`。其他 Issue 关闭不需要处理。
<!-- /event -->

### 评论和审核

<!-- event: comment -->
打开事件链接读完整评论。回复主管或维护者的提问，按要求处理。审核意见等 PR 带上 `status:changes` 后再修正。
<!-- /event -->

<!-- event: pending-comment -->
这条评论在最近一次实现者回复或该 PR 的实现者提交之后发布。先打开链接读完整内容，处理主管或维护者的要求并回复，审核意见等 PR 带上 `status:changes` 后再修正。
<!-- /event -->

### 继续等待

<!-- event: label-mismatch -->
不需要处理。这个状态标签用于另一类事项。
<!-- /event -->

<!-- event: idle -->
目前没有新的事件或待处理事项。
<!-- /event -->

<!-- event: wait-next -->
处理完这些事项后运行 `python3 tools/collaboration_events.py implementer wait`，收到事件后处理并再次运行。
<!-- /event -->

<!-- event: watch-next -->
处理完事件后继续接收 `python3 tools/collaboration_events.py implementer watch` 的后续输出。进程停止时改用循环运行 `python3 tools/collaboration_events.py implementer wait`。
<!-- /event -->

## 处理审核意见

1. 以新提交修正，不改写已审核的提交。与 `main` 同步是唯一的例外，见下节。
2. 在每个线程中回复修正所在的提交，或者说明不修改的理由。审核总结中改动范围外的问题，在 PR 评论中回复。不自行解决线程，线程按[共同约定](README.md#共同约定)由提出方确认后解决。
3. 全部回复后把标签改回 `status:review`，回到「提交之后」继续等待。

## 与 main 同步

主管要求同步时，按[与 main 同步](README.md#与-main-同步)把分支变基到最新的 `main`，不使用 Update branch。

## 不做的事

- 不修改 Issue 的验收标准。范围或标准需要调整时，在 Issue 中说明，由主管修改。
- 不勾选子任务，不把 PR 标为可评审，不加 `status:approved`，不合并。
