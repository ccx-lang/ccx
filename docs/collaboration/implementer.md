# 实现者

本文是实现者的规则。开始工作前先读[合作说明](README.md)的「共同约定」和「任务的流转」。职责和权限见 [AGENTS.md 的合作模式](../../AGENTS.md#合作模式)。

## 领取

<!-- event: ready -->
1. 先运行 `python3 tools/collaboration_events.py implementer pending`。标题为 `revert(…)` 的 Issue 最先领取并优先完成。其余情况先处理带 `status:changes` 的 PR，再接着做已经领取的任务，手上没有任务时才领取新的 Issue。
2. `N` 是事件中的 Issue 编号。依次运行 `gh issue view N` 和 `gh issue view N --comments`，读完整正文、评论、AGENTS.md 和 Issue 引用的文档。只领取仍带 `status:ready` 的 Issue。验收标准不清楚时先在 Issue 中提问。
3. 用 `gh issue edit N --remove-label status:ready --add-label status:in-progress` 领取任务，在 Issue 中用首行 `角色：实现` 评论分支名。从最新 `origin/main` 建工作树和 `<type>/<主题>` 分支，例如 `perf/target-rule-index`，按验收标准开始实现。
<!-- /event -->

<!-- event: in-progress -->
继续已领取的任务。已有送审的 PR 时继续监听。带子任务的 Issue，从第一个未勾选且没有开放 PR 的子任务接着做。上一项的 PR 合并后才开始下一项，每项另建分支并在 Issue 中评论分支名。Issue 保持 `status:in-progress`，直到主管关闭它。
<!-- /event -->

## 处理审核意见

<!-- event: changes -->
1. `N` 是事件中的 PR 编号。运行 `gh pr view N --comments` 读最新审核总结和主管评论，再运行 `gh api --paginate 'repos/{owner}/{repo}/pulls/N/comments'` 读行内意见及其 `id`。
2. 完整 CI 失败时，用 `gh pr view N --json headRefOid --jq .headRefOid` 取得完整的 `HEAD_SHA`，用 `gh run list --workflow ci.yml --commit HEAD_SHA --event pull_request` 找到该轮运行，再用 `gh run view RUN_ID --log-failed` 查失败日志，按 AGENTS.md「推送与 PR」第 3 步修正。主管要求与 `main` 同步时，先读 `docs/collaboration/README.md` 的「与 main 同步」第 2、3 条，按其变基、验收并给出 `git range-diff` 摘要；变基后性能结论不符合分支类型时用 `status:blocked` 报告给主管。
3. 按裁决修正，门禁通过后以新提交推送。每个线程中回复修正所在的提交，或说明不修改的理由。把首行写有 `角色：实现` 的回复存入 `reply.md`，运行 `gh api --method POST 'repos/{owner}/{repo}/pulls/N/comments/COMMENT_ID/replies' -F body=@reply.md`，其中 `COMMENT_ID` 为该线程的行内意见 ID。审核总结中改动范围外的问题在 PR 评论中回复。线程由提出方确认解决。
<!-- /event -->

## 实现与提交

<!-- event: verification ready changes -->
按 AGENTS.md 实现、测试和提交，带上适用的性能记录、变更片段及文档。每次启动门禁之前，以及门禁通过后、推送和回复之前，都运行 `python3 tools/collaboration_events.py implementer pending`，先读完并处理新评论。出现回退 Issue 时优先处理。
<!-- /event -->

<!-- event: open-pr ready -->
按 AGENTS.md「推送与 PR」用 `gh pr create --draft` 开草稿 PR。PR 标题沿用 Issue 标题，子任务另拟标题。正文首行写 `Role: implementer`，单项任务写 `Closes #N`，子任务写 `Refs #N` 并说明完成项，提交说明不写 `Closes #N`。逐条给出验收命令和结果、性能结论，以及没有在本机验证的项目。
<!-- /event -->

<!-- event: request-review ready changes -->
确认草稿 PR 的 Change record 通过。`P` 为待审核的 PR 编号，新开 PR 时取创建命令输出的编号。新 PR 用 `gh pr edit P --add-label status:review` 请求审核；修正后用 `gh pr edit P --remove-label status:changes --add-label status:review` 请求复审。PR 保持草稿，由主管审核通过后放行并运行完整 CI。Change record 失败时先查日志并修正。
<!-- /event -->

## 提交之后

<!-- event: wait-next -->
继续等待时运行 `python3 tools/collaboration_events.py implementer wait`。收到事件就处理，处理后再运行一次。
<!-- /event -->

<!-- event: watch-next -->
继续接收现有 `python3 tools/collaboration_events.py implementer watch` 的输出。进程停止时改用循环运行 `python3 tools/collaboration_events.py implementer wait`。
<!-- /event -->

<!-- event: approved -->
不需要处理。主管跟进完整 CI 和合并。
<!-- /event -->

<!-- event: blocked -->
打开事件链接读评论中的原因和处理人。需要实现者处理时按评论执行并回复，否则继续等待。
<!-- /event -->

<!-- event: pull-ended -->
确认这是自己的 PR，核对该工作树和分支中的改动后删除自己的工作树、本地分支和临时文件。运行 `python3 tools/collaboration_events.py implementer pending`，接着做 Issue 的下一项，或按 `status:ready` 事件领取下一个任务。
<!-- /event -->

<!-- event: issue-closed -->
正在做这个 Issue 时停下，核对并清理自己的工作树、本地分支和临时文件，再运行 `python3 tools/collaboration_events.py implementer pending`。其他 Issue 关闭不需要处理。
<!-- /event -->

<!-- event: pending-comment -->
这条评论在最近一次实现者回复之后发布。继续手上的工作前先读完并处理。
<!-- /event -->

<!-- event: comment pending-comment -->
打开事件链接读完整评论。回复主管或维护者的提问，按要求处理。审核意见等 PR 带上 `status:changes` 后再修正。
<!-- /event -->

<!-- event: label-mismatch -->
不需要处理。这个状态标签用于另一类事项。
<!-- /event -->

## 不做的事

- 不修改 Issue 的验收标准。范围或标准需要调整时，在 Issue 中说明，由主管修改。
- 不勾选子任务，不把 PR 标为可评审，不加 `status:approved`，不合并。
