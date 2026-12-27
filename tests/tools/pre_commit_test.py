#!/usr/bin/env python3
"""Check the quality and macOS pass records, Markdown exception, and performance records."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "tools" / "hooks" / "pre-commit"
FIXTURES = ("tools/performance_records.py", "tools/performance_build.py", "tools/performance_verdict.py",
            "tools/benchmark_bootstrap.py", "tools/check_markdown.py", "tools/doc_links.py", "tools/changelog.py",
            "tools/package_release.py", "tools/publish_release.py", "tests/tools/package_release_test.py",
            "tools/collaboration_events.py",
            "src/version.ccx", "LICENSE", "assets/ccx.svg", "targets/aarch64-linux-lp64.target")
COLLABORATION_TEST = "tests/tools/collaboration_events_test.py"
COLLABORATION_DOC = "docs/collaboration/implementer.md"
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
        self.env["PATH"] = str(self.repo / ".git/bin") + os.pathsep + self.env["PATH"]
        self.select_system("Linux")
        self.write_readme("readme\n")
        self.write("CHANGELOG.md", "# Change history\n")
        self.write("src/main.c", "int main(void) { return 0; }\n")
        self.copy_files(FIXTURES)
        self.write(COLLABORATION_DOC, "<!-- steps: claim -->\nClaim the task.\n<!-- /steps -->\n")
        self.write(COLLABORATION_TEST, """\
from pathlib import Path
import sys

sys.path.insert(0, 'tools')
from collaboration_events import read_step_fragments

assert 'claim' in read_step_fragments(Path('docs/collaboration/implementer.md'))
""")

    def copy_files(self, names):
        for name in names:
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)

    def write_readme(self, text):
        self.write("README.md", '<img src="assets/ccx.svg">\n' + text)

    def git(self, *arguments):
        return subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *arguments],
                              cwd=self.repo, env=self.env, check=True, capture_output=True, text=True).stdout

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def select_system(self, system):
        self.fake_uname(f"printf '%s\\n' {system}")

    def fake_uname(self, command):
        self.write(".git/bin/uname", f"#!/bin/sh\n{command}\n")
        (self.repo / ".git/bin/uname").chmod(0o755)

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


    def record_quality(self, system=None, *, macos=False):
        """Write a pass record for the measured tree of the staged tree."""
        measured = measured_tree(self.git("write-tree").strip(), repo=self.repo)
        directory = ".git/ccx-quality/macos" if macos else ".git/ccx-quality"
        stamp = f"system {system}\n" if system else ""
        self.write(f"{directory}/{measured}", "report test\n" + stamp)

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
        self.write_readme("changed\n")
        self.write("docs/guide.md", "guide\n")
        self.assertEqual(self.hook(), 0)

    def test_refuses_other_changes_without_a_record(self):
        self.commit()
        self.write_readme("changed\n")
        self.write("src/main.c", "int main(void) { return 1; }\n")
        self.assertEqual(self.hook(), 1)

    def test_accepts_a_recorded_tree(self):
        self.commit()
        self.write("tests/check.sh", "exit 0\n")
        self.git("add", "-A")
        self.record_quality()
        self.assertEqual(self.hook(), 0)

    def test_darwin_rejects_linux_and_legacy_quality_records(self):
        self.commit()
        self.write("tests/check.sh", "exit 0\n")
        self.git("add", "-A")
        for system in ("Linux", None):
            with self.subTest(system=system):
                self.record_quality(system)
                self.select_system("Linux")
                self.assertEqual(self.staged_hook().returncode, 0)
                self.select_system("Darwin")
                result = self.staged_hook()
                self.assertEqual(result.returncode, 1)
                self.assertIn("has no macOS pass record", result.stderr)
                self.assertIn("Run make check-macos", result.stderr)

    def test_refuses_a_recorded_tree_when_uname_cannot_identify_the_system(self):
        self.commit()
        self.write("tests/check.sh", "exit 0\n")
        self.git("add", "-A")
        self.record_quality("Linux")
        for command in ("exit 1", "exit 0"):
            with self.subTest(command=command):
                self.fake_uname(command)
                result = self.staged_hook()
                self.assertEqual(result.returncode, 1)
                self.assertIn("cannot determine the operating system with uname -s", result.stderr)

    def test_darwin_lists_both_missing_records_in_run_order(self):
        self.select_system("Darwin")
        self.commit()
        self.write("tests/check.sh", "exit 0\n")
        self.git("add", "-A")
        result = self.staged_hook()
        self.assertEqual(result.returncode, 1)
        self.assertIn("has no macOS pass record", result.stderr)
        self.assertIn("has not passed make quality", result.stderr)
        self.assertLess(result.stderr.index("Run make check-macos"), result.stderr.index("Run make quality"))

    def test_darwin_accepts_macos_check_with_quality_for_the_same_tree(self):
        self.select_system("Darwin")
        self.commit()
        self.write("tests/check.sh", "exit 0\n")
        self.git("add", "-A")
        self.record_quality("Darwin", macos=True)
        self.assertEqual(self.staged_hook().returncode, 1)
        self.record_quality("Linux")
        self.assertEqual(self.staged_hook().returncode, 0)
        self.write("tests/check.sh", "exit 1\n")
        self.git("add", "-A")
        self.record_quality("Linux")
        self.assertIn("has no macOS pass record", self.staged_hook().stderr)

    def test_darwin_accepts_quality_from_darwin_alone(self):
        self.select_system("Darwin")
        self.commit()
        self.write("tests/check.sh", "exit 0\n")
        self.git("add", "-A")
        self.record_quality("Darwin")
        result = self.staged_hook()
        self.assertEqual(result.returncode, 0, result.stderr)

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
        self.select_system("Darwin")
        self.commit()
        self.write("changes/feature.md", "- 未知部分 | 新增 | 内容。\n")
        self.git("add", "-A")
        self.record_quality("Linux")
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


class MarkdownContentTest(HookRepository):
    def setUp(self):
        super().setUp()
        self.write("docs/ci.md", "# CI\n")
        self.write("changes/fixture.md", "- 文档 | 修复 | 用例。\n")
        # The staged snapshot must still read Markdown that a release archive would exclude.
        self.write(".gitattributes", "docs/ci.md export-ignore\n")
        self.commit()

    def check_actual_markdown(self, path, check, old, replacement):
        original = (self.repo / path).read_text()
        self.assertIn(old, original)
        broken = original.replace(old, replacement, 1)
        self.write(path, broken)
        checked = subprocess.run([sys.executable, "tools/check_markdown.py"], cwd=self.repo,
                                 env=self.env, capture_output=True, text=True)
        self.assertEqual(checked.returncode, 1, checked.stderr)
        self.assertIn(f"Markdown checks: {check} failed", checked.stderr)
        self.git("add", "--", path)
        self.write(path, original)
        result = self.staged_hook()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"Markdown checks: {check} failed", result.stderr)
        addition = " 补充。\n" if check == "change fragments" else "\n\n"
        self.write(path, original.rstrip() + addition)
        self.git("add", "--", path)
        self.write(path, broken)
        result = self.staged_hook()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_document_links(self):
        self.check_actual_markdown("docs/ci.md", "document links", "# CI", "# CI\n\n[broken](missing-file.md)")

    def test_change_fragments(self):
        self.check_actual_markdown("changes/fixture.md", "change fragments", "用例。", "")

    def test_collaboration_events(self):
        self.check_actual_markdown(COLLABORATION_DOC, "collaboration events",
                                   "<!-- steps: claim -->", "<!-- steps: renamed -->")

    def test_release_packages(self):
        self.check_actual_markdown("README.md", "release packages", 'src="assets/ccx.svg"',
                                   'src="assets/./ccx.svg"')

    def test_moving_a_collaboration_document_out_of_its_directory_runs_its_check(self):
        self.git("config", "diff.renames", "true")
        self.git("mv", COLLABORATION_DOC, "docs/archived.md")
        result = self.staged_hook()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Markdown checks: collaboration events failed", result.stderr)

    def test_removing_the_changelog_runs_the_package_check(self):
        self.git("rm", "--", "CHANGELOG.md")
        result = self.staged_hook()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Markdown checks: release packages failed", result.stderr)
        self.assertIn("CHANGELOG.md", result.stderr)

    def test_checks_in_the_snapshot_do_not_inherit_the_commit_repository(self):
        path = self.repo / COLLABORATION_TEST
        self.write(COLLABORATION_TEST, path.read_text() + """\

import subprocess
git = subprocess.run(['git', 'rev-parse', '--is-inside-work-tree'], capture_output=True)
assert git.returncode != 0, 'the staged snapshot inherited a Git repository'
""")
        self.git("add", "--", COLLABORATION_TEST)
        self.record_quality("Linux")
        git_dir = self.repo / ".git"
        self.env.update(GIT_DIR=str(git_dir), GIT_INDEX_FILE=str(git_dir / "index"), GIT_WORK_TREE=str(self.repo))
        result = self.staged_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Checking collaboration events", result.stdout)


class QualityRecordTest(HookRepository):
    """The gate records the tree that the hook looks up."""

    def record_pass(self, system="Linux"):
        import quality_gate
        environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        with mock.patch.object(quality_gate, "ROOT", self.repo), \
             mock.patch.object(quality_gate.platform, "system", return_value=system), \
             mock.patch.dict(os.environ, environment, clear=True):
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
        measured = measured_tree(tree, repo=self.repo)
        self.assertEqual([path.name for path in records.iterdir()], [measured])
        self.assertIn("system Linux\n", (records / measured).read_text())
        self.assertNotEqual(measured, tree)
        self.assertEqual(self.hook(), 0)

    def test_linux_quality_preserves_a_previous_darwin_pass(self):
        self.select_system("Darwin")
        self.commit()
        self.write("tests/check.sh", "exit 0\n")
        self.record_pass("Darwin")
        tree = self.record_pass("Linux")
        records = self.repo / ".git" / "ccx-quality"
        measured = measured_tree(tree, repo=self.repo)
        self.assertIn("system Linux\n", (records / measured).read_text())
        self.assertIn("system Darwin\n", (records / "macos" / measured).read_text())
        self.assertEqual(self.hook(), 0)

    def test_markdown_changes_can_reuse_both_gate_records(self):
        self.select_system("Darwin")
        self.commit()
        self.write("tests/check.sh", "exit 0\n")
        self.record_pass("Darwin")
        self.record_pass("Linux")
        self.write_readme("edited after the gate\n")
        self.write("docs/guide.md", "# Guide\n")
        self.assertEqual(self.hook(), 0)
        self.write("tests/check.sh", "exit 1\n")
        self.git("add", "-A")
        result = self.staged_hook()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("has no macOS pass record", result.stderr)
        self.assertIn("has not passed make quality", result.stderr)

    def test_a_record_cannot_reuse_a_check_of_unstaged_markdown(self):
        self.select_system("Darwin")
        self.commit()
        for name in (COLLABORATION_TEST, COLLABORATION_DOC):
            path = self.repo / name
            self.write(name, path.read_text().replace("claim", "claim-task"))
        working = subprocess.run([sys.executable, "tools/check_markdown.py"], cwd=self.repo,
                                 env=self.env, capture_output=True, text=True)
        self.assertEqual(working.returncode, 0, working.stderr)
        self.record_pass("Darwin")
        tree = self.record_pass("Linux")
        self.git("add", "--", COLLABORATION_TEST)
        staged = self.git("write-tree").strip()
        self.assertNotEqual(staged, tree)
        self.assertEqual(measured_tree(staged, repo=self.repo), measured_tree(tree, repo=self.repo))
        result = self.staged_hook()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Markdown checks: collaboration events failed", result.stderr)
        self.git("add", "--", COLLABORATION_DOC)
        result = self.staged_hook()
        self.assertEqual(result.returncode, 0, result.stderr)


class MacOSCheckTest(HookRepository):
    def run_check(self, run, *, system="Darwin"):
        import check_macos
        import quality_gate
        with mock.patch.object(check_macos, "ROOT", self.repo), \
             mock.patch.object(quality_gate, "ROOT", self.repo), \
             mock.patch.object(check_macos.platform, "system", return_value=system), \
             mock.patch.object(check_macos, "subprocess", mock.Mock(
                 run=run, CalledProcessError=subprocess.CalledProcessError)), \
             mock.patch.dict(os.environ, {**self.env, "CCX_NATIVE_SCOPE": "baseline",
                                          "CCX_NATIVE_TARGET": "riscv64-linux-lp64",
                                          "CCX_REQUIRE_RUNNERS": "", "MAKEFLAGS": "-i"}, clear=True):
            return check_macos.main()

    def test_check_runs_install_and_full_host_checks_and_records_only_macos(self):
        self.commit()
        run = mock.Mock()
        self.assertEqual(self.run_check(run), 0)
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         [[sys.executable, "tests/tools/install_test.py"], ["make", "check"]])
        for call in run.call_args_list:
            env = call.kwargs["env"]
            self.assertEqual(env["CCX_NATIVE_SCOPE"], "full")
            self.assertEqual(env["CCX_REQUIRE_RUNNERS"], "macos-arm64 macos-x86_64 clang")
            self.assertNotIn("CCX_NATIVE_TARGET", env)
            self.assertNotIn("MAKEFLAGS", env)
            self.assertTrue(call.kwargs["check"])
        measured = measured_tree("HEAD", repo=self.repo)
        directory = self.repo / ".git/ccx-quality"
        self.assertIn("system Darwin\n", (directory / "macos" / measured).read_text())
        self.assertFalse((directory / measured).exists())

    def test_failed_check_records_nothing(self):
        self.commit()
        for earlier_commands in ([], [None]):
            with self.subTest(earlier_commands=earlier_commands):
                error = subprocess.CalledProcessError(1, "failed command")
                run = mock.Mock(side_effect=[*earlier_commands, error])
                self.assertEqual(self.run_check(run), 1)
                self.assertFalse((self.repo / ".git/ccx-quality").exists())

    def test_changed_working_tree_records_nothing(self):
        self.commit()

        def edit_during_check(argv, **kwargs):
            if argv == ["make", "check"]:
                self.write("tests/check.sh", "exit 0\n")

        self.assertEqual(self.run_check(edit_during_check), 1)
        self.assertFalse((self.repo / ".git/ccx-quality").exists())

    def test_linux_rejects_the_entry_point_before_running_checks(self):
        run = mock.Mock()
        self.assertEqual(self.run_check(run, system="Linux"), 1)
        run.assert_not_called()
        self.assertFalse((self.repo / ".git/ccx-quality").exists())


if __name__ == "__main__":
    unittest.main()
