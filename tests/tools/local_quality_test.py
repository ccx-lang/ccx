#!/usr/bin/env python3
"""Exercise the local gate CLI with real Git snapshots and substitute gate commands."""

import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[2]

MAKE = r'''
import json, os, pathlib, signal, subprocess, sys, time

repo = pathlib.Path.cwd()
fixture = pathlib.Path(os.environ["LOCAL_QUALITY_FIXTURE"])
target = sys.argv[1]
case = (fixture / "case").read_text()
with (fixture / "invocations").open("a") as output:
    output.write(target + "\n")

def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()

if case == f"fail-{target}":
    sys.exit(7)
if case == "change-index" and target == "quality":
    host = fixture / "host"
    (host / "candidate").write_text("staged during Linux\n")
    subprocess.run(["git", "add", "candidate"], cwd=host, check=True)
if case in ("new-code", "new-markdown") and target == "check-macos":
    upstream = fixture / "upstream"
    change = upstream / ("main-change.md" if case == "new-markdown" else "main-change.ccx")
    change.write_text("arrived during macOS\n")
    subprocess.run(["git", "add", "."], cwd=upstream, check=True)
    subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-qm", "Advance main"],
                   cwd=upstream, check=True)
if case == f"interrupt-{target}":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(45)"])

    def terminate(_signum, _frame):
        child.wait()
        sys.exit(143)

    signal.signal(signal.SIGTERM, terminate)
    starting = fixture / "starting"
    starting.write_text(json.dumps([os.getpid(), child.pid]))
    starting.replace(fixture / "started")
    time.sleep(45)
    sys.exit(9)

sys.path.insert(0, str(repo / "tools"))
from performance_records import measured_tree
head, tree = git("rev-parse", "HEAD"), git("write-tree")
measured = measured_tree(tree, repo=repo)
records = pathlib.Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")) / "ccx-quality"
if target == "check-macos":
    records = records / "macos"
    receipt = f"head {head}\nsystem Darwin\n"
else:
    assert not (repo / "removed").exists()
    assert (repo / "candidate").read_text() == "staged\n"
    report = repo / "build" / "quality" / "run-fixture"
    report.mkdir(parents=True)
    (report / "checks.log").write_text("passed\n")
    receipt = f"report {report}\nhead {head}\nsystem Linux\n"
    if case == "wrong-receipt":
        receipt = receipt.replace("system Linux", "system Darwin")
records.mkdir(parents=True, exist_ok=True)
(records / ("bad-key" if case == "wrong-key" and target == "quality" else measured)).write_text(receipt)
'''

RUNNER = r'''
import os, pathlib, subprocess, sys

worker_code, action, *arguments = sys.argv[4:]
fixture = pathlib.Path(os.environ["LOCAL_QUALITY_FIXTURE"])
case = (fixture / "case").read_text()
if case == "offline":
    sys.exit(255)
if case == "bad-snapshot" and action == "run":
    snapshot = pathlib.Path(arguments[0]) / "source"
    (snapshot / "candidate").write_text("corrupted export")
    subprocess.run(["git", "add", "candidate"], cwd=snapshot, check=True)
sys.platform = "linux"
sys.argv = ["worker", action, *arguments]
exec(compile(worker_code, "<Linux worker>", "exec"), {"__name__": "__main__"})
'''


class LocalQualityTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="ccx-local-quality-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.upstream = self.root / "upstream"
        self.repo = self.root / "host"
        self.remote = self.root / "Linux home"
        self.remote.mkdir()
        self.case = self.root / "case"
        self.case.write_text("pass")
        self.invocations = self.root / "invocations"
        self.invocations.touch()
        self.upstream.mkdir()
        self.git(self.upstream, "init", "-q", "-b", "main")
        self.git(self.upstream, "config", "user.name", "Fixture")
        self.git(self.upstream, "config", "user.email", "fixture@example.invalid")
        for name in ("local_quality.py", "local_quality_linux.py", "performance_records.py",
                     "quality_gate.py", "c_view.py", "performance_build.py",
                     "performance_verdict.py", "benchmark_bootstrap.py"):
            tool = self.upstream / "tools" / name
            tool.parent.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / "tools" / name, tool)
        (self.upstream / ".gitignore").write_text("/build/\n__pycache__/\n")
        (self.upstream / "candidate").write_text("base\n")
        (self.upstream / "removed").write_text("must not be exported\n")
        self.git(self.upstream, "add", ".")
        self.git(self.upstream, "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture main")
        self.git(self.root, "clone", "-q", str(self.upstream), str(self.repo))
        self.git(self.repo, "config", "core.hooksPath", str(self.root / "no-hooks"))
        self.git(self.repo, "switch", "-qc", "feat/test-gates")
        (self.repo / "candidate").write_text("staged\n")
        (self.repo / "removed").unlink()
        self.git(self.repo, "add", "-A")

        binaries = self.root / "bin"
        binaries.mkdir()
        self.executable(binaries / "make", MAKE)
        runner = binaries / "linux wrapper"
        self.executable(runner, RUNNER)
        self.git(self.repo, "config", "ccx.localQualityLinuxCommand", shlex.quote(str(runner)))
        self.git(self.repo, "config", "ccx.localQualityLinuxDirectory", str(self.remote))
        self.env = dict(os.environ, PATH=f"{binaries}{os.pathsep}{os.environ['PATH']}",
                        LOCAL_QUALITY_FIXTURE=str(self.root))
        self.command = [
            sys.executable, "-B", "-c",
            "import sys; sys.path.insert(0, 'tools'); import local_quality; "
            "sys.platform = 'darwin'; sys.exit(local_quality.main())",
        ]

    def executable(self, path, script):
        path.write_text(f"#!{sys.executable}\n" + script)
        path.chmod(0o700)

    def git(self, cwd, *args):
        return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()

    def gates(self, status=0):
        result = subprocess.run(self.command, cwd=self.repo, env=self.env, text=True,
                                capture_output=True, timeout=30)
        if result.returncode != status:
            logs = sorted((self.repo / "build" / "local-quality").glob("run-*"), key=lambda p: p.stat().st_mtime_ns)
            detail = "".join(log.read_text() for log in sorted(logs[-1].glob("*.log"))) if logs else ""
            self.fail(f"expected {status}, got {result.returncode}:\n{result.stdout}{result.stderr}{detail}")
        return result.stdout

    def calls(self):
        return self.invocations.read_text().splitlines()

    def record(self):
        # The candidate is staged, and the expected pass is for its measured tree.
        tree = self.git(self.repo, "write-tree")
        key = subprocess.check_output(
            [sys.executable, "-B", "tools/performance_records.py", "measured-tree", tree],
            cwd=self.repo, text=True).strip()
        return self.repo / ".git" / "ccx-quality" / key

    def assert_no_snapshot(self):
        self.assertFalse(list(self.remote.glob("*/source")))

    def test_pass_exports_staged_tree_removes_snapshot_and_reuses_records(self):
        output = self.gates()
        self.assertEqual(self.calls(), ["check-macos", "quality"])
        record = self.record().read_text()
        self.assertIn("system Linux\n", record)
        report = Path(record.splitlines()[0].removeprefix("report "))
        self.assertEqual((report / "checks.log").read_text(), "passed\n")
        self.assert_no_snapshot()
        self.assertIn("Finish Linux quality", output)
        self.assertIn("Finish register Linux pass", output)
        self.git(self.repo, "config", "--unset", "ccx.localQualityLinuxCommand")
        second = self.gates()
        self.assertIn("Reusing the macOS pass", second)
        self.assertIn("Reusing the Linux pass", second)
        self.assertEqual(self.calls(), ["check-macos", "quality"])

    def test_macos_failure_stops_before_export(self):
        self.case.write_text("fail-check-macos")
        output = self.gates(7)
        self.assertIn("macOS check: check failed, exit status 7", output)
        self.assertEqual(self.calls(), ["check-macos"])
        self.assertFalse(list(self.remote.iterdir()))

    def test_linux_failure_and_resume(self):
        self.case.write_text("fail-quality")
        output = self.gates(7)
        self.assertIn("Linux quality: check failed, exit status 7", output)
        self.assertFalse(self.record().exists())
        self.assert_no_snapshot()
        self.case.write_text("pass")
        self.gates()
        self.assertEqual(self.calls(), ["check-macos", "quality", "quality"])

    def test_missing_configuration_and_unreachable_runner(self):
        self.case.write_text("offline")
        output = self.gates(255)
        self.assertIn("environment failure, exit status 255", output)
        self.git(self.repo, "config", "--unset", "ccx.localQualityLinuxDirectory")
        output = self.gates(2)
        self.assertIn("git config --local ccx.localQualityLinuxDirectory", output)
        self.assertEqual(self.calls(), [])

    def test_rejects_wrong_snapshot_and_wrong_receipts(self):
        self.case.write_text("bad-snapshot")
        output = self.gates(2)
        self.assertIn("Linux quality: environment failure", output)
        logs = list((self.repo / "build" / "local-quality").glob("run-*/linux.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn("Linux snapshot has a different commit or staged Git tree", logs[0].read_text())
        self.assertEqual(self.calls(), ["check-macos"])
        for case in ("wrong-receipt", "wrong-key"):
            with self.subTest(case=case):
                self.case.write_text(case)
                self.assertIn("Linux quality: environment failure", self.gates(2))
                self.assertFalse(self.record().exists())
                self.assert_no_snapshot()

    def test_rejects_worktree_edits_and_changed_staging(self):
        untracked = self.repo / "untracked"
        untracked.touch()
        self.assertIn("Stage all edits", self.gates(2))
        self.assertEqual(self.calls(), [])
        untracked.unlink()
        self.case.write_text("change-index")
        output = self.gates(2)
        self.assertIn("The commit or staged Git tree changed", output)
        self.assertEqual(self.calls(), ["check-macos", "quality"])
        self.assertFalse(self.record().exists())
        self.assert_no_snapshot()

    def test_refresh_stops_for_code_and_allows_markdown(self):
        self.case.write_text("new-markdown")
        self.gates()
        self.assertEqual(self.calls(), ["check-macos", "quality"])
        self.record().unlink()
        for mac in (self.repo / ".git" / "ccx-quality" / "macos").iterdir():
            mac.unlink()
        self.case.write_text("new-code")
        output = self.gates(2)
        self.assertIn("has non-Markdown changes. Rebase and run again.", output)
        self.assertEqual(self.calls(), ["check-macos", "quality", "check-macos"])
        self.assertFalse(self.record().exists())

    def test_interrupts_local_and_remote_process_groups_then_resumes(self):
        for stage in ("check-macos", "quality"):
            with self.subTest(stage=stage):
                invoked = self.root / "started"
                self.case.write_text(f"interrupt-{stage}")
                with subprocess.Popen(self.command, cwd=self.repo, env=self.env, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True) as process:
                    pids = []
                    try:
                        deadline = time.monotonic() + 12
                        while not invoked.exists() and process.poll() is None and time.monotonic() < deadline:
                            time.sleep(0.05)
                        if not invoked.exists():
                            process.kill()
                            output, stderr = process.communicate(timeout=5)
                            self.fail(f"the gate fixture did not start:\n{output}{stderr}")
                        pids = json.loads(invoked.read_text())
                        process.terminate()
                        output, stderr = process.communicate(timeout=15)
                        self.assertEqual(process.returncode, 143, output + stderr)
                        self.assertIn("interrupted, exit status 143", output)
                        for pid in pids:
                            with self.assertRaises(ProcessLookupError):
                                os.kill(pid, 0)
                    finally:
                        if process.poll() is None:
                            process.kill()
                        for pid in pids:
                            try:
                                os.kill(pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                        invoked.unlink(missing_ok=True)
                self.assert_no_snapshot()
                self.assertFalse(self.record().exists())
        self.case.write_text("pass")
        self.gates()
        self.assertEqual(self.calls(), ["check-macos", "check-macos", "quality", "quality"])


if __name__ == "__main__":
    unittest.main()
