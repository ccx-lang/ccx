# 实现者

先读 [CCX 的协作规则](ccx-rules.md) 中的「共同约定」和实现者的两节。

进入目标检出后，按[运行监听](listener.md)选择 `ROLE=implementer` 并检查状态。首次用 Codex 的 `codex-monitor` 或 Claude Code 的 Monitor 启动 `implementer` 角色控制器。已运行就沿用，接续职责时按同一说明用原状态库重启。

收到通知后，按 `message.repo` 选定检出和该监听的状态库。按通知的 `configuration` 定位部署副本，在该目录按 `step` 找到流程步骤，再沿 `refs` 读取 Skill。流程步骤和 Skill 的当前版本已在上下文中时直接使用，缺少或已改动时重新读取。

用 `agent-control apps run github role implementer task ID --state STATE` 查询待办。`ID` 取通知的 `task`，`STATE` 沿用该仓库监听的状态文件。确认待办的 `data.repo` 与通知一致，再按 Skill 执行。

启用[草稿放行](app-setup.md#草稿放行)时，开 PR 和再次送审均保持草稿。主管退回后，核对 PR 已为草稿再推进修订。

## 实现 Issue
- id: implement-issue
- needs: github
- refs: @ccx-rules.md#实现者实现任务, @github-skills.md#implement-issue

领取并实现这项 Issue。

## 修改 PR
- id: revise-pr
- needs: github
- refs: @ccx-rules.md#实现者处理退回, @github-skills.md#revise-pr

修正这项被退回的 PR。

## 停止工作
- id: stop-work
- needs: github
- refs: @ccx-rules.md#共同约定, @github-skills.md#stop-work

停止这项已撤回的工作并确认。

## 查看新评论
- id: read-comment
- needs: github-comments
- condition: comment_candidates
- on: github.comment
- notify_only: true
- refs: @ccx-rules.md#共同约定, @github-skills.md#read-comment

核对评论的位置和作者，按当前角色处理。继续原有工作。
