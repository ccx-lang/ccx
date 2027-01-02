#!/usr/bin/env python3
"""Check committed performance records: the measured tree, record validation and the latest
confirmed gain of each case on main."""

from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from performance_build import FROZEN_REVISION
from performance_records import (check_change, check_push, check_range, gate_paths, history_best, measured_tree,
                                 record_name, validate_record, write_record)


def sample_record(**changes):
    record = {
        "schema": 1, "verdict": "faster", "exit_code": 0, "branch": "perf/x", "time": "2026-12-19T00:00:00Z",
        "base": {"commit": "a" * 40, "tree": "b" * 40}, "candidate": {"tree": "c" * 40},
        "frozen": {"commit": FROZEN_REVISION}, "host": {"platform": "macOS-15-arm64", "machine": "arm64"},
        "tool": {"sha256": "d" * 64}, "settings": {"layouts": 8, "rounds": 3, "seed": 1},
        "cases": [{"name": "vm", "size": "2000000", "status": "faster", "effect_percent": -1.5,
                   "low_percent": -2.0, "high_percent": -1.0, "layout_sensitive": False,
                   "default_layout_percent": -1.4, "layouts": [{"shift": 0, "pairs": [[100, 98]]}],
                   "confirmation": None}],
        "control": {"status": "neutral"}, "history": {"skipped": False, "comparisons": []},
        "compile": [], "size": {"base_bytes": 10, "candidate_bytes": 10}, "digests": {}, "layouts": {},
        "attempts": [],
    }
    record.update(changes)
    return record


class Repository(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        self.env.update(HOME=str(self.repo), GIT_CONFIG_NOSYSTEM="1")
        self.git("init", "-q", "-b", "main")

    def git(self, *arguments):
        return subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *arguments],
                              cwd=self.repo, env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "change")
        return self.git("rev-parse", "HEAD")


class MeasuredTreeTest(Repository):
    def test_measured_tree_ignores_records(self):
        plain = self.commit({"src/a.ccx": "a"})
        with_record = self.commit({"performance/records/x.json": "{}"})
        changed = self.commit({"src/a.ccx": "b"})
        self.assertEqual(measured_tree(plain, repo=self.repo), measured_tree(with_record, repo=self.repo))
        self.assertNotEqual(measured_tree(plain, repo=self.repo), measured_tree(changed, repo=self.repo))
        self.assertEqual(measured_tree(plain, repo=self.repo), self.git("rev-parse", f"{plain}^{{tree}}"))

    def test_measured_tree_keeps_a_nested_performance_directory(self):
        plain = self.commit({"src/a.ccx": "a"})
        nested = self.commit({"docs/performance/x.json": "x"})
        self.assertNotEqual(measured_tree(plain, repo=self.repo), measured_tree(nested, repo=self.repo))

    def test_measured_tree_keeps_a_gitlink_named_like_markdown(self):
        base = self.commit({"src/a.ccx": "a", "README.md": "readme"})
        self.git("update-index", "--add", "--cacheinfo", f"160000,{base},module.md")
        measured = measured_tree(self.git("write-tree"), repo=self.repo)
        self.assertEqual(self.git("ls-tree", measured, "--", "module.md"), f"160000 commit {base}\tmodule.md")
        self.assertNotEqual(measured, measured_tree(base, repo=self.repo))

    def test_markdown_changes_share_a_tree_from_any_directory(self):
        plain = self.commit({"src/a.ccx": "a", "README.md": "old", "docs/deleted.md": "gone"})
        (self.repo / "docs/deleted.md").unlink()
        edited = self.commit({"README.md": "new", "docs/指南\t.md": "added", "new.md": "added"})
        measured = measured_tree(plain, repo=self.repo)
        self.assertEqual(measured_tree(edited, repo=self.repo), measured)
        self.assertEqual(measured_tree(edited, repo=self.repo / "docs"), measured)
        self.assertEqual(self.git("ls-tree", "-r", "--name-only", measured), "src/a.ccx")

    def test_measured_tree_keeps_other_files_and_detects_source_renames(self):
        plain = self.commit({"src/a.ccx": "a", "LICENSE": "before", ".github/ci.yml": "before"})
        measured = measured_tree(plain, repo=self.repo)
        for name in ("LICENSE", ".github/ci.yml", "docs/image.png", "docs/NOTE.MD", "performance"):
            with self.subTest(name=name):
                self.git("checkout", "-q", "--detach", plain)
                edited = self.commit({name: "changed"})
                self.assertNotEqual(measured_tree(edited, repo=self.repo), measured)
        self.git("checkout", "-q", "--detach", plain)
        self.git("mv", "src/a.ccx", "src/a.md")
        renamed = self.commit({})
        self.assertNotEqual(measured_tree(renamed, repo=self.repo), measured)


class WorkloadPathsTest(Repository):
    def test_manifest_parts_are_protected_workload_paths(self):
        tree = self.commit({
            "benchmarks/bench.build": ("module tests.bench tests/bench.ccx\n"
                                       "module-part tests.bench tests/bench/part one.ccx\n"),
        })
        self.assertTrue(gate_paths(["tests/bench/part one.ccx"], [tree], self.repo))
        self.assertFalse(gate_paths(["tests/other.ccx"], [tree], self.repo))


class RecordTest(unittest.TestCase):
    def test_sample_record_is_valid(self):
        self.assertEqual(validate_record(sample_record()), [])

    def test_frozen_patch_digest_is_optional_for_old_records(self):
        record = sample_record()
        self.assertEqual(validate_record(record), [])
        record["frozen"]["patch_sha256"] = "a" * 64
        self.assertEqual(validate_record(record), [])
        for digest in (None, "a" * 40, "z" * 64):
            record["frozen"]["patch_sha256"] = digest
            self.assertIn("frozen.patch_sha256 is not a SHA-256 digest", validate_record(record))

    def test_records_must_not_hold_absolute_paths(self):
        for path in ("/Users/someone/x", "/home/someone/x", "/private/tmp/x", "C:\\Users\\x", "see /Users/x"):
            with self.subTest(path=path):
                record = sample_record()
                record["host"]["note"] = path
                self.assertTrue(any("absolute path at host.note" in e for e in validate_record(record)))

    def test_records_need_known_verdicts_and_trees(self):
        self.assertTrue(validate_record(sample_record(verdict="within_budget")))
        self.assertTrue(validate_record(sample_record(exit_code=3)))
        self.assertTrue(validate_record(sample_record(schema=2)))
        self.assertTrue(validate_record(sample_record(candidate={"tree": "xyz"})))
        record = sample_record()
        del record["history"]
        self.assertTrue(any("history" in e for e in validate_record(record)))
        self.assertIn("attempts is not a list", validate_record(sample_record(attempts={})))
        outside = sample_record(attempts=[{"run": "run-1", "verdict": "slower", "record": "../x.json"}])
        self.assertIn("attempts[0].record is not under performance/records/", validate_record(outside))

    def test_record_name_and_writing(self):
        from datetime import datetime, timezone
        name = record_name(datetime(2026, 12, 19, 1, 2, 3, tzinfo=timezone.utc), "c" * 40)
        self.assertEqual(name, "20261219T010203Z-cccccccccccc.json")
        with tempfile.TemporaryDirectory() as folder:
            path = write_record(sample_record(), Path(folder))
            self.assertEqual(path.parent, Path(folder) / "performance" / "records")
            self.assertEqual(path.name, "20261219T000000Z-cccccccccccc.json")
            self.assertEqual(json.loads(path.read_text()), sample_record())


class BranchHistoryTest(Repository):
    def setUp(self):
        super().setUp()
        self.base = self.commit({"src/a.ccx": "original"})
        self.branch = "fix/history"
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.git("switch", "-q", "-c", self.branch)

    def code_commit(self, text, *, identical_images, skip_history):
        parent = self.git("rev-parse", "HEAD")
        (self.repo / "src/a.ccx").write_text(text)
        self.git("add", "src/a.ccx")
        record = sample_record(verdict="neutral", exit_code=3, branch=self.branch,
                               base={"commit": parent, "tree": measured_tree(parent, repo=self.repo)},
                               candidate={"tree": measured_tree(self.git("write-tree"), repo=self.repo)})
        if identical_images is not None:
            record["settings"]["identical_images"] = identical_images
        record["history"]["skipped"] = skip_history
        write_record(record, self.repo)
        return self.commit({})

    def assert_branch_history(self, head, missing=None):
        errors = check_range(self.base, head, self.branch, repo=self.repo)
        ref = f"refs/heads/{self.branch}"
        self.assertEqual(check_push([f"{ref} {head} {ref} {'0' * 40}"], repo=self.repo), errors)
        if missing is None:
            self.assertEqual(errors, [])
        else:
            self.assertEqual(len(errors), 1, errors)
            [error] = errors
            self.assertTrue(error.startswith(f"{missing[:12]}:"), error)
            self.assertIn("lacks the historical comparison", error)

    def test_unchanged_tail_does_not_supply_missing_history(self):
        first = self.code_commit("changed", identical_images=False, skip_history=True)
        head = self.code_commit("same product", identical_images=True, skip_history=False)
        self.assert_branch_history(head, missing=first)

    def test_test_only_tail_does_not_supply_missing_history(self):
        first = self.code_commit("changed", identical_images=None, skip_history=True)
        head = self.commit({"tests/extra.ccx": "new test"})
        self.assert_branch_history(head, missing=first)

    def test_unchanged_and_test_only_tails_use_prior_history(self):
        self.code_commit("changed", identical_images=False, skip_history=False)
        head = self.code_commit("same product", identical_images=True, skip_history=True)
        self.assert_branch_history(head)
        head = self.commit({"tests/extra.ccx": "new test"})
        self.assert_branch_history(head)

    def test_last_changed_products_supply_history(self):
        self.code_commit("first change", identical_images=False, skip_history=True)
        head = self.code_commit("last change", identical_images=False, skip_history=False)
        self.assert_branch_history(head)

    def test_branch_with_only_unchanged_products_can_skip_history(self):
        self.code_commit("first unchanged product", identical_images=True, skip_history=True)
        head = self.code_commit("last unchanged product", identical_images=True, skip_history=True)
        self.assert_branch_history(head)


class HistoryTest(Repository):
    def record_commit(self, faster, verdict, name):
        record = sample_record(verdict=verdict, exit_code={"faster": 0, "slower": 1}[verdict])
        record["cases"] = [dict(record["cases"][0], name=case, status="faster") for case in faster]
        return self.commit({f"performance/records/{name}.json": json.dumps(record)})

    def test_history_takes_the_latest_confirmed_gain_per_case(self):
        self.commit({"src/a.ccx": "a"})
        first = self.record_commit(["vm", "sort"], "faster", "1")
        second = self.record_commit(["sort"], "faster", "2")
        self.record_commit(["fib"], "slower", "3")
        best = history_best("main", ["vm", "sort", "fib"], repo=self.repo)
        self.assertEqual(best, {"vm": first, "sort": second, "fib": FROZEN_REVISION})

    def test_hooks_and_history_read_old_and_reused_comparisons(self):
        start = self.commit({"src/a.ccx": "original", "src/b.ccx": "original"})
        branch = "perf/x"
        for case, reuse in (("vm", False), ("sort", True)):
            parent = self.git("rev-parse", "HEAD")
            source = "src/b.ccx" if reuse else "src/a.ccx"
            (self.repo / source).write_text("faster")
            self.git("add", source)
            record = sample_record(base={"commit": parent, "tree": measured_tree(parent, repo=self.repo)},
                                   candidate={"tree": measured_tree(self.git("write-tree"), repo=self.repo)})
            record["cases"][0]["name"] = case
            historical_case = {key: value for key, value in record["cases"][0].items() if key != "size"}
            if reuse:
                historical_case["reason"] = "same images as base"
            record["history"]["comparisons"] = [
                {"revision": start, "tree": measured_tree(start, repo=self.repo), "cases": [historical_case]},
            ]
            path = write_record(record, self.repo)
            self.git("add", str(path))
            self.assertEqual(check_change(parent, self.git("write-tree"), branch, staged=True,
                                          require_history=False, repo=self.repo), [])
            self.git("commit", "-q", "-m", "perf(opt): Improve " + case)
            if not reuse:
                first = self.git("rev-parse", "HEAD")

        head = self.git("rev-parse", "HEAD")
        self.assertEqual(check_range(start, head, branch, repo=self.repo), [])
        self.assertEqual(history_best("main", ["vm", "sort"], repo=self.repo), {"vm": first, "sort": head})

    def test_legacy_records_without_aggregate_cases(self):
        from performance_gate import AGGREGATE_CASES

        base = self.commit({"src/a.ccx": "before"})
        (self.repo / "src/a.ccx").write_text("after")
        self.git("add", "src/a.ccx")
        record = sample_record(base={"commit": base, "tree": measured_tree(base, repo=self.repo)},
                               candidate={"tree": measured_tree(self.git("write-tree"), repo=self.repo)})
        path = write_record(record, self.repo)
        self.git("add", str(path))
        branch = "perf/legacy-record"
        self.assertEqual(check_change(base, self.git("write-tree"), branch, staged=True,
                                      require_history=False, repo=self.repo), [])
        self.git("commit", "-q", "-m", "perf(opt): Improve vm")
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(check_range(base, head, branch, repo=self.repo), [])
        aggregate_names = [name for name, _ in AGGREGATE_CASES]
        best = history_best("main", ["vm", *aggregate_names], repo=self.repo)
        self.assertEqual(best, {"vm": head, **dict.fromkeys(aggregate_names, FROZEN_REVISION)})

    def test_history_skips_unreadable_records(self):
        # One bad record that reached main must not stop every later gate run.
        self.commit({"src/a.ccx": "a"})
        gain = self.record_commit(["vm"], "faster", "1")
        self.commit({"performance/records/2.json": "not json"})
        self.commit({"performance/records/3.json": "[]"})
        self.commit({"performance/records/4.json": json.dumps(sample_record(cases=["vm"]))})
        errors = io.StringIO()
        with redirect_stderr(errors):
            best = history_best("main", ["vm"], repo=self.repo)
        self.assertEqual(best, {"vm": gain})
        self.assertEqual(errors.getvalue().count("skipping"), 3)

    def test_history_credits_the_main_commit_that_merged_the_record(self):
        self.commit({"src/a.ccx": "a"})
        self.git("checkout", "-q", "-b", "side")
        self.record_commit(["vm"], "faster", "side")
        self.git("checkout", "-q", "main")
        self.commit({"src/b.ccx": "b"})
        self.git("merge", "-q", "--no-ff", "--no-edit", "side")
        merge = self.git("rev-parse", "HEAD")
        self.assertEqual(history_best("main", ["vm"], repo=self.repo), {"vm": merge})


if __name__ == "__main__":
    unittest.main()
