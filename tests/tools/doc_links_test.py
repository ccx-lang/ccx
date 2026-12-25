#!/usr/bin/env python3
"""Checks that tools/doc_links.py finds relative Markdown links whose file or heading is missing,
derives heading anchors the way GitHub does, and refuses links to line numbers."""

from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import doc_links


class Documents(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def problems(self):
        return [str(problem) for problem in doc_links.check(doc_links.working_tree(self.root))]


class LinkTest(Documents):
    def test_accepts_links_to_existing_files_and_headings(self):
        self.write("b.md", "# 标题\n\n## 第二节\n")
        self.write("sub/c.md", "[上一级](../b.md#第二节)\n")
        self.write("src/x.ccx", "module x;\n")
        self.write("img.svg", "<svg/>\n")
        self.write("a.md", "# 本节\n\n"
                   "[文件](b.md) [标题](b.md#第二节) [本文](#本节) [目录](sub/) [源码](src/x.ccx)\n"
                   "![图](img.svg) <img src=\"img.svg\" alt=\"图\">\n"
                   "[外部](https://example.com/a.md#x) [邮件](mailto:a@example.com) [协议相对](//example.com)\n")
        self.assertEqual(self.problems(), [])

    def test_reports_a_missing_file_at_its_line(self):
        self.write("a.md", "# 标题\n\n正文 [缺失](missing.md)。\n")
        self.assertEqual(self.problems(), ["a.md:3: missing file: missing.md"])

    def test_reports_missing_anchors_in_other_and_same_files(self):
        self.write("b.md", "# 标题\n")
        self.write("a.md", "[其他](b.md#没有) [本文](#没有)\n")
        self.assertEqual(self.problems(), ["a.md:1: missing anchor: b.md#没有", "a.md:1: missing anchor: #没有"])

    def test_file_names_are_case_sensitive(self):
        # GitHub and Linux resolve names exactly, also when the local file system ignores case.
        self.write("b.md", "# 标题\n")
        self.write("a.md", "[大写](B.md)\n")
        self.assertEqual(self.problems(), ["a.md:1: missing file: B.md"])

    def test_refuses_links_outside_the_repository_and_absolute_paths(self):
        self.write("b.md", "# 标题\n")
        self.write("a.md", "[外部](../outside.md) [绝对](/b.md)\n")
        self.assertEqual(self.problems(), ["a.md:1: link leaves the repository: ../outside.md",
                                           "a.md:1: absolute path; link relative to the document: /b.md"])

    def test_refuses_line_number_links(self):
        self.write("src/x.ccx", "module x;\n")
        self.write("b.md", "# 标题\n")
        self.write("a.md", "[行](src/x.ccx#L12) [范围](src/x.ccx#L3-L5) [文档行](b.md#L2)\n")
        message = "line-number link; link the file or a heading instead"
        self.assertEqual(self.problems(), [f"a.md:1: {message}: src/x.ccx#L12", f"a.md:1: {message}: src/x.ccx#L3-L5",
                                           f"a.md:1: {message}: b.md#L2"])

    def test_refuses_an_anchor_in_a_file_that_is_not_markdown(self):
        self.write("src/x.ccx", "module x;\n")
        self.write("a.md", "[函数](src/x.ccx#target_parse)\n")
        self.assertEqual(self.problems(), ["a.md:1: anchor in a file that is not Markdown: src/x.ccx#target_parse"])

    def test_reads_titles_angle_brackets_parentheses_and_escapes(self):
        self.write("b.md", "# 标题\n")
        self.write("b c.md", "# 标题\n")
        self.write("dir/f(1).md", "# 标题\n")
        self.write("a.md", "[题注](b.md \"说明\") [尖括号](<b c.md#标题>) [括号](dir/f(1).md) [转义](b%20c.md)\n"
                   "[缺失](<missing file.md>)\n")
        self.assertEqual(self.problems(), ["a.md:2: missing file: missing file.md"])

    def test_checks_reference_definitions(self):
        self.write("b.md", "# 标题\n")
        self.write("a.md", "见 [甲][a] 和 [乙][b]。\n\n[a]: b.md#标题\n[b]: missing.md \"说明\"\n")
        self.assertEqual(self.problems(), ["a.md:4: missing file: missing.md"])

    def test_ignores_code_blocks_and_code_spans(self):
        self.write("a.md", "```text\n[围栏](missing.md)\n## 围栏中的标题\n```\n"
                   "~~~\n[波浪线](missing.md)\n~~~\n\n"
                   "`[行内](missing.md)` 和 ``[双反引号](missing.md)``\n"
                   "[围栏标题](#围栏中的标题)\n")
        self.assertEqual(self.problems(), ["a.md:10: missing anchor: #围栏中的标题"])

    def test_checks_every_markdown_file_below_the_root(self):
        self.write("docs/design/a.md", "[缺失](missing.md)\n")
        self.write("README.md", "[设计](docs/design/a.md)\n")
        self.assertEqual(self.problems(), ["docs/design/a.md:1: missing file: missing.md"])


class AnchorTest(Documents):
    def anchors(self, text):
        self.write("b.md", text)
        return doc_links.anchors(text)

    def test_heading_anchors_follow_github(self):
        anchors = self.anchors(
            "# IR 契约\n"
            "## 阶段 4：`span`\n"
            "### 模块中的 `impl` 块\n"
            "## [链接](x.md) 标题\n"
            "## **粗体** 与 *斜体* 说明\n"
            "## C++ / Rust 对比\n"
            "## foo_bar 与 foo-bar\n"
            "## _强调_ 与 __加粗__\n"
            "## `foo_` 选项\n"
            "## 受管堆（借用）、视图\n"
            "## 结尾的井号 ##\n"
            "Setext 标题\n"
            "===\n")
        self.assertEqual(anchors, {"ir-契约", "阶段-4span", "模块中的-impl-块", "链接-标题", "粗体-与-斜体-说明",
                                   "c--rust-对比", "foo_bar-与-foo-bar", "强调-与-加粗", "foo_-选项", "受管堆借用视图", "结尾的井号", "setext-标题"})

    def test_repeated_headings_get_numbered_anchors(self):
        self.assertEqual(self.anchors("## 重复\n## 重复\n## 重复-1\n## 重复\n"), {"重复", "重复-1", "重复-1-1", "重复-2"})

    def test_a_link_must_spell_the_anchor_exactly(self):
        self.write("b.md", "## IR 契约\n")
        self.write("a.md", "[编码](b.md#ir-%E5%A5%91%E7%BA%A6) [大写](b.md#IR-契约)\n")
        self.assertEqual(self.problems(), ["a.md:1: missing anchor: b.md#IR-契约"])

    def test_html_anchors_count(self):
        self.write("b.md", "<a id=\"start\"></a>\n<a name=\"old\"></a>\n")
        self.write("a.md", "[开始](b.md#start) [旧名](b.md#old)\n")
        self.assertEqual(self.problems(), [])


class TreeTest(Documents):
    def git(self, *arguments):
        environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        environment.update(HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1")
        return subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *arguments],
                              cwd=self.root, env=environment, check=True, capture_output=True, text=True).stdout

    def test_a_git_tree_counts_its_own_files_and_text(self):
        self.git("init", "-q")
        self.write("b.md", "# 标题\n")
        self.write("a.md", "[乙](b.md#标题)\n")
        self.git("add", "-A")
        tree = self.git("write-tree").strip()
        # The working tree changes after staging: the tree still holds the old text and b.md.
        (self.root / "b.md").unlink()
        self.write("a.md", "[缺失](missing.md)\n")
        self.write("c.md", "[缺失](missing.md)\n")
        self.assertEqual([str(problem) for problem in doc_links.check(doc_links.git_tree(self.root, tree))], [])
        self.write("d.md", "[乙](b.md)\n")
        self.git("add", "d.md")
        tree = self.git("write-tree").strip()
        self.assertEqual([str(problem) for problem in doc_links.check(doc_links.git_tree(self.root, tree))], [])

    def test_a_git_work_tree_leaves_out_ignored_files(self):
        self.git("init", "-q")
        self.write(".gitignore", "build/\n")
        self.write("build/report.md", "[缺失](missing.md)\n")
        self.write("untracked.md", "[缺失](gone.md)\n")
        self.write("a.md", "[报告](build/report.md)\n")
        # An untracked file counts, as it will once committed. An ignored file is neither checked nor a
        # valid target: it never reaches GitHub.
        self.assertEqual(self.problems(), ["a.md:1: missing file: build/report.md",
                                           "untracked.md:1: missing file: gone.md"])

    def test_a_deleted_tracked_file_is_missing(self):
        self.git("init", "-q")
        self.write("b.md", "# 标题\n")
        self.write("a.md", "[乙](b.md)\n")
        self.git("add", "-A")
        (self.root / "b.md").unlink()
        self.assertEqual(self.problems(), ["a.md:1: missing file: b.md"])


class CommandTest(Documents):
    def run_main(self, *arguments):
        error = StringIO()
        with redirect_stderr(error):
            status = doc_links.main([*arguments, str(self.root)])
        return status, error.getvalue()

    def test_reports_problems_and_fails(self):
        self.write("a.md", "[缺失](missing.md)\n")
        status, error = self.run_main()
        self.assertEqual(status, 1)
        self.assertEqual(error, "a.md:1: missing file: missing.md\ndoc_links: 1 broken link\n")

    def test_passes_valid_documents(self):
        self.write("a.md", "# 标题\n[本文](#标题)\n")
        self.assertEqual(self.run_main(), (0, ""))


if __name__ == "__main__":
    unittest.main()
