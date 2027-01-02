# GitHub App 配置

每个协作角色对应一个 GitHub App。安装版的角色入口用私钥换取令牌，使角色的操作在 GitHub 上显示为该 App 的 Bot。协作流程见[运行监听](listener.md)。

安装后，先从目标检出运行 `agent-control apps run github --preview setup-check`，按结果补齐待发布的配置。部署后运行不带 `--preview` 的配置检查。

## 开始之前

- 用你平时的 GitHub 个人账号操作。组织没有单独的登录，只要你的账号是组织的 Owner 即可。
- 每个角色一个 App，共三个，依次按[第一次创建](#第一次创建-app)完成。App 已经有了，只想多用一个仓库时，直接看[给已有的 App 增加仓库](#给已有的-app-增加仓库)。
- 下文的 `ORG` 是组织名。App 建在个人账号下时，从个人的 **Settings** 进入同名菜单。

用 `lead merge` 执行 squash 合并时，目标分支上合并提交的作者显示为创建 PR 的 App。接入前核对项目的署名要求。

### 检查工具

角色入口调用 Git、GitHub CLI（`gh`）和 OpenSSL。把它们装在系统或 Homebrew 的标准目录里。GitHub CLI 的个人登录由用户自行决定，角色命令用对应 App 的身份。 [Git](https://git-scm.com/install/) · [GitHub CLI](https://cli.github.com/) · [OpenSSL](https://openssl-library.org/source/)

### 检查 Git origin

从目标检出根目录操作。用 `git remote -v` 查看读取和推送地址，两者须指向同一个 GitHub 仓库。没有检出时用 `git clone https://github.com/OWNER/REPO.git`。没有 `origin` 时用 `git remote add origin https://github.com/OWNER/REPO.git`。要更换已有地址，分别用 `git remote set-url origin https://github.com/OWNER/REPO.git` 和 `git remote set-url --push origin https://github.com/OWNER/REPO.git`。如果旧环境里设置了冲突的 `AGENT_CONTROL_REPO`，运行 `unset AGENT_CONTROL_REPO`。[支持的地址](README.md#选择目标仓库)

## 第一次创建 App

1. 打开 `https://github.com/organizations/ORG/settings/apps/new`。也可以从头像菜单进入 **Your organizations**，点组织旁的 **Settings**，再选 **Developer settings → GitHub Apps → New GitHub App**。
2. 填写下面几项，其他保持默认。

   | 项目 | 填写 |
   | --- | --- |
   | GitHub App name | 例如 `myorg-agent-lead`。名称在整个 GitHub 中不能重复，最长 34 个字符 |
   | Homepage URL | 你的仓库地址 |
   | Webhook 的 **Active** | 取消勾选。需要推送唤醒时，以后按[可选的 Webhook 唤醒](#可选的-webhook-唤醒)启用 |
   | Repository permissions | 按[权限表](#各角色的权限)设置该角色的权限 |
   | Where can this GitHub App be installed? | **Only on this account** |

3. 点 **Create GitHub App**。在打开的设置页记下 **Client ID**，以及页面地址末尾的 App 名称（slug）。
4. 在左侧选 **Credentials → Key pairs**，点 **New key**。浏览器会下载一个 `.pem` 文件，这就是私钥，按[保存私钥](#保存私钥)处理。
5. 在左侧选 **Install App**，点组织旁的 **Install**，选 **Only select repositories**，选中目标仓库，再点 **Install**。
6. 按[填写角色配置](#填写角色配置)保存 Client ID 和 slug。

三个 App 都完成后，[创建仓库标签](#创建仓库标签)，再[检查配置](#检查配置)。GitHub 的说明见[注册 App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app)、[安装自己的 App](https://docs.github.com/en/apps/using-github-apps/installing-your-own-github-app)和[管理私钥](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps)。

### 填写角色配置

将每个 App 的 Client ID 和设置页 URL 末尾的 slug 填入目标检出的 `.agent-control/github/apps.json`。三个角色各用一个 App。角色条目只保存 `client_id` 和 `slug`，这两个字段可以提交。GitHub 拒绝已有凭据时，核对 Client ID 和 PEM 属于同一个 App，以及系统时间是否正确。各机器共用三角色配置，只放本机需要的私钥。

### 各角色的权限

创建页的 **Permissions → Repository permissions** 中，每项权限有一个下拉框，可选 **No access**、**Read-only** 或 **Read and write**。展开后按下表设置，标为“可选”的可以不设。**Organization permissions** 和 **Account permissions** 都不用设置。

| 创建页的字段 | 主管 | 实现者 | 审核者 | 用途 |
| --- | --- | --- | --- | --- |
| Contents | Read and write | Read and write | Read-only | 读取代码，推送和删除分支，合并 PR |
| Issues | Read and write | Read and write | Read-only | 读取事项，写评论，更换标签 |
| Pull requests | Read and write | Read and write | Read and write | 开 PR，提交审核，解决线程 |
| Checks | Read-only | 可选 | 可选 | 合并前核对检查结果 |
| Commit statuses | Read-only | 可选 | 可选 | 合并前核对提交状态 |
| Metadata | Read-only | Read-only | Read-only | GitHub 自动选中，不能取消 |
| Actions | Read-only（可选） | 可选 | 可选 | 私有仓库启用草稿放行时关联工作流检查 |
| Discussions、Merge queues | 可选 | 可选 | 可选 | 现有流程不使用 |
| Workflows | 可选 | 可选 | 可选 | 推送或合并 `.github/workflows/` 中的改动时需要 Read and write |

启用[跨机器版本报告](listener.md#接收发布更新)时，把参与上报的角色 App 的 **Commit statuses** 设为 **Read and write**。主管只查看时沿用 **Read-only**。版本报告以 `agent-control/version/角色` 为状态名称，供主管查看运行版本。项目的必需检查继续使用原有的 CI 状态名称。 [GitHub 提交状态权限](https://docs.github.com/en/rest/commits/statuses#create-a-commit-status)

公开仓库允许任何人读取，缺少只读权限时也可能正常工作，换成私有仓库才会返回 403 或 404，所以请按表设置。

审核者以 Pull requests 写权限提交审核，Contents 只读权限使它的批准无法计入 GitHub 要求的必需批准数。主管用角色命令核对审核结论。需要限制默认分支直推时，由仓库维护者配置 GitHub 规则集。 [GitHub 必需审核说明](https://docs.github.com/en/pull-requests/how-tos/review-pull-requests/approving-a-pull-request-with-required-reviews)

安装后的 **Configure** 页面用另一种写法列出权限。下面是必需的部分，加了可选权限时会多出几项：

| 角色 | 安装页应显示的权限 |
| --- | --- |
| 主管 | Read access to checks, commit statuses, and metadata；Read and write access to code, issues, and pull requests |
| 实现者 | Read access to metadata；Read and write access to code, issues, and pull requests |
| 审核者 | Read access to code, issues, and metadata；Read and write access to pull requests |

其中 `code` 就是创建页的 **Contents**，其余名称相同，排列顺序可能不同。各接口需要的权限见 [GitHub 的权限对照表](https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps)。

已有的 App 在 **Developer settings → GitHub Apps → Edit → Permissions & events** 修改权限。增加的权限还要由组织 Owner 到安装页批准，才会生效。

## 给已有的 App 增加仓库

不需要重新创建 App，也不用换私钥。对每个 App 做一次：

1. 打开 `https://github.com/organizations/ORG/settings/installations`。也可以从组织的 **Settings** 进入 **Third-party Access → GitHub Apps**。
2. 点 App 旁的 **Configure**。
3. 在 **Repository access** 保持 **Only select repositories**，从 **Select repositories** 选中新仓库。**不要移除列表中原有的仓库**，否则正在使用它们的角色会立即失去权限。
4. 点 **Save**，再[检查配置](#检查配置)。

上述网页流程可用默认的组织 Owner 登录完成。演练中，使用 `gh auth login` 的现有登录调用增加仓库的 API 返回 403。该 API 另有仓库管理与安装范围权限要求。[修改仓库范围](https://docs.github.com/en/apps/using-github-apps/reviewing-and-modifying-installed-github-apps) · [增加仓库 API](https://docs.github.com/en/rest/apps/installations#add-a-repository-to-an-app-installation)

## 保存私钥

私钥放在仓库外的 `~/.config/github-app-priv-key/`，其他目录用 `AGENT_CONTROL_KEYS` 指定。每个 App 只留一个，文件名以 App 的 slug 开头，后面紧跟一个点，例如 `myorg-agent-lead.private-key.pem`。

```sh
mkdir -p ~/.config/github-app-priv-key
mv ~/Downloads/myorg-agent-lead.*.pem ~/.config/github-app-priv-key/
chmod 700 ~/.config/github-app-priv-key
chmod 600 ~/.config/github-app-priv-key/*.pem
```

私钥等同于 App 的密码，不要提交、发送或贴进会话。丢失或泄露时，在 **Credentials → Key pairs** 生成新的，再删除旧的，本机的旧文件也要删除。

各角色在不同机器上运行时，每台机器只放该角色的私钥。放在同一账号下的会话都能读到全部私钥，这时角色分工靠约定，不是安全隔离。

原部署的私钥和 Webhook 密钥留在原目录即可。启动会话前设置 `AGENT_CONTROL_KEYS` 指向它。[旧配置迁移](README.md#从旧配置迁移)

## 创建仓库标签

用 `.agent-control/github/labels.json` 中的名称、颜色和说明，在目标 GitHub 仓库的 **Issues → Labels** 页面创建标签。也可以由有权限的仓库维护者逐个运行以下命令，更换仓库、名称和颜色。

```sh
gh label create status:ready --color 0e8a16 --repo OWNER/REPO
```

## 检查配置

从目标检出根目录运行默认命令检查全部角色。分机部署时加 `--role`，私钥、安装和权限只检查本机角色。两种用法均核对共享 `apps.json` 的三个角色条目。

```sh
agent-control apps run github setup-check
agent-control apps run github setup-check --role implementer
```

检查通过时退出码为 `0`，确认有缺项时为 `1`，只有请求失败或必需项未能核查时为 `2`。报告中的 `NOT CHECKED` 表示缺少前置条件或无法获取证据。GitHub 请求失败有独立诊断。App 身份和安装权限使用 App 签名查询。标签优先走公开接口。公开接口看不到标签或受到限流时，申请一个仅覆盖目标仓库、仅有 Issues 或 Pull requests 读取权限的短期安装令牌。命令只读取仓库数据，无需个人登录、不会保存凭据，也不会创建状态库。

若所有已检查的 App 都无法读取标签，在 GitHub 的 **Issues → Labels** 页面与 `labels.json` 手工核对。遇到网络失败或限流时可稍后重试。分支保护、规则集和实际会话投递由维护者在对应环境验证。查看正式部署的业务查询和通知结果，用 `agent-control apps run github role implementer check --probe`。检查维护检出的未发布配置时，在 `github` 后加 `--preview`。

### 可选配置

Webhook 唤醒、GitHub CLI 的个人登录和会话放行示例均按需要配置。检查不会将这些项目计为缺项。 [Webhook 唤醒](#可选的-webhook-唤醒) · [会话权限](permissions.md)

## 项目的送审检查

安装版角色命令使用 GitHub App 令牌推送，并停用项目的 Git 钩子，避免检出中的代码在带有 App 凭据的环境中运行。PR 作者在自己的会话中按[送审前检查](github-skills.md#送审前检查)运行项目规定的检查。

建议将必须遵守的项目检查同时放进 CI，并设为目标分支的必需检查。能在 PR 草稿阶段运行的检查，尽早在开启或更新草稿时触发。触发方式见[草稿放行](#草稿放行)。

## 草稿放行

项目需要在主管放行后才运行完整 CI 时，在检出根目录的 `.agent-control/github/drafts.json` 设置 `enabled` 为 `true`。默认值为 `false`。修改后按[更新 GitHub 应用](README.md#更新-github-应用)发布并部署，各角色沿用原状态库。主管监听启动时读取部署副本，角色操作命令每次运行时读取同一副本。

```json
{"enabled": true, "start_timeout_seconds": 600}
```

主管需要权限表中的 **Checks** 和 **Commit statuses** 读取权限。应用读取目标分支的规则集与经典保护要求。私有仓库可以给主管 App 开启 **Actions: Read-only**，以关联同一工作流的不同检查组。公开仓库的工作流数据可直接读取。使用 `agent-control apps run github setup-check` 核对配置，并由维护者确认工作流包含 `pull_request` 的 `ready_for_review` 活动。 [GitHub 工作流运行接口](https://docs.github.com/en/rest/actions/workflow-runs#list-workflow-runs-for-a-repository)

工作流可以在 `opened`、`synchronize` 和 `ready_for_review` 都触发，让轻量任务总是运行。完整任务的 `if` 设为 `${{ !github.event.pull_request.draft }}`，并将完整检查的名称设为目标分支的必需检查。这样可以观察草稿期间跳过完整任务，放行后才实际执行。任务名称要稳定。目标分支要求的每项检查都须在 `ready_for_review` 时重新报告。只在推送时报告的必需检查会被视为本轮缺失并阻止合并。 [GitHub 工作流触发器](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request) · [GitHub 必需检查](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks)

主管放行后，应用核对当前头提交的检查。放行前的失败或运行中检查继续阻止合并，直到同一检查重新报告或状态改变。GitHub Actions 以工作流身份和检查名识别跨检查组的重新报告，不同工作流的同名检查逐一核对。缺少跨检查组的对应关系时，合并命令会列出仍阻塞的旧检查及其编号。

必需检查以放行后新触发的运行作为依据，其中通过和跳过都算通过。重跑草稿阶段的工作流仍属于旧运行。必需检查未报告时，退回后重新放行，或推送新提交后重新送审。仍在运行的检查组可能还有任务尚未创建。达到 `start_timeout_seconds` 时，缺失的检查在没有运行中的工作后通知主管。

每个 PR 放行后至少要有一项检查实际报告。工作流按路径过滤时，若改动未命中任何路径，可能没有运行报告，合并会持续判为缺失。配置至少一项覆盖所有放行 PR 的检查。

一直等不到检查时，从目标检出运行 `gh pr view N --json mergeable,isDraft,statusCheckRollup`，也可查看 PR 页面的合并区。把 `N` 换成 PR 编号。若 `mergeable` 为 `UNKNOWN`，等 GitHub 算出结果再核对。目标分支有冲突时，`mergeable` 为 `CONFLICTING`，GitHub Actions 的 `pull_request` 工作流不会触发，可能一直没有检查结果。由 PR 作者在功能分支解决冲突后重新送审，按新头审核、放行，再核对新一轮检查。符合[同步条件](github-skills.md#update-base)时用同步流程。 [GitHub 工作流排错](https://docs.github.com/en/actions/how-tos/troubleshoot-workflows#triggering-event-conditions)

目标分支要求 PR 保持最新时，主管按角色流程申请同步。下一次送审仍在草稿上，审核者确认新头后由主管放行。普通模式使用相同的角色命令和新头审核。 [同步目标分支](github-skills.md#update-base)

启用草稿放行时，`approved` 从通过、失败或缺失等轮到主管处理的状态开始计时，完整 CI 仍处于 `waiting` 或 `running` 时，超过默认的 600 秒也不会触发停滞提醒。`stalls.json` 的 `approved` 按主管跟进窗口设置为正整数秒，普通模式从观察到 `status:approved` 就计时，CI 较长时可把运行时间也计入该阈值，修改后用原状态库重启主管监听。

重跑产生新的检查结果会通知主管，包括再次失败。查询失败期间保留已有待办。检查查询连续失败满 `start_timeout_seconds` 时，主管会收到一次 `unavailable` 通知，通过 `task ID` 读取 `data.release_check.error` 查看原因。重启保留已累计时间，停机时间跳过。查询恢复后照常报告新结果，相同结果沿用原待办。外部供应方原地覆盖结果且沿用原标识和时间时，查询中断期间的重跑会沿用原待办。出现失败、缺失或草稿状态持续不一致后，主管迟迟没有处理会收到停滞提醒。运行中、失败或有必需检查未报告时，合并命令会拒绝。收到状态不一致提示时，主管核对 PR 与标签，按原操作重试，或退回草稿后重新审核和放行。

放行先加 `status:approved`，再将草稿设为可评审。主管退回时先恢复草稿，再换成 `status:changes`。有当前放行记录时，这两种操作分别从 GitHub 记录批准标签、主管转为草稿的时间起等 60 秒。期满仍是已批准草稿时发送提示。重启沿用 GitHub 的事件时间。缺少当前放行记录时，已批准但仍为草稿的 PR 在发现时即提示。

## 在会话中使用角色

照平时的方式打开 Claude Code 或 Codex 会话，再让它担任一个角色，例如：

> 你是本仓库的实现者。用 `agent-control apps status github` 定位部署副本，请阅读其中的 `implementer.md`。

主管和审核者分别使用 `lead.md` 和 `reviewer.md`。角色文件给出本角色的监听入口，并链接共用的启动、检查和重启步骤。

会话的登录账号与 GitHub 角色无关。角色通过 `agent-control apps run github act` 读取和操作事项，使用当前角色的 App。会话中的沙箱和命令授权见[会话权限](permissions.md)。

## 直接使用 App 身份

安装版的角色命令使用对应 App 的安装令牌。`gh` 无须个人登录。直接运行 `gh` 或 `git push` 时，GitHub 使用本机配置的凭据。使用角色前核对[会话权限](permissions.md)。

| 现象 | 处理 |
| --- | --- |
| `Git origin` 地址错误或 `AGENT_CONTROL_REPO disagrees` | 核对当前检出的 `origin`。SSH 主机别名换成 `github.com` 的标准地址，去掉冲突的旧环境设置。地址格式见[选择目标仓库](README.md#选择目标仓库) |
| `expected one ... found 0` 或 `found 2` | 核对私钥的目录、文件名和数量 |
| 返回 401 | Client ID 与私钥不对应，或本机时间不准 |
| 返回 404 | App 没有安装到目标仓库，按[增加仓库](#给已有的-app-增加仓库)处理 |
| 返回 403 `Resource not accessible by integration` | App 缺少该项权限，或安装后没有批准新权限。这也是越权操作被拒绝时的正常结果 |

## 可选的 Webhook 唤醒

没有运行 Webhook 接收器的机器每 60 秒查询 GitHub，无需准备 Webhook Secret。启停接收器时，正在运行的角色监听可以继续工作。每个 App 有一个 Webhook 地址。角色分布在不同机器时，各机器选本机角色的 App，配置自己的 Secret 和隧道地址。所有角色在同一台机器时，只配置一个 App。

1. 在运行 Webhook 接收器的机器执行下列命令。命令把 32 个随机字节编码成十六进制字符串，直接保存为私钥目录里的 `webhook.secret`，文件权限为 `600`。如果文件已存在，命令报错并保留原文件。若文件为空，删除该空文件后重新执行。[OpenSSL 随机数命令](https://docs.openssl.org/3.5/man1/openssl-rand/)

   ```sh
   key_dir="${AGENT_CONTROL_KEYS:-$HOME/.config/github-app-priv-key}"
   (umask 077; set -C; mkdir -p "$key_dir" && openssl rand -hex 32 > "$key_dir/webhook.secret")
   ```

2. 在两个终端分别启动接收器与 HTTPS 隧道。把 `YOUR-DOMAIN` 换成实际隧道域名。从同一项目的检出启动接收器和角色监听。默认端口为 `8080`。沿用其他端口时，把两条命令中的 `8080` 都换成同一个端口。

   ```sh
   agent-control apps run github webhook --port 8080
   ```

   ```sh
   ngrok http 8080 --url https://YOUR-DOMAIN
   ```

3. 在为本机选定的 App 上启用 Webhook。把 **Webhook URL** 设为 `https://YOUR-DOMAIN/webhook`，**Content type** 设为 `application/json`。在本机编辑器打开刚生成的 `webhook.secret`，复制十六进制字符串本身并粘贴到 App 的 **Secret** 字段。主管或实现者 App 订阅 **Issues**、**Pull request**、**Pull request review**。为评论唤醒启用 **Issue comment** 和 **Pull request review comment**。审核者 App 同时订阅 **Pull request** 和 **Pull request review**。保存后在 **Recent deliveries** 检查 `ping` 是否返回 `204`。 [创建 Webhook](https://docs.github.com/en/webhooks/using-webhooks/creating-webhooks) · [验证投递签名](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)

接收器绑定 `127.0.0.1` 的所选端口，限制请求体为 1 MiB、读取时间为 5 秒。有效投递通过本地信号唤醒同一用户、同一仓库的角色监听。GitHub 不会自动重投失败的投递，监听仍按 60 秒查询兜底。 [失败投递处理](https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries)
