#!/usr/bin/env python3
"""Check that tools/hooks/pre-push refuses branches whose code commits lack a fitting performance record:
one record per code commit, measured against its parent, append-only, with a verdict the branch kind
allows and the historical comparison in the head commit's record."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "tools" / "hooks" / "pre-push"
TOOLS = ("performance_records.py", "performance_build.py", "performance_verdict.py", "benchmark_bootstrap.py")
sys.path.insert(0, str(ROOT / "tools"))
from performance_records import measured_tree
sys.path.insert(0, str(ROOT / "tests" / "tools"))
from performance_records_test import sample_record

ZERO = "0" * 40


class PrePushTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        self.env.update(HOME=str(self.repo), GIT_CONFIG_NOSYSTEM="1")
        self.git("init", "-q", "-b", "main")
        for name in TOOLS:
            self.write(f"tools/{name}", (ROOT / "tools" / name).read_text())
        self.write("src/a.ccx", "0\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "-q", "-b", "topic")
        self.changes = 0
        self.time = 0

    def git(self, *arguments):
        return subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *arguments],
                              cwd=self.repo, env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def record(self, verdict, history, base_tree, candidate_tree, attempts=()):
        self.time += 1
        record = sample_record(verdict=verdict, exit_code={"faster": 0, "neutral": 3, "slower": 1, "compile_faster": 12}[verdict],
                               time=f"2026-12-19T00:00:{self.time:02d}Z", attempts=list(attempts))
        record["base"]["tree"] = base_tree
        record["candidate"]["tree"] = candidate_tree
        record["history"]["skipped"] = not history
        name = f"performance/records/20261219T0000{self.time:02d}Z-{candidate_tree[:12]}.json"
        self.write(name, json.dumps(record))
        return name

    def code_commit(self, record=None, history=True, candidate_tree=None, extra=None, message=None):
        """Commit a change to src/ with a record of VERDICT measured against HEAD, and return its sha."""
        self.changes += 1
        self.write("src/a.ccx", f"{self.changes}\n")
        for name, text in (extra or {}).items():
            self.write(name, text)
        self.git("add", "-A")
        tree = measured_tree(self.git("write-tree"), repo=self.repo)
        if record:
            self.record(record, history, measured_tree("HEAD", repo=self.repo), candidate_tree or tree)
            self.git("add", "-A")
        self.git("commit", "-q", "-m", message or f"change {self.changes}")
        return self.git("rev-parse", "HEAD")

    def push(self, branch, ref=None, sha=None):
        sha = sha or self.git("rev-parse", "HEAD")
        ref = ref or f"refs/heads/{branch}"
        return subprocess.run(["sh", str(HOOK), "origin", "https://example.invalid/repo.git"], cwd=self.repo,
                              env=self.env, input=f"{ref} {sha} {ref} {ZERO}\n", capture_output=True, text=True)

    def test_size_opt_branch_is_never_pushed(self):
        self.code_commit(record="neutral")
        result = self.push("size-opt/cbz")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("are local backups and are never pushed", result.stderr)

    def test_code_commit_needs_its_own_record(self):
        sha = self.code_commit(record=None)
        result = self.push("fix/x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(sha[:12], result.stderr)
        self.assertIn("no performance record", result.stderr)

    def test_every_code_commit_of_the_branch_is_checked(self):
        first = self.code_commit(record=None)
        self.code_commit(record="faster")
        result = self.push("fix/x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(first[:12], result.stderr)

    def test_perf_branch_needs_a_gain(self):
        self.code_commit(record="neutral")
        self.assertNotEqual(self.push("perf/x").returncode, 0)
        self.assertEqual(self.push("fix/x").returncode, 0, self.push("fix/x").stderr)

    def test_perf_branch_accepts_a_compile_speedup(self):
        self.code_commit(record="compile_faster")
        result = self.push("perf/x")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_perf_commit_needs_a_gain_on_any_branch(self):
        sha = self.code_commit(record="neutral", message="perf(opt): Look up definitions by name")
        result = self.push("fix/x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"{sha[:12]}: verdict neutral may not be committed as a perf change", result.stderr)
        self.assertEqual(self.push("release/v0.1.0").returncode, 0)

    def test_perf_commit_with_a_gain_is_accepted(self):
        for verdict in ("compile_faster", "faster"):
            self.code_commit(record=verdict, message="perf(opt)!: Look up definitions by name")
            result = self.push("fix/x")
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_other_commit_types_keep_the_branch_policy(self):
        self.code_commit(record="neutral", message="refactor(opt): Note that perf(opt): is a type")
        result = self.push("fix/x")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_slower_record_is_refused_everywhere(self):
        self.code_commit(record="slower")
        self.assertIn("slower", self.push("fix/x").stderr)

    def test_rebased_commit_with_a_stale_record_is_refused(self):
        sha = self.code_commit(record="faster", candidate_tree="0" * 40)
        result = self.push("perf/x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(sha[:12], result.stderr)

    def test_rebase_reuses_record_when_main_changes_only_markdown(self):
        self.code_commit(record="faster")
        [record] = (self.repo / "performance/records").glob("*.json")
        original = record.read_bytes()
        for filename, expect in (("src/指南.md", 0), ("docs/other.txt", 1)):
            with self.subTest(filename=filename):
                self.git("checkout", "-q", "main")
                self.write(filename, "new baseline\n")
                self.git("add", "-A")
                self.git("commit", "-qm", "advance main")
                self.git("update-ref", "refs/remotes/origin/main", "HEAD")
                self.git("checkout", "-q", "topic")
                self.git("rebase", "main")
                self.assertEqual(record.read_bytes(), original)
                direct = subprocess.run([sys.executable, "tools/performance_records.py", "check-range", "--base",
                                         "main", "--head", "HEAD", "--branch", "perf/x"], cwd=self.repo,
                                        env=self.env, capture_output=True, text=True)
                for result in (direct, self.push("perf/x")):
                    self.assertEqual(result.returncode, expect, result.stderr)
                    if expect:
                        self.assertIn("no performance record", result.stderr)

    def test_markdown_in_source_directories_needs_no_performance_record(self):
        self.write("src/指南.md", "guide\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "document source")
        result = self.push("docs/x")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_records_are_append_only(self):
        self.code_commit(record="faster")
        [path] = (self.repo / "performance" / "records").glob("*.json")
        path.write_text(path.read_text().replace('"perf/x"', '"perf/y"'))
        self.git("commit", "-q", "-am", "edit a record")
        result = self.push("perf/x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("append-only", result.stderr)

    def test_records_of_earlier_attempts_are_committed(self):
        self.changes += 1
        self.write("src/a.ccx", f"{self.changes}\n")
        self.git("add", "-A")
        base, tree = measured_tree("HEAD", repo=self.repo), measured_tree(self.git("write-tree"), repo=self.repo)
        earlier = "performance/records/20261219T000099Z-earlier.json"
        self.record("neutral", True, base, tree, attempts=[{"run": "run-1", "verdict": "slower", "record": earlier}])
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change without its earlier attempt")
        result = self.push("feat/x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(earlier, result.stderr)
        self.assertIn("slower", result.stderr)
        self.write(earlier, json.dumps(sample_record(verdict="slower", exit_code=1, time="2026-12-19T00:00:00Z")))
        self.git("add", "-A")
        self.git("commit", "-q", "--amend", "--no-edit")
        result = self.push("feat/x")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_head_record_needs_the_history_comparison(self):
        self.code_commit(record="faster", history=False)
        self.code_commit(record="faster", history=False)
        result = self.push("perf/x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("historical", result.stderr)

    def test_only_the_head_record_needs_the_history_comparison(self):
        self.code_commit(record="faster", history=False)
        self.code_commit(record="faster", history=True)
        result = self.push("perf/x")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_code_and_gate_changes_need_separate_branches(self):
        self.code_commit(record="faster", extra={"benchmarks/x.ccx": "x"})
        self.assertIn("separate", self.push("perf/x").stderr)

    def test_code_and_gate_changes_in_different_commits_need_separate_branches(self):
        self.write("tools/performance_gate.py", "x\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "gate")
        self.code_commit(record="faster")
        self.assertIn("separate", self.push("perf/x").stderr)

    def test_benchmark_tools_and_hooks_are_gate_paths(self):
        for path in ("tools/benchmark_pair.py", "tools/benchmark_loops.py", "tools/benchmark_bootstrap.py",
                     "tools/hooks/pre-push"):
            with self.subTest(path=path):
                self.git("checkout", "-q", "-B", "topic", "main")
                source = ROOT / path
                self.code_commit(record="faster", extra={path: source.read_text() + "\n# changed\n"})
                self.assertIn("separate", self.push("perf/x").stderr)

    def test_test_modules_of_the_benchmark_manifests_are_gate_paths(self):
        self.git("checkout", "-q", "main")
        self.write("benchmarks/integer_macos.build", "module tests.hot tests/language/hot.ccx\n")
        self.write("tests/language/hot.ccx", "0\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "manifest")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "-q", "-B", "topic")
        self.code_commit(record="faster", extra={"tests/language/other.ccx": "1\n"})
        self.assertEqual(self.push("perf/x").returncode, 0)
        self.code_commit(record="faster", extra={"tests/language/hot.ccx": "1\n"})
        self.assertIn("separate", self.push("perf/x").stderr)

    def test_gate_change_needs_no_record(self):
        self.write("benchmarks/x.ccx", "x\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "workload")
        result = self.push("feat/x")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_invalid_record_is_refused(self):
        self.code_commit(record="faster")
        [path] = (self.repo / "performance" / "records").glob("*.json")
        record = json.loads(path.read_text())
        self.changes += 1
        self.write("src/a.ccx", f"{self.changes}\n")
        self.git("add", "-A")
        record["candidate"]["tree"] = measured_tree(self.git("write-tree"), repo=self.repo)
        record["base"]["tree"] = measured_tree("HEAD", repo=self.repo)
        record["host"]["note"] = "/Users/someone/build"
        self.write("performance/records/20261219T010000Z-later.json", json.dumps(record))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change with a bad record")
        result = self.push("perf/x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("absolute path", result.stderr)

    def test_merge_commit_is_refused(self):
        self.code_commit(record="faster")
        self.git("checkout", "-q", "-b", "side", "main")
        self.write("docs/x.md", "x\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "side")
        self.git("checkout", "-q", "topic")
        self.git("merge", "-q", "--no-ff", "--no-edit", "side")
        self.assertIn("rebase onto origin/main", self.push("perf/x").stderr)

    def test_missing_origin_main_names_the_fetch(self):
        self.code_commit(record="faster")
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        result = self.push("fix/x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("git fetch origin main", result.stderr)

    def test_unrelated_origin_main_names_the_unshallow(self):
        # A shallow clone that fetched main after branching shares no history with it.
        self.code_commit(record="faster")
        self.git("checkout", "-q", "--orphan", "unrelated")
        self.git("commit", "-q", "-m", "unrelated")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "-q", "topic")
        result = self.push("fix/x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("git fetch --unshallow", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_release_branch_is_exempt(self):
        self.code_commit(record=None)
        self.assertEqual(self.push("release/v0.1.0").returncode, 0)

    def test_tag_push_is_ignored(self):
        self.code_commit(record=None)
        self.assertEqual(self.push("v1", ref="refs/tags/v1").returncode, 0)

    def test_branch_deletion_is_ignored(self):
        self.code_commit(record=None)
        self.assertEqual(self.push("fix/x", sha=ZERO).returncode, 0)


if __name__ == "__main__":
    unittest.main()
