# 实现者

本文是实现者的规则。开始工作前先读[合作说明](README.md)的「共同约定」和「任务的流转」。职责和权限见 [AGENTS.md 的合作模式](../../AGENTS.md#合作模式)。

会话开始时先运行 `python3 tools/collaboration_events.py implementer pending`，按列出的事项和步骤处理。下文 `steps` 标记之间的段落由[事件工具](README.md#事件工具)随事件输出。

## 领取

<!-- steps: claim -->
1. 按这个顺序处理手上的事：标题为 `revert(…)` 的 Issue 用来撤销挡住 `main` 的合并，最先领取，已领取的最先完成；其次是带 `status:changes` 的 PR；再次是已经领取的任务；都没有时才领取其他 Issue。Issue 或它的 PR 带 `status:blocked`、只在等待维护者决定的任务不算在内。
2. 只领取带 `status:ready` 的 Issue。领取前用 `gh issue view N` 读正文，用 `gh issue view N --comments` 读评论，再读 AGENTS.md 和 Issue 参考中的文档。`N` 是 Issue 编号。
3. 验收标准不清楚时，先在 Issue 中提问，不按猜测实现。
4. 领取时运行 `gh issue edit N --remove-label status:ready --add-label status:in-progress`，评论写明分支名，首行写 `角色：实现`。
<!-- /steps -->

<!-- steps: resume -->
继续这个已经领取的任务。先用 `gh pr list --json number,title,headRefName,labels` 查它的 PR。PR 带 `status:` 标签时，不做下面的步骤：`status:review` 和 `status:approved` 继续等待事件，`status:changes` 和 `status:blocked` 按本次列出的该 PR 的步骤做。没有 PR，或 PR 没有 `status:` 标签时，用 `gh issue view N` 和 `gh issue view N --comments` 重读正文和评论，用 `git worktree list` 找到自己的工作树，从没做完的一步接着做。PR 已开且全部验收标准都已完成时，只剩最后一步，请求审核。
<!-- /steps -->

<!-- steps: subtasks -->
Issue 带子任务列表时，从第一个未勾选且没有开放 PR 的子任务开始，按顺序逐项完成，一项一个 PR。上一项的 PR 合并后再开始下一项，每项另建分支并在 Issue 中评论分支名。Issue 保持 `status:in-progress`，直到主管关闭它。
<!-- /steps -->

## 实现与提交

<!-- steps: implement -->
还没有分支时，从最新的 `main` 建自己的工作树和分支，分支名用 `<type>/<主题>`，例如 `perf/target-rule-index`。Codex 会话若还没有运行监听，在主检出运行 `codex-monitor --watch --name "GitHub 事件" -- python3 -u tools/collaboration_events.py implementer watch`。
按 AGENTS.md 实现和测试。在 macOS 上开发、用 Linux 虚拟机或容器运行完整门禁时，用 `python3 tools/local_quality.py` 验证同一份暂存内容。配置与运行方法见 `docs/design/compiler.md` 的「在 macOS 上使用 Linux 环境」。除只改 Markdown 的提交外，每个提交都这样做，修正审核意见时也一样。带上性能记录、变更片段和文档。途中发现与本任务无关的问题时，按 `docs/collaboration/implementer.md` 的「反馈发现的问题」写进当前 Issue 的评论。
<!-- /steps -->

<!-- steps: check-comments -->
启动门禁前、门禁通过后、推送前和回复前，分别运行一次 `python3 tools/collaboration_events.py implementer pending`，先读完并处理列出的新评论。出现回退 Issue 时先做回退。启动门禁之前还要 `git fetch`，`main` 有新提交时先变基。`main` 只合入 Markdown 时，已有的门禁和性能记录继续有效。用 `local_quality.py` 连续运行两个阶段时，启动命令前检查一次待办。工具在 Linux 门禁前再次获取 `main`，遇到新的非 Markdown 改动就停止。运行期间的新评论由监听送达，需要时中断门禁并处理。PR 已经审核过时，变基照 `docs/collaboration/README.md` 的「与 main 同步」第 2、3 条做。门禁因主机繁忙等原因要等很久时，在 Issue 中评论一次在等什么、怎样继续，免得被当成停住了。
<!-- /steps -->

<!-- steps: open-pr -->
按 AGENTS.md 的「推送与 PR」推送分支，用 `gh pr create --draft` 开草稿 PR。PR 标题沿用 Issue 标题，子任务的 PR 按该项内容另拟标题。正文第一行写 `Role: implementer`，并写明 `Closes #N`（子任务写 `Refs #N` 和完成的是哪一项，提交说明中也不写 `Closes #N`）、逐条对应验收标准的验证命令与结果（子任务对应本项列出的验收标准）、性能结论、门禁和 macOS check 各在什么系统上运行及其结果，以及没有在本机验证的项目。
<!-- /steps -->

<!-- steps: request-review -->
Change record 通过后请求审核，`P` 是 PR 编号：新开的 PR 运行 `gh pr edit P --add-label status:review`，修正后的 PR 运行 `gh pr edit P --remove-label status:changes --add-label status:review`。Change record 失败时，按 AGENTS.md「推送与 PR」第 3 步查日志并修正。PR 保持草稿，审核通过后由主管标为可评审并运行完整 CI。
<!-- /steps -->

## 反馈发现的问题

实现者不只写代码。工作中顺便发现仓库里的其他问题时，写进正在做的 Issue 的评论，由主管决定是否另开 Issue 安排。

- **范围**不限于当前任务，仓库中的任何问题都可以，例如编译器缺陷、误导人的诊断、测试漏检、文档与实现不符、工具和协作流程中的麻烦。
- **优先反馈严重、有价值的问题**，例如生成错误的代码、误拒合法程序、检查没有真正生效，或反复浪费时间的环节。只涉及措辞或个人偏好的，以及没有依据的猜测，尽量不写。
- **写法**：评论首行写 `角色：实现`，第二行写 `问题反馈`。写明现象、影响，以及最小复现或所在的代码，知道原因时一并写上，没有验证的部分注明。一次有多个问题时编号，便于主管逐条回复。发布前先运行 `python3 tools/collaboration_events.py implementer pending` 并处理列出的新评论，因为它只列出自己最后一次评论之后的评论。
- **调查和复现交给子 Agent**：需要查清或复现的问题，派一个子 Agent 去做，自己继续当前任务，结果出来后核对一遍再写成反馈。子 Agent 使用自己的临时工作树，不改当前任务的分支，不在 GitHub 上发表内容，结束时清理。它的编译和测试同样遵守主机上的排队约定，自己的门禁运行期间不运行重负载任务。会话不能派子 Agent 时，只写已经看到的现象并注明没有验证，由主管安排调查。
- **不打断当前任务**：自己不停下来排查，不在当前 PR 中顺手修，不自己开 Issue，写完接着做，不等回复。只有问题挡住当前任务时才停下，在评论中写明受阻在哪里、需要谁处理，并把 Issue 的标签从 `status:in-progress` 改为 `status:blocked`。

## 处理审核意见

<!-- steps: read-review -->
1. 用 `gh pr view N --comments` 读审核总结和主管的评论，`N` 是 PR 编号。再用下面的命令读未解决线程中的全部意见，方括号中是意见编号：

   ```sh
   gh api graphql -F owner='{owner}' -F name='{repo}' -F number=N -f query='query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){pullRequest(number:$number){reviewThreads(first:100){nodes{isResolved path line comments(first:50){nodes{databaseId body}}}}}}}' --jq '.data.repository.pullRequest.reviewThreads.nodes[] | select(.isResolved | not) | "\(.path):\(.line)", (.comments.nodes[] | "[\(.databaseId)] \(.body)")'
   ```

2. 审核要求修改，或主管决定在本 PR 修总结中的建议时，按审核意见和主管的裁决以新提交修正，不改写已审核的提交，与 `main` 同步是唯一的例外。总结中的建议只改主管写明要改的。
3. 完整 CI 失败时，按 AGENTS.md「推送与 PR」第 3 步查日志并修正。用 `gh run list --workflow ci.yml --branch BRANCH` 找到失败的运行，用 `gh run view RUN_ID --log-failed` 看失败步骤。
4. 主管要求与 `main` 同步时，先读 `docs/collaboration/README.md` 的「与 main 同步」，照第 2、3 条把分支变基到最新的 `main`，不使用 Update branch。
<!-- /steps -->

<!-- steps: reply-review -->
按 AGENTS.md 测试，通过 macOS check 和门禁后推送，再在每个线程中回复修正所在的提交，或者说明不修改的理由。回复首行写 `角色：实现`，存入文件后运行 `gh api 'repos/{owner}/{repo}/pulls/N/comments/ID/replies' -F body=@FILE`，`ID` 是该线程第一条意见的编号。审核总结中改动范围外的问题，在 PR 评论中回复。不自行解决线程，线程由提出方确认后解决。PR 正文中的测试数量、覆盖率、验收结果或性能结论因修正而不再准确时，先用 `gh pr view N --json body --jq .body > FILE` 取出正文，改后用 `gh pr edit N --body-file FILE` 整份写回，保留首行的角色和对 Issue 的引用。全部回复后再请求复审。
<!-- /steps -->

## 等待后台任务

Codex 会话用 `codex-monitor` 运行后台门禁。安装方法见 [codex-monitor 的 README](https://github.com/ccx-lang/codex-monitor#安装)。`--name` 写明任务及结束后的下一步。按主机的排队约定，把 `cpu run --` 连同任务放在被监控命令的位置。有后台任务完成通知的其他会话可使用自己的通知。

```sh
codex-monitor --name "本机门禁，通过后提交" --stop-grace 45 -- COMMAND
```

收到退出通知后读取其中的命令日志。退出状态为 0 时核对验收结果并继续。失败时定位原因，修正后重跑。命令尚未运行时查明原因，恢复运行条件后再启动。工作目录消失时等检出恢复，再检查待办和中断命令的结果。

## 提交之后

<!-- steps: wait-next -->
手上的事都处理完后，PR 标上 `status:review` 后也一样，保持接收事件：
- Codex 会话若还没有运行监听，在主检出运行 `codex-monitor --watch --name "GitHub 事件" -- python3 -u tools/collaboration_events.py implementer watch`。监听启动后可以结束回合，新事件会作为消息送进会话。
- 其他会话不结束工作，循环运行 `python3 tools/collaboration_events.py implementer wait`，收到事件就按附带的步骤处理，处理完再运行。
<!-- /steps -->

<!-- steps: watch-next -->
Codex 会话处理完后可以结束回合，新事件会作为消息送进会话。已处理过的事件不用重复处理。监听退出时，按 `docs/collaboration/README.md` 的「在 Codex 启动监听」判断是否需要重启。需要重启且没有监听在运行时，在主检出运行 `codex-monitor --watch --name "GitHub 事件" -- python3 -u tools/collaboration_events.py implementer watch`。
其他会话处理完后继续接收 `implementer watch` 的输出，到期后重新启动。
<!-- /steps -->

<!-- steps: approved -->
PR 加上 `status:approved` 时不需要处理，主管跟进完整 CI 和合并。
<!-- /steps -->

<!-- steps: blocked -->
Issue 或 PR 加上 `status:blocked` 时，读评论中写明的原因，需要实现者处理的就处理，否则继续等待。处理完后去掉 `status:blocked`：PR 用 `gh pr edit N --remove-label status:blocked --add-label status:review` 请求审核，Issue 用 `gh issue edit N --remove-label status:blocked --add-label status:in-progress` 改回进行中。
<!-- /steps -->

<!-- steps: pull-ended -->
自己的 PR 合并或关闭后，删除为它建的工作树、本地分支和临时文件，再运行 `python3 tools/collaboration_events.py implementer pending`。Issue 还有未完成的子任务时接着做下一项，否则按列出的事项继续。
<!-- /steps -->

<!-- steps: issue-closed -->
正在做的 Issue 被关闭时停下，删除为它建的工作树、本地分支和临时文件，再运行 `python3 tools/collaboration_events.py implementer pending`，按列出的事项继续。其他 Issue 关闭时不需要处理。
<!-- /steps -->

<!-- steps: pending-comment -->
这条评论发布在实现者最后一次评论之后，继续手上的工作之前先处理它。
<!-- /steps -->

<!-- steps: comment -->
打开链接读评论全文，回复主管或维护者的提问和要求。审核意见等主管把标签改为 `status:changes` 后再处理。
<!-- /steps -->

<!-- steps: label-mismatch -->
状态标签加在了不适用的事项上，例如 `status:ready` 加在 PR 上，不需要处理。
<!-- /steps -->

## 不做的事

- 不修改 Issue 的验收标准。范围或标准需要调整时，在 Issue 中说明，由主管修改。
- 不勾选子任务，不把 PR 标为可评审，不加 `status:approved`，不合并。
