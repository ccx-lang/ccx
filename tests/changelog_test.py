#!/usr/bin/env python3
"""Exercise change records against real Git merge and squash histories."""

from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import changelog


class ChangelogTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Release test")
        self.git("config", "user.email", "test@example.com")
        self.write("src/version.ccx", 'static const char version[] = "0.1.0-dev";\n')
        self.write("CHANGELOG.md", "# CCX 变更记录\n")
        self.commit("Initial source")

    def git(self, *args):
        with patch.dict(os.environ, {
            "GIT_AUTHOR_DATE": "2026-12-08T01:00:00Z",
            "GIT_COMMITTER_DATE": "2026-12-07T18:00:00-08:00",
        }):
            return changelog.git(self.root, *args)

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)

    def integrate(self):
        self.git("switch", "-c", "feature")
        self.write("changes/first.md", "- 开发流程 | 改进 | 一般合并。\n- 测试框架 | 修复 | 并行测试。\n")
        self.commit("Add first fragment")
        self.git("switch", "main")
        self.git("merge", "--no-ff", "-m", "Merge pull request #9 from dev/feature", "feature")
        self.git("switch", "-c", "other")
        self.write("changes/squash.md", "- 语言 | 新增 | 支持 `a | b`。\n")
        self.commit("Add second fragment")
        self.git("switch", "main")
        self.git("merge", "--squash", "other")
        self.commit("Add language support (#11)")

    def test_check_fragment(self):
        base = self.git("rev-parse", "HEAD").strip()
        with self.assertRaisesRegex(changelog.ChangeError, "add a new"):
            changelog.check(self.root, base)
        for row, error in (("- wrong | 修复 | 内容", "unknown part"),
                           ("- 文档 | wrong | 内容", "unknown change type"),
                           ("more text", "expected"), ("", "empty")):
            with self.subTest(row=row):
                self.write("changes/added.md", row + ("\n" if row else ""))
                with self.assertRaisesRegex(changelog.ChangeError, error):
                    changelog.check(self.root, None)
        self.write("changes/added.md", "- 文档 | 修复 | 内容。\n")
        self.commit("Change record")
        changelog.check(self.root, base)
        with self.assertRaisesRegex(changelog.ChangeError, "add a new"):
            changelog.check(self.root, "HEAD")

    def test_normal_pr_preserves_previous_fragments(self):
        self.integrate()
        base = self.git("rev-parse", "HEAD").strip()
        self.git("switch", "-c", "another-feature")
        self.write("changes/new.md", "- 文档 | 新增 | 新说明。\n")
        changelog.check(self.root, base)
        old = self.root / "changes/first.md"
        saved = old.read_text(encoding="utf-8")
        old.unlink()
        with self.assertRaisesRegex(changelog.ChangeError, "preserve existing.*first.md"):
            changelog.check(self.root, base)
        old.write_text(saved.splitlines()[0] + "\n", encoding="utf-8")
        with self.assertRaisesRegex(changelog.ChangeError, "preserve existing.*first.md"):
            changelog.check(self.root, base)

    def test_only_final_release_may_consume_fragments(self):
        self.integrate()
        base = self.git("rev-parse", "HEAD").strip()
        self.git("switch", "-c", "release/v0.1.0")
        changelog.release(self.root, "0.1.0-rc.1")
        changelog.verify_release(self.root, "0.1.0-rc.1", base)
        old = self.root / "changes/first.md"
        saved = old.read_text(encoding="utf-8")
        old.unlink()
        with self.assertRaisesRegex(changelog.ChangeError, "preserve existing"):
            changelog.verify_release(self.root, "0.1.0-rc.1", base)
        old.write_text(saved, encoding="utf-8")
        with redirect_stderr(StringIO()):
            changelog.release(self.root, "0.1.0")
        accepted = changelog.verify_release(self.root, "0.1.0", base)
        (self.root / "CHANGELOG.md").write_text(accepted.splitlines()[0] + "\n", encoding="utf-8")
        with self.assertRaisesRegex(changelog.ChangeError, "preserve all merged fragments"):
            changelog.verify_release(self.root, "0.1.0", base)

    def test_preview_and_release(self):
        self.integrate()
        preview = changelog.preview(self.root)
        self.assertLess(preview.index("### 语言"), preview.index("### 测试框架"))
        self.assertLess(preview.index("### 测试框架"), preview.index("### 开发流程"))
        self.assertIn("语言\n\n- 新增：支持 `a | b`。（[#11]", preview)
        self.assertEqual(preview.count("，2026-12-08）"), 3)
        self.assertEqual(preview.count("pull/9"), 2)
        with redirect_stderr(StringIO()) as hint:
            changelog.release(self.root, "0.1.0")
        self.assertIn("MINOR", hint.getvalue())
        self.assertEqual(list((self.root / "changes").glob("*")), [])
        notes = changelog.verify_release(self.root, "0.1.0")
        self.assertTrue(notes.startswith("## v0.1.0（"))
        self.assertIn(preview.split("\n\n", 1)[1], notes)

    def test_release_verification(self):
        self.integrate()
        changelog.release(self.root, "0.1.0-rc.1")
        self.assertIn("pull/9", changelog.verify_release(self.root, "0.1.0-rc.1"))
        with self.assertRaisesRegex(changelog.ChangeError, "does not match"):
            changelog.verify_release(self.root, "0.1.0")
        self.write("CHANGELOG.md", "# Changelog\n\n## v0.1.0-rc.1\n")
        with self.assertRaisesRegex(changelog.ChangeError, "must not have"):
            changelog.verify_release(self.root, "0.1.0-rc.1")
        self.write("src/version.ccx", 'static const char version[] = "0.1.0";\n')
        with self.assertRaisesRegex(changelog.ChangeError, "all change fragments"):
            changelog.verify_release(self.root, "0.1.0")
        with redirect_stderr(StringIO()):
            changelog.release(self.root, "0.1.0")
        self.write("CHANGELOG.md", "# Changelog\n")
        with self.assertRaisesRegex(changelog.ChangeError, "exactly one"):
            changelog.verify_release(self.root, "0.1.0")

    def test_tagged_version_cannot_consume_later_fragments(self):
        self.integrate()
        with redirect_stderr(StringIO()):
            changelog.release(self.root, "0.1.0")
        self.commit("Prepare initial release")
        self.git("tag", "-a", "v0.1.0", "-m", "CCX 0.1.0")
        original = changelog.verify_release(self.root, "0.1.0")

        self.write("changes/late.md", "- 文档 | 修复 | 更正发布说明。\n")
        self.commit("Fix release documentation (#12)")
        base = self.git("rev-parse", "HEAD").strip()
        self.git("switch", "-c", "release/v0.1.0")
        late = self.root / "changes/late.md"
        old_row = late.read_bytes()
        repeated = changelog.preview(self.root).split("\n\n", 1)[1]
        with self.assertRaisesRegex(changelog.ChangeError, r"tag v0\.1\.0 already exists"):
            changelog.release(self.root, "0.1.0")
        self.assertEqual(late.read_bytes(), old_row)
        self.assertEqual(self.git("status", "--porcelain"), "")

        # Even a hand-edited release PR that includes the late entry must fail.
        self.write("CHANGELOG.md", original + "\n\n" + repeated + "\n")
        late.unlink()
        with self.assertRaisesRegex(changelog.ChangeError, r"tag v0\.1\.0 already exists"):
            changelog.verify_release(self.root, "0.1.0", base)
        self.git("restore", "CHANGELOG.md", "changes/late.md")
        with redirect_stderr(StringIO()):
            changelog.release(self.root, "0.1.1")
        notes = changelog.verify_release(self.root, "0.1.1", base)
        self.assertIn("/pull/12", notes)
        self.git("restore", ".")
        self.git("switch", "--detach", "v0.1.0")
        self.assertEqual(changelog.verify_release(self.root, "0.1.0"), original)

    def test_release_checks_origin_for_an_unfetched_prerelease_tag(self):
        self.integrate()
        changelog.release(self.root, "0.1.0-rc.1")
        self.commit("Prepare prerelease")
        self.git("tag", "-a", "v0.1.0-rc.1", "-m", "CCX 0.1.0-rc.1")
        with tempfile.TemporaryDirectory() as remote:
            changelog.git(Path(remote), "init", "--bare", "-q")
            self.git("remote", "add", "origin", remote)
            self.git("tag", "nested/refs/tags/v0.1.0-rc.2")
            self.git("push", "origin", "main", "v0.1.0-rc.1", "nested/refs/tags/v0.1.0-rc.2")
            self.git("tag", "-d", "v0.1.0-rc.1")
            self.assertEqual(self.git("tag", "--list", "v0.1.0-rc.1"), "")
            base = self.git("rev-parse", "HEAD").strip()
            with self.assertRaisesRegex(changelog.ChangeError, "already exists.*origin"):
                changelog.release(self.root, "0.1.0-rc.1")
            with self.assertRaisesRegex(changelog.ChangeError, "already exists.*origin"):
                changelog.verify_release(self.root, "0.1.0-rc.1", base)
            self.assertEqual(self.git("status", "--porcelain"), "")
            changelog.release(self.root, "0.1.0-rc.2")
            changelog.verify_release(self.root, "0.1.0-rc.2", base)

    def test_release_refresh_keeps_previous_fragments_and_summary(self):
        self.integrate()
        self.git("switch", "-c", "release/v0.1.0")
        with redirect_stderr(StringIO()):
            changelog.release(self.root, "0.1.0")
        notes = self.root / "CHANGELOG.md"
        notes.write_text(notes.read_text().replace("### 语言", "发布概述。\n\n### 语言"), encoding="utf-8")
        self.commit("Prepare release")
        self.git("switch", "main")
        self.write("changes/late.md", "- 语言 | 修复 | 解析问题。\n")
        self.commit("Fix parser (#12)")
        self.git("switch", "release/v0.1.0")
        self.git("merge", "main")
        with redirect_stderr(StringIO()):
            changelog.release(self.root, "0.1.0")
        actual = changelog.verify_release(self.root, "0.1.0")
        self.assertEqual(actual.count("### 语言"), 1)
        for part in ("发布概述", "pull/9", "pull/11", "pull/12"):
            self.assertIn(part, actual)


if __name__ == "__main__":
    unittest.main()
