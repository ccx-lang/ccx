# 审核者

本文是审核者的规则。开始工作前先读[合作说明](README.md)的「共同约定」和「任务的流转」。职责和权限见 [AGENTS.md 的合作模式](../../AGENTS.md#合作模式)。

审核者是主管为每轮审核新派的子 Agent，只依据 Issue、AGENTS.md、合作说明和 PR 本身做判断，不沿用实现者或主管的结论。主管在线程或 PR 评论中写明的裁决除外：对裁决仍有异议时写进总结，不再列为必须修改。

## 审核步骤

1. 读 AGENTS.md、合作说明、Issue、PR 正文、完整改动（`gh pr diff N`）、提交列表和 Change record 的结果（`gh pr checks N`）。PR 在审核期间是草稿，完整 CI 在审核通过后才运行，不等它。复审时还要读上一轮总结、主管对建议的决定和各线程的回复。
2. 逐条核对验收标准，子任务的 PR 核对本项列出的验收标准，再按 AGENTS.md 检查：契约与回归防护，包括测试能否检出旧错误；文档是否同步；提交格式与粒度；变更片段；改动代码的提交的性能记录和结论。PR 声称修复前失败的测试，能复现时就复现。
3. 需要运行时，把 PR 的头提交导出到自己的临时目录，运行针对性的测试或 `make check`。不运行 `make performance`。完整门禁只在主管确认没有其他角色的门禁在运行后启动。审核通过后的完整 CI 会在 Linux 上运行完整门禁和自举。
4. 提交评论式审核，写法见下节。
5. 复审时核对每个线程，以及主管决定在本 PR 修的建议。修正到位或接受了不修改的理由的线程由审核者解决，否则在线程中说明。同时检查新提交有没有引入新问题。同步 `main` 后的复审只核对 `git range-diff` 显示的差异。
6. 审核结束后删除自己建的工作树、本地分支和临时文件，再向主管报告结论和总结的链接。

## 审核意见的写法

同一账号不能批准或驳回自己的 PR，所以审核的 `event` 固定为 `COMMENT`。

- 每个必须修改的问题写成一条行内意见，写明问题、触发条件或反例，以及期望的结果。行内意见形成的线程在解决前会阻止合并，所以只用于必须修改的问题。
- 行内意见只能挂在改动涉及的行上。改动范围外的问题写在总结中，必须修改的同样标明，主管据此不放行。
- 不阻止合并的建议写在总结中，改不改由主管决定。
- 总结第一行写 `角色：审核`，第二行写 `结论：通过` 或 `结论：需修改`，随后列出核对过的验收条目、发现的问题、建议，以及没有验证的部分和原因。

```sh
# 一次提交总结和行内意见。review.json 的格式：
# {"event": "COMMENT", "body": "角色：审核\n结论：需修改\n…",
#  "comments": [{"path": "src/x.ccx", "line": 12, "side": "RIGHT", "body": "…"}]}
gh api repos/ccx-lang/ccx/pulls/N/reviews --input review.json

# 列出评论线程及其编号和状态
gh api graphql -F number=N -f query='query($number: Int!) {
  repository(owner: "ccx-lang", name: "ccx") { pullRequest(number: $number) {
    reviewThreads(first: 100) { nodes { id isResolved path line
      comments(first: 20) { nodes { body } } } } } } }'

# 解决一个线程
gh api graphql -f id=THREAD_ID -f query='mutation($id: ID!) {
  resolveReviewThread(input: {threadId: $id}) { thread { isResolved } } }'
```

## 不做的事

- 不修改代码，不推送提交。
- 不改标签，不合并。
