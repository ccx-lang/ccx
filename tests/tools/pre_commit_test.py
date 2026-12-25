#!/usr/bin/env python3
"""Checks that tools/hooks/pre-commit accepts a recorded tree or a change to Markdown files only, whose
staged document links and change fragments it checks, and that a staged code change carries its
performance record."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "tools" / "hooks" / "pre-commit"
TOOLS = ("performance_records.py", "performance_build.py", "performance_verdict.py", "benchmark_bootstrap.py",
         "doc_links.py")
sys.path.insert(0, str(ROOT / "tools"))
from performance_records import measured_tree
sys.path.insert(0, str(ROOT / "tests" / "tools"))
from performance_records_test import sample_record


class HookRepository(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        # Leave out the state of an enclosing repository and the configuration of the user.
        self.env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        self.env.update(HOME=str(self.repo), GIT_CONFIG_NOSYSTEM="1")
        self.git("init", "-q")
        self.write("README.md", "readme\n")
        self.write("src/main.c", "int main(void) { return 0; }\n")
        # The hook runs the record tool of the working tree.
        for name in TOOLS:
            self.write(f"tools/{name}", (ROOT / "tools" / name).read_text())

    def git(self, *arguments):
        return subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *arguments],
                              cwd=self.repo, env=self.env, check=True, capture_output=True, text=True).stdout

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "--no-verify", "-m", "base")

    def hook(self):
        """Stage everything and return the exit status of the hook."""
        self.git("add", "-A")
        result = subprocess.run(["sh", str(HOOK)], cwd=self.repo, env=self.env, capture_output=True, text=True)
        if result.returncode:
            self.assertIn("has not passed make quality", result.stderr)
        return result.returncode


    def record_quality(self):
        """Record that the measured tree of the staged tree passed the gate."""
        records = self.repo / ".git" / "ccx-quality"
        records.mkdir(exist_ok=True)
        (records / measured_tree(self.git("write-tree").strip(), repo=self.repo)).write_text("report test\n")

    def stage_record(self, verdict="neutral", candidate_tree=None, base="HEAD"):
        """Stage a performance record of the staged code change against BASE."""
        record = sample_record(verdict=verdict, exit_code={"neutral": 3, "slower": 1}[verdict])
        record["base"]["tree"] = measured_tree(base, repo=self.repo)
        record["candidate"]["tree"] = candidate_tree or measured_tree(self.git("write-tree").strip(), repo=self.repo)
        self.write("performance/records/20261219T000000Z-x.json", json.dumps(record))
        self.git("add", "-A")

    def staged_hook(self):
        return subprocess.run(["sh", str(HOOK)], cwd=self.repo, env=self.env, capture_output=True, text=True)


class PreCommitTest(HookRepository):
    def test_accepts_changes_to_markdown_files_only(self):
        self.commit()
        self.write("README.md", "changed\n")
        self.write("docs/guide.md", "guide\n")
        self.assertEqual(self.hook(), 0)

    def test_refuses_other_changes_without_a_record(self):
        self.commit()
        self.write("README.md", "changed\n")
        self.write("src/main.c", "int main(void) { return 1; }\n")
        self.assertEqual(self.hook(), 1)

    def test_accepts_a_recorded_tree(self):
        self.commit()
        self.write("tests/check.sh", "exit 0\n")
        self.git("add", "-A")
        self.record_quality()
        self.assertEqual(self.hook(), 0)

    def test_refuses_a_code_change_without_a_performance_record(self):
        self.commit()
        self.write("src/main.c", "int main(void) { return 1; }\n")
        self.git("add", "-A")
        self.record_quality()
        result = self.staged_hook()
        self.assertEqual(result.returncode, 1)
        self.assertIn("no performance record", result.stderr)

    def test_accepts_a_code_change_with_its_record(self):
        self.commit()
        self.write("src/main.c", "int main(void) { return 1; }\n")
        self.git("add", "-A")
        self.record_quality()
        self.stage_record()
        result = self.staged_hook()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_quality_record_is_keyed_by_the_measured_tree(self):
        # The gate ran before make performance added the record, so the staged tree differs from
        # the tree the gate saw only by performance/.
        self.commit()
        self.write("src/main.c", "int main(void) { return 1; }\n")
        self.git("add", "-A")
        self.record_quality()
        self.stage_record()
        self.assertNotEqual(self.git("write-tree").strip(), measured_tree(self.git("write-tree").strip(),
                                                                            repo=self.repo))
        self.assertEqual(self.staged_hook().returncode, 0)

    def test_amend_accepts_a_record_against_the_parent(self):
        # Amending replaces HEAD, so the record measures the change against HEAD^.
        self.commit()
        self.write("src/main.c", "int main(void) { return 1; }\n")
        self.commit()
        self.write("src/main.c", "int main(void) { return 2; }\n")
        self.git("add", "-A")
        self.record_quality()
        self.stage_record(base="HEAD^")
        result = self.staged_hook()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_refuses_a_record_of_another_change(self):
        self.commit()
        self.write("src/main.c", "int main(void) { return 1; }\n")
        self.git("add", "-A")
        self.record_quality()
        self.stage_record(candidate_tree="0" * 40)
        self.assertIn("no performance record", self.staged_hook().stderr)

    def test_refuses_a_slower_record(self):
        self.commit()
        self.write("src/main.c", "int main(void) { return 1; }\n")
        self.git("add", "-A")
        self.record_quality()
        self.stage_record(verdict="slower")
        self.assertIn("slower", self.staged_hook().stderr)

    def test_a_size_opt_branch_commits_its_local_backups(self):
        self.commit()
        self.git("checkout", "-q", "-b", "size-opt/cbz")
        self.write("src/main.c", "int main(void) { return 1; }\n")
        self.git("add", "-A")
        self.record_quality()
        self.stage_record()
        result = self.staged_hook()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_refuses_a_source_renamed_to_markdown(self):
        self.commit()
        self.git("mv", "src/main.c", "main.md")
        self.assertEqual(self.hook(), 1)

    def test_refuses_a_first_commit_without_a_record(self):
        self.assertEqual(self.hook(), 1)

    def test_checks_staged_change_fragments(self):
        # The hook runs the change record tool of the working tree.
        self.write("tools/changelog.py", (ROOT / "tools" / "changelog.py").read_text())
        self.commit()
        self.write("changes/feature.md", "- 未知部分 | 新增 | 内容。\n")
        self.git("add", "-A")
        result = subprocess.run(["sh", str(HOOK)], cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("changes/feature.md:1: unknown part", result.stderr)
        # The staged fragment counts, not the one in the working tree.
        self.write("changes/feature.md", "- 文档 | 新增 | 内容。\n")
        result = subprocess.run(["sh", str(HOOK)], cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.hook(), 0)

    def test_checks_staged_document_links(self):
        self.commit()
        self.write("docs/guide.md", "[缺失](missing.md)\n")
        self.git("add", "-A")
        result = self.staged_hook()
        self.assertEqual(result.returncode, 1)
        self.assertIn("docs/guide.md:1: missing file: missing.md", result.stderr)
        # The staged document counts, not the one in the working tree.
        self.write("docs/guide.md", "[说明](../README.md)\n")
        self.assertEqual(self.staged_hook().returncode, 1)
        self.assertEqual(self.hook(), 0)

    def test_checks_links_into_a_deleted_document(self):
        self.write("docs/guide.md", "# 用法\n")
        self.write("README.md", "[用法](docs/guide.md#用法)\n")
        self.commit()
        (self.repo / "docs" / "guide.md").unlink()
        self.git("add", "-A")
        result = self.staged_hook()
        self.assertEqual(result.returncode, 1)
        self.assertIn("README.md:1: missing file: docs/guide.md#用法", result.stderr)


class MarkdownOnlyCheckTest(HookRepository):
    """CI uses the same path rule as the hook, against two committed trees."""

    def check_changes(self, expected, base="HEAD"):
        baseline = self.git("rev-parse", base).strip()
        self.commit()
        script = ROOT / ".github" / "scripts" / "markdown-only.sh"
        result = subprocess.run(["sh", str(script), baseline, "HEAD"],
                                cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stderr)

    def test_accepts_root_and_nested_markdown_changes(self):
        self.commit()
        self.write("README.md", "changed\n")
        self.write("docs/guide.md", "guide\n")
        self.check_changes(0)

    def test_rejects_mixed_changes(self):
        # Looking for any Markdown change would accept this PR.
        self.commit()
        self.write("README.md", "changed\n")
        self.write("src/main.c", "int main(void) { return 1; }\n")
        self.check_changes(1)

    def test_rejects_a_source_renamed_to_markdown(self):
        # Inspecting only the destination of a detected rename would accept this PR.
        self.commit()
        self.git("mv", "src/main.c", "docs.md")
        self.check_changes(1)

    def test_rejects_a_deleted_source(self):
        # Inspecting only files present in the tested tree would miss this change.
        self.commit()
        (self.repo / "src" / "main.c").unlink()
        self.check_changes(1)

    def test_accepts_a_deleted_markdown_file(self):
        # Treating all deletions as code changes would reject this Markdown-only PR.
        self.commit()
        (self.repo / "README.md").unlink()
        self.check_changes(0)

    def test_uses_the_supplied_base_and_not_the_last_parent(self):
        self.commit()
        self.write("src/main.c", "int main(void) { return 1; }\n")
        self.commit()
        self.write("README.md", "changed\n")
        self.check_changes(1, base="HEAD^")


class QualityRecordTest(HookRepository):
    """The gate records the tree that the hook looks up."""

    def record_pass(self):
        import quality_gate
        environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        with mock.patch.object(quality_gate, "ROOT", self.repo), mock.patch.dict(os.environ, environment, clear=True):
            tree = quality_gate.content_tree()
            # make performance writes its record while or after the gate runs.
            self.write("performance/records/20261219T000000Z-x.json", json.dumps(sample_record()))
            quality_gate.record_pass(tree, "report")
        return tree

    def test_gate_records_the_measured_tree(self):
        self.commit()
        self.write("tests/check.sh", "exit 1\n")
        self.write("performance/records/20261218T000000Z-y.json", json.dumps(sample_record()))
        tree = self.record_pass()
        records = self.repo / ".git" / "ccx-quality"
        self.assertEqual([path.name for path in records.iterdir()], [measured_tree(tree, repo=self.repo)])
        self.assertNotEqual(measured_tree(tree, repo=self.repo), tree)
        self.assertEqual(self.hook(), 0)


if __name__ == "__main__":
    unittest.main()
