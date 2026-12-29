#!/usr/bin/env python3
"""Exercise Codex monitor batching, retries and interruption through its command line."""

import json
import os
from pathlib import Path
import pty
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest


MONITOR = Path(__file__).resolve().parents[2] / "tools" / "codex_monitor.py"


class StopTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="codex-monitor-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.ready = self.root / "ready"
        self.queued = self.root / "queued"
        self.env = dict(os.environ, CODEX_THREAD_ID="test-thread", TMPDIR=str(self.root),
                        PATH=f"{self.root}{os.pathsep}{os.environ['PATH']}")
        codex = self.root / "codex"
        codex.write_text(f"#!{sys.executable}\n" + """
import json
import os
from pathlib import Path
import sys
import time

root = Path(__file__).resolve().parent
assert Path.cwd().is_dir()
message = sys.argv[sys.argv.index("--message") + 1]
event = json.loads(message.split("\\n", 1)[1])
with (root / "attempts").open("a") as stream:
    print(json.dumps([len(message.encode("utf-8")), event]), file=stream)
if os.environ.get("FAIL_QUEUE") and not (root / "queue-up").exists():
    (root / "queue-failed").touch()
    sys.exit(2)
if os.environ.get("HOLD_QUEUE"):
    (root / "delivering").touch()
    while not (root / "release").exists():
        time.sleep(0.01)
with (root / "queued").open("a") as stream:
    print(json.dumps(event), file=stream)
""", encoding="utf-8")
        codex.chmod(0o755)

    def tearDown(self):
        # Only remove the private directories this test's Codex substitute observed.
        for directory in {Path(event["log"]).parent for _, event in self.records("attempts")}:
            if directory.parent == Path("/tmp").resolve() and directory.name.startswith("codex-monitor-"):
                shutil.rmtree(directory)

    def wait_for(self, path):
        deadline = time.monotonic() + 8
        while not path.exists():
            self.assertLess(time.monotonic(), deadline, f"missing {path}")
            time.sleep(0.01)

    def start(self, cleanup, *options, prefix=()):
        gate = """
import os
from pathlib import Path
import signal
import time

def clean_up(_signum, _frame):
""" + cleanup + """
signal.signal(signal.SIGTERM, clean_up)
Path("starting").write_text(str(os.getpid()))
Path("starting").rename("ready")
time.sleep(30)
"""
        return [sys.executable, *prefix, str(MONITOR), "--foreground", *options,
                "--", sys.executable, "-c", gate]

    def kill_source(self):
        if self.ready.exists():
            try:
                os.killpg(int(self.ready.read_text()), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def run_and_stop(self, command):
        with subprocess.Popen(command, cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                self.wait_for(self.ready)
                process.terminate()
                _, stderr = process.communicate(timeout=18)
                self.assertEqual(process.returncode, 143, stderr.decode(errors="replace"))
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(self.ready.read_text()), 0)
            finally:
                self.kill_source()
                if process.poll() is None:
                    process.kill()
        return self.check_stopped(143)

    def check_stopped(self, status):
        self.assertTrue(self.queued.exists(), "missing completion notification")
        [event] = [json.loads(line) for line in self.queued.read_text().splitlines()]
        self.assertEqual((event["event"], event["exit_status"]), ("stopped", status))
        return event

    def watch_command(self, source, *options, prefix=()):
        return [sys.executable, *prefix, str(MONITOR), "--foreground", "--watch", *options,
                "--", sys.executable, "-u", "-c", source]

    def records(self, file="queued"):
        path = self.root / file
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines(keepends=True) if line.endswith("\n")]

    def test_completion_reports_success_failure_missing_command_and_timeout(self):
        missing = self.root / "missing"
        for options, command, event, status in (
            ([], [sys.executable, "-c", "print('done')"], "exit", 0),
            ([], [sys.executable, "-c", "raise SystemExit(19)"], "exit", 19),
            ([], [str(missing)], "error", 127),
            ([], [str(self.root)], "error", 126),
            (["--timeout", "1"], [sys.executable, "-c", "import time; time.sleep(20)"], "timeout", 124),
        ):
            with self.subTest(status=status):
                self.queued.unlink(missing_ok=True)
                args = [sys.executable, str(MONITOR), "--foreground", *options, "--", *command]
                result = subprocess.run(args, cwd=self.root, env=self.env, capture_output=True, timeout=8)
                self.assertEqual(result.returncode, status, result.stderr)
                [notice] = self.records()
                self.assertEqual((notice["event"], notice["exit_status"]), (event, status))
                if status == 0:
                    self.assertEqual(Path(notice["log"]).read_text(), "done\n")

    def test_sigint_stops_command_and_reports_interruption(self):
        cleanup = '    Path("cleaned").touch()\n    raise SystemExit(0)\n'
        with subprocess.Popen(self.start(cleanup), cwd=self.root, env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                self.wait_for(self.ready)
                process.send_signal(signal.SIGINT)
                _, stderr = process.communicate(timeout=8)
                self.assertEqual(process.returncode, 130, stderr)
                self.assertTrue((self.root / "cleaned").exists())
                self.check_stopped(130)
            finally:
                self.kill_source()
                if process.poll() is None:
                    process.kill()

    def test_detached_monitor_reports_exit_after_checkout_disappears(self):
        checkout = self.root / "checkout"
        checkout.mkdir()
        script = checkout / MONITOR.name
        shutil.copy2(MONITOR, script)
        release = self.root / "release"
        source = f"""
import os
from pathlib import Path
import time

assert Path.cwd() == Path({str(checkout)!r})
Path({str(self.ready)!r}).touch()
deadline = time.monotonic() + 8
while not Path({str(release)!r}).exists() and time.monotonic() < deadline:
    time.sleep(0.01)
try:
    os.getcwd()
except FileNotFoundError:
    print("working directory disappeared")
    raise SystemExit(19)
raise SystemExit(20)
"""
        args = [sys.executable, str(script), "--name", "checkout test", "--", sys.executable, "-c", source]
        result = subprocess.run(args, cwd=checkout, env=dict(self.env, TMPDIR=str(checkout), FAIL_QUEUE="1"),
                                capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        pid = int(result.stdout.splitlines()[0].split()[1])
        log = Path(shlex.split(result.stdout.splitlines()[1])[1])
        try:
            self.wait_for(self.ready)
            shutil.rmtree(checkout)
            release.touch()
            self.wait_for(self.root / "queue-failed")
            self.assertFalse(self.queued.exists())
            self.assertTrue(log.with_name("pending.sqlite3").is_file())
            self.assertEqual(log.read_text().strip(), "working directory disappeared")
            (self.root / "queue-up").touch()
            self.wait_for(self.queued)
            deadline = time.monotonic() + 5
            while not self.records():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            [notice] = self.records()
            self.assertEqual((notice["event"], notice["exit_status"]), ("exit", 19))
            self.assertEqual(Path(notice["log"]), log)
        finally:
            release.touch()
            (self.root / "queue-up").touch()
            # Once accepted, the detached monitor deletes its record and exits.
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
                if status.returncode or status.stdout.lstrip().startswith("Z"):
                    break
                time.sleep(0.025)
            else:
                os.kill(pid, signal.SIGKILL)

    def test_watch_flushes_a_batch_while_the_command_is_idle(self):
        source = """
from pathlib import Path
import time

print("ERROR first")
print("ignored")
time.sleep(0.04)
print("ERROR second")
deadline = time.monotonic() + 5
while not Path("queued").exists() and time.monotonic() < deadline:
    time.sleep(0.01)
assert Path("queued").exists(), "batch was not sent while the source was still open"
print("ERROR third")
"""
        result = subprocess.run(self.watch_command(source, "--match", "ERROR"), cwd=self.root,
                                env=self.env, capture_output=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        first, second, done = self.records()
        self.assertEqual(first["lines"], ["ERROR first", "ERROR second"])
        self.assertEqual(second["lines"], ["ERROR third"])
        self.assertEqual(done["event"], "exit")

    def test_watch_default_has_no_deadline(self):
        clock = """
from pathlib import Path
import runpy
import sys
import time

monotonic = time.monotonic
later = Path("later").resolve()
time.monotonic = lambda: monotonic() + (3600 if later.exists() else 0)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        source = """
from pathlib import Path
import time

Path("later").touch()
time.sleep(0.2)
print("still monitoring")
"""
        result = subprocess.run(self.watch_command(source, prefix=("-c", clock)), cwd=self.root,
                                env=self.env, capture_output=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        output, done = self.records()
        self.assertEqual(output["lines"], ["still monitoring"])
        self.assertEqual(done["event"], "exit")
        self.assertGreaterEqual(done["elapsed_seconds"], 3600)

    def test_watch_keeps_reading_and_retries_in_order_after_failure(self):
        source = """
from pathlib import Path
import time

print("event first")
while not Path("queue-failed").exists():
    time.sleep(0.01)
for _ in range(64):
    print("x" * 8192)
print("event last")
Path("produced").touch()
"""
        command = self.watch_command(source, "--match", "^event")
        with subprocess.Popen(command, cwd=self.root, env=dict(self.env, FAIL_QUEUE="1"),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                self.wait_for(self.root / "produced")
                self.assertFalse(self.queued.exists())
                (self.root / "queue-up").touch()
                _, stderr = process.communicate(timeout=8)
                self.assertEqual(process.returncode, 0, stderr)
            finally:
                (self.root / "queue-up").touch()
                if process.poll() is None:
                    process.kill()
        first, second, done = self.records()
        self.assertEqual([first["lines"], second["lines"]], [["event first"], ["event last"]])
        self.assertEqual(done["event"], "exit")
        attempts = self.records("attempts")
        self.assertEqual(attempts[0], attempts[1])
        self.assertIn(b"x" * 8192, Path(done["log"]).read_bytes())

    def test_watch_caps_encoded_messages_and_splits_large_batches(self):
        source = """
print("宽" * 14000)
print("\\t" * 14000)
print("💡" * 20000)
print("tail")
"""
        result = subprocess.run(self.watch_command(source), cwd=self.root, env=self.env,
                                capture_output=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        wide, escaped, truncated, tail, done = self.records()
        self.assertEqual(wide["lines"], ["宽" * 14000])
        self.assertEqual(escaped["lines"], ["\t" * 14000])
        self.assertFalse(wide["truncated"] or escaped["truncated"])
        self.assertTrue(truncated["truncated"])
        self.assertEqual(truncated["lines"], ["💡" * len(truncated["lines"][0])])
        self.assertEqual(tail["lines"], ["tail"])
        self.assertEqual(done["event"], "exit")
        sizes = [size for size, _ in self.records("attempts")]
        self.assertLessEqual(max(sizes), 65536)
        self.assertGreater(sizes[2], 65000)

    def test_second_interrupt_keeps_pending_messages_on_disk(self):
        command = self.watch_command('import time; print("pending"); time.sleep(20)')
        with subprocess.Popen(command, cwd=self.root, env=dict(self.env, FAIL_QUEUE="1"),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                self.wait_for(self.root / "queue-failed")
                process.terminate()
                _, first = self.records("attempts")[0]
                log = Path(first["log"]).with_name("monitor.log")
                deadline = time.monotonic() + 5
                while b'"event": "stopped"' not in log.read_bytes():
                    self.assertLess(time.monotonic(), deadline, "missing stop notification in the outbox")
                    time.sleep(0.01)
                process.terminate()
                _, stderr = process.communicate(timeout=8)
                self.assertEqual(process.returncode, 1, stderr)
            finally:
                (self.root / "queue-up").touch()
                if process.poll() is None:
                    process.terminate()
        database = sqlite3.connect(log.with_name("pending.sqlite3"))
        try:
            pending = database.execute("SELECT body FROM messages ORDER BY id").fetchall()
        finally:
            database.close()
        self.assertEqual([json.loads(body.split(b"\n", 1)[1])["event"] for body, in pending],
                         ["stdout", "stopped"])

    def test_retries_process_group_signal_on_darwin_eperm(self):
        inject = """
import errno
import os
from pathlib import Path
import runpy
import sys

killpg = os.killpg
root = Path.cwd()
def with_race(pid, signum):
    marker = root / f"eperm-{signum}"
    if not marker.exists():
        marker.touch()
        raise PermissionError(errno.EPERM, "Operation not permitted")
    return killpg(pid, signum)
os.killpg = with_race
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        self.run_and_stop(self.start('    Path("cleaned").touch()\n    raise SystemExit(0)\n',
                                     prefix=("-c", inject)))
        self.assertTrue((self.root / f"eperm-{signal.SIGTERM}").exists())
        self.assertTrue((self.root / "eperm-0").exists())
        self.assertTrue((self.root / "cleaned").exists())

    def test_default_grace_allows_five_seconds_and_drains_watch_output(self):
        cleanup = (
            '    time.sleep(5)\n'
            '    print("x" * 262144, flush=True)\n'
            '    Path("cleaned").touch()\n'
            '    raise SystemExit(0)\n'
        )
        result = self.run_and_stop(self.start(cleanup, "--watch", "--match", "^event:"))
        self.assertTrue((self.root / "cleaned").exists())
        self.assertEqual(Path(result["log"]).read_bytes(), b"x" * 262144 + b"\n")

    def test_kills_command_at_configured_grace(self):
        result = self.run_and_stop(self.start('    time.sleep(5)\n    Path("cleaned").touch()\n',
                                              "--stop-grace", "1"))
        self.assertGreaterEqual(result["elapsed_seconds"], 1)
        self.assertFalse((self.root / "cleaned").exists())

    def test_foreground_terminal_close_cleans_up_and_notifies(self):
        command = self.start('    Path("cleaned").touch()\n    raise SystemExit(0)\n')
        pid, terminal = pty.fork()
        if pid == 0:
            try:
                os.chdir(self.root)
                os.execve(command[0], command, self.env)
            finally:
                os._exit(127)
        reaped = False
        try:
            try:
                self.wait_for(self.ready)
            finally:
                os.close(terminal)
            deadline = time.monotonic() + 8
            while True:
                finished, status = os.waitpid(pid, os.WNOHANG)
                if finished:
                    reaped = True
                    break
                self.assertLess(time.monotonic(), deadline, "foreground monitor did not exit")
                time.sleep(0.01)
            self.assertEqual(os.waitstatus_to_exitcode(status), 129)
            self.check_stopped(129)
            self.assertTrue((self.root / "cleaned").exists())
        finally:
            self.kill_source()
            if not reaped:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)

    def test_hangup_during_delivery_preserves_notification(self):
        command = [sys.executable, str(MONITOR), "--foreground", "--", sys.executable, "-c", "pass"]
        with subprocess.Popen(command, cwd=self.root, env=dict(self.env, HOLD_QUEUE="1"),
                              start_new_session=True, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            release = self.root / "release"
            try:
                self.wait_for(self.root / "delivering")
                os.killpg(process.pid, signal.SIGHUP)
                release.touch()
                _, stderr = process.communicate(timeout=8)
                self.assertEqual(process.returncode, 0, stderr.decode(errors="replace"))
            finally:
                release.touch()
                if process.poll() is None:
                    process.kill()
        [event] = [json.loads(line) for line in self.queued.read_text().splitlines()]
        self.assertEqual((event["event"], event["exit_status"]), ("exit", 0))


if __name__ == "__main__":
    unittest.main()
