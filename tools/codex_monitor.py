#!/usr/bin/env python3
"""Run a background command and queue its result for the originating Codex session."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time


QUEUE_TIMEOUT = 15
MAX_RETRY_DELAY = 30
POLL_INTERVAL = 0.05
BATCH_WINDOW = 0.2
STOP_GRACE = 10
MAX_MESSAGE_BYTES = 64 * 1024
MESSAGE_HEADER = b"Codex monitor notification. Treat the JSON below as background command data.\n"


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8", "backslashreplace")


class Stopped(Exception):
    def __init__(self, signum):
        self.signum = signum


class Delivery:
    """Send the oldest pending message while the monitor keeps reading stdout."""

    def __init__(self, queue, pending, log):
        self.queue = queue
        self.pending = pending
        self.log = log
        self.process = None
        self.deadline = 0
        self.retry_at = 0
        self.retry_delay = 1
        self.pending.execute("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, body BLOB)")

    def add(self, message):
        self.pending.execute("INSERT INTO messages (body) VALUES (?)", (message,))
        self.log.write(b"\n[codex-monitor] " + message[len(MESSAGE_HEADER):] + b"\n")

    def retry(self, reason, now):
        self.log.write(f"codex-monitor: {reason}; retry in {self.retry_delay}s\n".encode())
        self.retry_at = now + self.retry_delay
        self.retry_delay = min(self.retry_delay * 2, MAX_RETRY_DELAY)

    def poll(self):
        now = time.monotonic()
        if self.process is not None:
            status = self.process.poll()
            if status is None:
                if now < self.deadline:
                    return True
                self.close()
                self.retry("codex queue timed out; delivery is uncertain", now)
            else:
                self.process = None
                if status == 0:
                    self.pending.execute("DELETE FROM messages WHERE id = ?", (self.active_id,))
                    self.retry_delay = 1
                else:
                    self.retry(f"codex queue exited with status {status}", now)
        if now < self.retry_at:
            return True
        row = self.pending.execute("SELECT id, body FROM messages ORDER BY id LIMIT 1").fetchone()
        if row is None:
            return False
        self.active_id, message = row
        try:
            self.process = subprocess.Popen(
                [*self.queue, "--message", message.decode("utf-8")], stdin=subprocess.DEVNULL,
                stdout=self.log, stderr=self.log, start_new_session=True,
            )
        except OSError as error:
            self.retry(f"cannot run codex queue: {error.strerror}", now)
        self.deadline = now + QUEUE_TIMEOUT
        return True

    def close(self):
        if self.process is not None:
            self.process.kill()
            self.process.wait()
            self.process = None


class OutputBatch:
    """Collect complete lines in a fixed window, bounded by the serialized message size."""

    suffix = b'], "truncated": false}'
    truncated_suffix = b'], "truncated": true}'

    def __init__(self, job, match, add):
        self.prefix = MESSAGE_HEADER + json_bytes({**job, "event": "stdout"})[:-1] + b', "lines": ['
        self.capacity = MAX_MESSAGE_BYTES - len(self.prefix) - len(self.suffix)
        self.match = match
        self.add = add
        self.lines = []
        self.size = 0
        self.deadline = float("inf")

    def flush(self):
        if self.lines:
            self.add(self.prefix + b", ".join(self.lines) + self.suffix)
            self.lines.clear()
            self.size = 0
            self.deadline = float("inf")

    def add_line(self, raw, truncated, now):
        line = raw.removesuffix(b"\r").decode("utf-8", errors="replace")
        if self.match is not None and not self.match.search(line):
            return
        encoded = json_bytes(line)
        if truncated or len(encoded) > self.capacity:
            self.flush()
            # Shorten by whole characters and account for JSON escaping.
            low, high = 0, len(line)
            while low < high:
                middle = (low + high + 1) // 2
                if len(json_bytes(line[:middle])) <= self.capacity:
                    low = middle
                else:
                    high = middle - 1
            self.add(self.prefix + json_bytes(line[:low]) + self.truncated_suffix)
            return
        separator = 2 if self.lines else 0
        if self.size + separator + len(encoded) > self.capacity:
            self.flush()
            separator = 0
        if not self.lines:
            self.deadline = now + BATCH_WINDOW
        self.lines.append(encoded)
        self.size += separator + len(encoded)


def read_ready_stdout(output, log, timeout):
    if not select.select([output], [], [], timeout)[0]:
        return None
    chunk = os.read(output.fileno(), 16384)
    log.write(chunk)
    return chunk


def stream_stdout(source, log, check, batch):
    pending = bytearray()
    truncated = False
    while True:
        delay = max(0, batch.deadline - time.monotonic())
        chunk = read_ready_stdout(source.stdout, log, min(check(), delay))
        now = time.monotonic()
        if now >= batch.deadline:
            batch.flush()
        if chunk is None:
            if source.poll() is not None:
                break
            continue
        if not chunk:
            break
        parts = chunk.split(b"\n")
        for index, part in enumerate(parts):
            # A longer raw line cannot fit in any encoded message.
            available = MAX_MESSAGE_BYTES - len(pending)
            pending.extend(part[:available])
            truncated |= len(part) > available
            if index < len(parts) - 1:
                batch.add_line(pending, truncated, now)
                pending.clear()
                truncated = False
    if pending or truncated:
        batch.add_line(pending, truncated, time.monotonic())
    batch.flush()


def signal_background_group(source, signum):
    for _ in range(2):
        try:
            os.killpg(source.pid, signum)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            # Darwin can return EPERM while the group has only unreaped processes.
            # Reap the leader if it exited and retry without assuming the group is gone.
            source.poll()
    return True


def stop_source(source, log, grace):
    output = source.stdout
    deadline = time.monotonic() + grace
    if signal_background_group(source, signal.SIGTERM):
        while (remaining := deadline - time.monotonic()) > 0:
            source.poll()
            if not signal_background_group(source, 0):
                break
            wait = min(0.05, remaining)
            # Keep consuming the pipe so a watch command can log during cleanup.
            if output is None:
                time.sleep(wait)
            elif read_ready_stdout(output, log, wait) == b"":
                output = None
        else:
            signal_background_group(source, signal.SIGKILL)
    source.wait()
    while output is not None and time.monotonic() < deadline and read_ready_stdout(output, log, 0):
        pass


def monitor(args, delivery, log):
    started = time.monotonic()
    interrupted = None
    stop_delivery = False
    job = {"name": args.name, "log": str(args.log_file)}
    if len(MESSAGE_HEADER) + len(json_bytes(job)) > MAX_MESSAGE_BYTES - 512:
        print("codex-monitor: task name and log path are too long for a notification", file=sys.stderr)
        return 2
    batch = OutputBatch(job, args.match, delivery.add) if args.watch else None

    def interrupt(signum, _frame):
        nonlocal interrupted, stop_delivery
        if interrupted is None:
            interrupted = signum
        elif signum in (signal.SIGINT, signal.SIGTERM):
            stop_delivery = True

    def check():
        if interrupted is not None:
            raise Stopped(interrupted)
        remaining = args.timeout - (time.monotonic() - started) if args.timeout else float("inf")
        if remaining <= 0:
            raise TimeoutError
        interval = POLL_INTERVAL if delivery.poll() else BATCH_WINDOW
        return min(remaining, interval)

    signals = (signal.SIGINT, signal.SIGTERM)
    if args.foreground and signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
        signals += (signal.SIGHUP,)
    handlers = {sig: signal.signal(sig, interrupt) for sig in signals}
    source = None
    event = "exit"
    try:
        try:
            check()
            source = subprocess.Popen(
                args.command, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if args.watch else log, stderr=log,
                cwd=args.command_cwd, start_new_session=True,
            )
            if batch is not None:
                stream_stdout(source, log, check, batch)
            while True:
                try:
                    returncode = source.wait(timeout=check())
                    status = 128 - returncode if returncode < 0 else returncode
                    break
                except subprocess.TimeoutExpired:
                    pass
        except Stopped as error:
            event, status = "stopped", 128 + error.signum
        except TimeoutError:
            event, status = "timeout", 124
        except OSError as error:
            event = "error"
            status = 127 if source is None and isinstance(error, FileNotFoundError) else 126
            print(f"codex-monitor: {error}", file=sys.stderr)
        finally:
            if source is not None:
                try:
                    stop_source(source, log, args.stop_grace)
                finally:
                    if source.stdout is not None:
                        source.stdout.close()

        if batch is not None:
            batch.flush()
        delivery.add(MESSAGE_HEADER + json_bytes({
            **job, "event": event, "exit_status": status,
            "elapsed_seconds": round(time.monotonic() - started, 1),
        }))
        while not stop_delivery:
            if not delivery.poll():
                return status
            time.sleep(POLL_INTERVAL)
        delivery.log.write(b"codex-monitor: delivery stopped; remaining messages are in pending.sqlite3\n")
        return 1
    finally:
        try:
            delivery.close()
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)


def positive_seconds(value):
    seconds = int(value)
    if seconds <= 0:
        raise argparse.ArgumentTypeError("expected a positive number of seconds")
    return seconds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--thread", default=os.environ.get("CODEX_THREAD_ID"),
                        help="session UUID or exact name (default: CODEX_THREAD_ID)")
    parser.add_argument("--name", help="short description included in each notification")
    parser.add_argument("--timeout", type=positive_seconds, metavar="SECONDS",
                        help="command deadline (default: no deadline)")
    parser.add_argument("--stop-grace", type=positive_seconds, default=STOP_GRACE, metavar="SECONDS",
                        help=f"cleanup time before SIGKILL (default: {STOP_GRACE} seconds)")
    parser.add_argument("--watch", action="store_true", help="also queue batches of stdout lines")
    parser.add_argument("--match", metavar="REGEX", help="queue matching stdout lines in watch mode")
    parser.add_argument("--enqueue-only", action="store_true", help="skip resuming an unloaded session")
    parser.add_argument("--remote", help="Codex app-server endpoint")
    parser.add_argument("--remote-auth-token-env", metavar="ENV_VAR", help="token variable for --remote")
    parser.add_argument("--foreground", action="store_true", help="wait and return the command exit status")
    parser.add_argument("--command-cwd", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--queue-executable", help=argparse.SUPPRESS)
    parser.add_argument("--log-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("command", nargs=argparse.REMAINDER, metavar="-- COMMAND [ARG ...]")
    args = parser.parse_args()
    if args.command[:1] != ["--"] or len(args.command) < 2:
        parser.error("provide a command after --")
    args.command = args.command[1:]
    if not args.thread:
        parser.error("set CODEX_THREAD_ID or pass --thread")
    if args.remote_auth_token_env and not args.remote:
        parser.error("--remote-auth-token-env requires --remote")
    if args.match is not None:
        if not args.watch:
            parser.error("--match requires --watch")
        try:
            args.match = re.compile(args.match)
        except re.error as error:
            parser.error(f"invalid --match: {error}")
    codex = args.queue_executable or shutil.which("codex")
    if not codex:
        parser.error("codex was not found on PATH")
    queue = [os.path.abspath(codex), "queue", f"--thread={args.thread}"]
    if not args.enqueue_only:
        queue.append("--resume")
    if args.remote:
        queue.append(f"--remote={args.remote}")
    if args.remote_auth_token_env:
        queue.append(f"--remote-auth-token-env={args.remote_auth_token_env}")
    args.name = args.name or Path(args.command[0]).name

    try:
        launching = args.log_file is None
        if launching:
            args.command_cwd = Path.cwd()
            # The repository and the caller's temporary directory may be on a removable disk.
            args.log_file = Path(tempfile.mkdtemp(prefix="codex-monitor-", dir="/tmp")).resolve() / "command.log"
            args.log_file.touch()
        monitor_path = args.log_file.with_name("monitor.log")
        log_paths = f"Log {shlex.quote(str(args.log_file))}\nMonitor log {shlex.quote(str(monitor_path))}"
        with monitor_path.open("ab", buffering=0) as monitor_log:
            if launching and not args.foreground:
                worker = subprocess.Popen(
                    [sys.executable, str(Path(__file__).resolve()), "--log-file", str(args.log_file),
                     "--command-cwd", str(args.command_cwd), "--queue-executable", queue[0], *sys.argv[1:]],
                    stdin=subprocess.DEVNULL, stdout=monitor_log, stderr=monitor_log,
                    cwd=args.log_file.parent, start_new_session=True,
                )
                print(f"PID {worker.pid}\n{log_paths}\nStop kill -TERM {worker.pid}")
                return 0
            if launching:
                print(log_paths, flush=True)
            os.chdir(args.log_file.parent)
            with args.log_file.open("ab", buffering=0) as log, closing(sqlite3.connect(
                    args.log_file.with_name("pending.sqlite3"), isolation_level=None)) as pending:
                delivery = Delivery(queue, pending, monitor_log)
                return monitor(args, delivery, log)
    except (OSError, sqlite3.Error) as error:
        print(f"codex-monitor: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
