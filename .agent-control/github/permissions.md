# 会话权限

第一次克隆或安装时，可以从终端准备框架与目标检出，也可以在会话中批准所需的命令。角色的凭据、状态路径和网络策略由部署者配置。已有待办在重启时沿用原状态库。[角色监听指南](listener.md)

## Codex

默认工作区沙箱内的命令不能联网。Git 克隆和拉取、从包索引安装框架、角色的 GitHub 操作及监听查询都会受影响。常见现象是 Git 报 `Could not resolve host`、pip 无法连接包索引，或监听的 GitHub 查询报连接失败。[Codex 沙箱](https://learn.chatgpt.com/docs/sandboxing)

启动 `codex-monitor` 时，按[监听指南](listener.md#启动与重启)为这一条命令单独申请沙箱外执行，使其调用的 `codex queue` 可以访问 Codex 会话数据库。会话的其它命令继续使用自己的审批策略。

需要减少逐条确认时，可在目标检出用 `codex --approve-for-me` 启动 CLI。桌面端可在权限菜单选择 **Approve for me**。工作区沙箱继续限制网络。需要联网的命令单独提出请求，由自动审核按会话意图与现行策略批准或拒绝。获准的命令可能在沙箱外运行，使用本机可用的文件和凭据。审核拒绝、需要人工决定或组织策略限制时，操作仍可能停下。[自动审核](https://learn.chatgpt.com/docs/sandboxing/auto-review) · [CLI 选项](https://learn.chatgpt.com/docs/cli/reference#global-flags)

自行放行命令前检查程序、参数和它能调用的脚本。在沙箱内开放域名后，能访问该域名的程序也可能使用本机已有凭据。直接运行 `gh` 或 `git push` 使用本机配置的凭据，如果已登录个人 GitHub 账号，就会以个人身份操作。日常角色操作通过 `agent-control apps run github act` 使用对应 App。启用受管网络代理的环境如果把 GitHub 解析到 `198.18.0.0/15` 等保留地址，请求可能报 `local/private network addresses are blocked` 或 CONNECT 403，即使域名已获准。由部署者按本机 DNS 和组织网络策略处理。[角色凭据](app-setup.md#直接使用-app-身份)

## 可选的角色规则

从安装后的 `.agent-control/github/README.md` 查看本版本的示例。Codex 和 Claude Code 可以按单个角色配置。先用 `uv tool dir` 核对工具环境，再替换规则中的解释器绝对路径和角色。用 `-I` 启动安装包的角色入口，工具环境和 Git、GitHub CLI、OpenSSL 的可执行文件需要位于会话不可写的目录中。[Python 隔离模式](https://docs.python.org/3/using/cmdline.html#cmdoption-I) · [Codex 命令规则](https://learn.chatgpt.com/docs/agent-configuration/rules)

Codex 的 `allow` 可让匹配命令在沙箱外执行，使用宿主机网络与权限。安装版示例只免询问状态路径和状态查询。读取 GitHub、发布正文和行内意见、改动 GitHub 或启动联网监听都按会话审批策略处理。正文与行内意见的文件参数会把内容发给 GitHub，即使程序不能被会话改动，检出内的敏感文件或标准输入也可能泄露。建议项目默认使用审批。检查规则时，使用 `codex execpolicy check` 核对所选角色及其他角色的命令。

## Claude Code

需要启用示例时，核对安装后的规则并在本机合并所需条目。用 `/permissions` 和 `/sandbox` 查询生效设置。若要停用，将本机添加的条目移除并重开会话。[设置作用域](https://code.claude.com/docs/en/settings#settings-files-and-who-they-affect)

启用 Bash 沙箱前，确认沙箱内的 GitHub HTTPS 可用。Linux 需要 `bubblewrap` 和 `socat`。macOS 上的旧版 `gh` 可能报 `x509: OSStatus -26276`。此前用 `gh` 2.108.0 配合指向可信 CA 证书包的 `SSL_CERT_FILE` 验证成功。[TLS 排错](https://code.claude.com/docs/en/sandbox-troubleshooting#gh-gcloud-or-terraform-fails-tls-verification-on-macos)

角色应用的 GitHub 命令用独立的 Git 配置推送。用户另外放行的 Git 命令仍可能调用检出中已有的钩子，某些 `git fetch` 参数也会启动外部程序。结束本地待办的 `cancel` 保留会话审批。旧协作目录的自选授权可以逐项移除，按[迁移说明](README.md#从旧配置迁移)替换为新入口。

普通 `init` 应用可用工作区内的状态文件、本地 `emit` 和 `wait` 完成试用。外部服务的网络与目录权限由部署者配置。
