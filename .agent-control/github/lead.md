# 主管

先读 [CCX 的协作规则](ccx-rules.md) 中的「共同约定」和各节主管规则。安排任务和写 Issue 按其中的[主管安排任务](ccx-rules.md#主管安排任务)和[主管写 Issue](ccx-rules.md#主管写-issue)，自己开 PR 按[主管自己的 PR](ccx-rules.md#主管自己的-pr)。主管会话除 `lead` 外还要启动 `reviewer` 监听，收到送审通知后派审核者，见[主管派审核和处理结论](ccx-rules.md#主管派审核和处理结论)。

进入目标检出后，按[运行监听](listener.md)选择 `ROLE=lead` 并检查状态。首次用 Codex 的 `codex-monitor` 或 Claude Code 的 Monitor 启动 `lead` 角色控制器。已运行就沿用，接续职责时按同一说明用原状态库重启。

收到通知后，按 `message.repo` 选定检出和该监听的状态库。按通知的 `configuration` 定位部署副本，在该目录按 `step` 找到流程步骤，再沿 `refs` 读取 Skill。流程步骤和 Skill 的当前版本已在上下文中时直接使用，缺少或已改动时重新读取。

用 `agent-control apps run github role lead task ID --state STATE` 查询待办。`ID` 取通知的 `task`，`STATE` 沿用该仓库监听的状态文件。确认待办的 `data.repo` 与通知一致，再按 Skill 执行。

按 [派发待办](github-skills.md#create-issue) 逐项开放 Issue。受阻事项释放名额，恢复前先核对当前开放项。

项目允许主管开 PR 时，按[主管开 PR](github-skills.md#open-lead-pr)送审。

## 修改自己的 PR
- id: revise-own-pr
- needs: github
- refs: @ccx-rules.md#主管自己的 PR, @github-skills.md#revise-lead-pr

按退回要求修正由主管 App 创建的 PR，或按授权同步目标分支，再交给审核者。

## 处理审核结论
- id: receive-review
- needs: github
- refs: @ccx-rules.md#主管派审核和处理结论, @github-skills.md#receive-review

核对审核者对这项 PR 的结论。

审核通过后，若 PR 已落后于目标分支，放行前先[申请同步](github-skills.md#update-base)。

## 核对合并
- id: verify-release
- needs: github
- refs: @ccx-rules.md#主管放行与合并, @ccx-rules.md#主管处理合并后的问题, @github-skills.md#verify-release

核对这项 PR 的合并条件。

启用草稿放行时，核对通知的 `message.release_check.state`。检查通过后再合并。收到 `unavailable` 时，用 `task ID` 读取 `data.release_check.error` 核对查询失败的原因。失败、必需检查未报告或草稿状态不一致时，查看待办详情并按流程退回或重试放行。[草稿放行](app-setup.md#草稿放行)

## 处理阻塞
- id: resolve-block
- needs: github
- refs: @ccx-rules.md#主管安排任务, @github-skills.md#resolve-block

处理这项受阻的 Issue 或 PR。

## 查看新评论
- id: read-comment
- needs: github-comments
- condition: comment_candidates
- on: github.comment
- notify_only: true
- refs: @ccx-rules.md#主管跟进, @github-skills.md#read-comment

核对评论的位置和作者，按当前角色处理。继续原有工作。

## 跟进停滞事项
- id: work-stalled
- needs: github
- condition: stalled_candidates
- notify_only: true
- refs: @ccx-rules.md#主管跟进, @github-skills.md#follow-stalled-work

核对停滞的事项，确认下一步和负责角色。

## 空闲时
- id: lead-idle
- needs: github-idle
- condition: idle_candidates
- on: lead.idle, lead.idle_unavailable
- notify_only: true
- refs: @ccx-rules.md#空闲时的检查, @github-skills.md#handle-idle-prompt

按提示检查项目，或核对本轮空闲查询失败的仓库。
