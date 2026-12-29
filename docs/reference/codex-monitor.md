# Codex 后台命令通知

[`tools/codex_monitor.py`](../../tools/codex_monitor.py) 启动独立的后台进程，立即打印 PID 和日志路径。默认从 `CODEX_THREAD_ID` 取得当前会话。用 `--thread` 可以指定会话 UUID 或精确名称。脚本需要 macOS 或 Linux、Python 3.9 及支持 `codex queue --resume` 的 Codex CLI。

```sh
python3 tools/codex_monitor.py --name '后台检查' -- sh -c 'sleep 1 && printf "check complete\n"'
```

日志和待发消息存在本机 `/tmp` 的专用目录。命令的标准输出和标准错误写入 `command.log`，入队结果写入同目录下的 `monitor.log`。子命令沿用调用时的工作目录。工作目录消失导致子命令退出时，监控仍从本机目录投递通知。任务结束时会向会话排入一条通知，附上任务名称、命令日志路径、退出状态和耗时。结束当前回合后，后台进程仍会运行。收到通知后，会话可以读取日志并继续原任务。已有回合在运行时，通知按 Codex 的队列顺序处理。监控需要排队的编译和测试时，把 `cpu run --` 一同放到被监控命令的位置。

用启动时打印的 `kill -TERM PID` 可以停止任务。`--foreground` 收到终端关闭发出的 `SIGHUP` 时也会停止任务并通知。停止或超时时，监控先向命令的进程组发送 `SIGTERM`，默认留 10 秒清理，到期后强制结束仍在运行的组成员。用 `--stop-grace SECONDS` 调整这段时间。运行包含远端清理的 [`local_quality.py`](../../tools/local_quality.py) 时，可以加 `--stop-grace 45`。

默认使用 `codex queue --resume`。目标已卸载时，Codex 会尝试在本机 daemon 或 `--remote` 指定的服务上恢复它。远端需要认证时，用 `--remote-auth-token-env ENV_VAR` 指定持有令牌的环境变量。队列接受消息而恢复失败时，Codex 把警告写入日志，消息留在队列中。只需要入队时加 `--enqueue-only`。

用 `--watch` 可把标准输出推送到会话。每批从首条匹配行起收集 200 毫秒，命令结束时立即将剩余行加入待发队列。下例用 `--match REGEX` 只推送包含 `ERROR` 或 `FATAL` 的行。省略 `--match` 时收集所有行。

```sh
python3 tools/codex_monitor.py --watch --match 'ERROR|FATAL' -- tail -n 0 -F app.log
```

后台任务和监听默认无时限。可用 `--timeout SECONDS` 给命令指定时限。可以选择会及时刷新标准输出的事件源，例如带 `-u` 的 Python 脚本。

推送的整条消息上限为 64 KiB，包含通知说明、元数据和 JSON 编码后的 `lines` 数组。批次超限时按行拆成多条消息。单行超限时发送能放入一条消息的开头，并标记 `truncated`。过滤最多检查每行开头的 64 KiB，`command.log` 保留读到的完整输出。

入队失败时，工具会继续收集日志，并按顺序重试未送达的消息。重试间隔从 1 秒逐步增加到最多 30 秒。命令结束后，完成通知排在待发批次之后。若 Codex 已接受消息但确认超时，重试可能送出重复消息。再次发送 `SIGINT` 或 `SIGTERM` 可停止重试，剩余消息保留在 `pending.sqlite3`，详情见 `monitor.log`。

`--foreground` 等到任务和通知处理完再退出。正常完成时返回命令的退出状态，超时返回 124，无法启动的命令返回 126 或 127，主动中止投递时返回 1。
