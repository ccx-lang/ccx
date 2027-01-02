# 审核者

先读 [CCX 的协作规则](ccx-rules.md) 中的「共同约定」和[审核者](ccx-rules.md#审核者)一节。

长期负责一个仓库的审核时，在目标检出按[运行监听](listener.md)选择 `ROLE=reviewer`，启动或接续本角色的监听。由主管[按 PR 派出](listener.md#按-pr-派出审核者)时，直接按交接的仓库、PR 编号、当前头提交和审核范围执行下方的审核步骤。临时审核会话只需调用审核者命令。

收到通知后，按 `message.repo` 选定检出和该监听的状态库。按通知的 `configuration` 定位部署副本，在该目录按 `step` 找到流程步骤，再沿 `refs` 读取 Skill。流程步骤和 Skill 的当前版本已在上下文中时直接使用，缺少或已改动时重新读取。

用 `agent-control apps run github role reviewer task ID --state STATE` 查询待办。`ID` 取通知的 `task`，`STATE` 沿用该仓库监听的状态文件。确认待办的 `data.repo` 与通知一致，再按 Skill 执行。

启用[草稿放行](app-setup.md#草稿放行)时，收到待办后照常审核草稿，保持草稿状态直到主管放行。

## 审核 PR
- id: review-pr
- needs: github
- refs: @ccx-rules.md#审核者, @github-skills.md#review-pr

审核这项 PR 的当前版本。

### 查看 PR 和确定复审范围

通过 Skill 中的 `inspect` 读取讨论和当前头提交。在返回的 PR 页面看 **Files changed**、标题旁的草稿状态和 **Checks**。需要用命令读取时，可以在已有读取权限的 `gh` 会话中把 `N` 和 `REPO` 换成事项编号和目标仓库。

```sh
gh pr view N --repo REPO --json headRefOid,isDraft,statusCheckRollup
gh pr diff N --repo REPO
```

核对 `headRefOid` 与待审核提交一致，`isDraft` 表示是否为草稿，`statusCheckRollup` 给出当前头提交已报告的检查。在结论中指出失败的检查。 [PR 状态字段](https://cli.github.com/manual/gh_pr_view) · [读取 PR 差异](https://cli.github.com/manual/gh_pr_diff)

复审先读上轮结论。上轮审核的头提交 `OLD_HEAD` 仍是当前头 `SHA` 的祖先时，只复核新增差异及其影响的交付要求，并对 `SHA` 提交结论。在审核工作树中核对祖先关系并读取差异。

```sh
git --no-replace-objects merge-base --is-ancestor OLD_HEAD SHA
git --no-replace-objects diff OLD_HEAD SHA
```

经授权同步目标分支并改写历史时，按[比较同步前后的补丁](#比较同步前后的补丁)核对。旧审核范围或差异证据无法还原时，完整审查当前 PR。

### 准备和清理审核工作树

从目标检出根目录执行这些命令。确保仓库已忽略 `.agent-control-worktrees/`。需要只在本机忽略时，把 `/.agent-control-worktrees/` 加到 `git rev-parse --git-path info/exclude` 返回的排除文件，再核对忽略规则。`N` 是 PR 编号，`SHA` 是待审核的头提交。

```sh
git check-ignore .agent-control-worktrees/ &&
git fetch origin pull/N/head &&
git worktree add --detach .agent-control-worktrees/review-N SHA
```

验证结束并提交审核后，先检查工作树并清理本次生成的临时文件，保留归属未确认的改动。再用 Git 移除工作树。父目录为空时，删除父目录。

```sh
git -C .agent-control-worktrees/review-N status --short --ignored
git worktree remove .agent-control-worktrees/review-N
rmdir .agent-control-worktrees
```

### 比较同步前后的补丁

按[同步目标分支](github-skills.md#update-base)核对原批准和四个提交号后，在审核工作树对照变基前后两段补丁。此命令沿用本地 Git 命令的会话审批。

```sh
git --no-replace-objects range-diff OLD_BASE..OLD_HEAD NEW_BASE..NEW_HEAD
```

核对变化的配对提交及新增、移除的提交。未配对的提交分别查看原补丁和新补丁。结合目标分支的变动与新提交的实际差异，区分补丁上下文变化、补入的项目记录、冲突解决和业务改动。 [Git range-diff](https://git-scm.com/docs/git-range-diff)

## 查看新评论
- id: read-comment
- needs: github-comments
- condition: comment_candidates
- on: github.comment
- notify_only: true
- refs: @ccx-rules.md#共同约定, @github-skills.md#read-comment

核对评论的位置和作者，按当前角色处理。继续原有工作。
