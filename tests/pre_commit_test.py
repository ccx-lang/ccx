#!/usr/bin/env python3
"""Checks that tools/hooks/pre-commit accepts a recorded tree or a change to Markdown files only, whose
staged change fragments it checks."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "tools" / "hooks" / "pre-commit"


class PreCommitTest(unittest.TestCase):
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
        self.write("src/main.c", "int main(void) { return 1; }\n")
        self.git("add", "-A")
        records = self.repo / ".git" / "ccx-quality"
        records.mkdir()
        (records / self.git("write-tree").strip()).write_text("report test\n")
        self.assertEqual(self.hook(), 0)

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


if __name__ == "__main__":
    unittest.main()
