#!/usr/bin/env python3
"""Check the quality gate's source limits and required runners."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from quality_gate import (GateError, check_source_lengths, module_file,  # noqa: E402
                          oversized_sources, required_checks)


class RequiredChecksTest(unittest.TestCase):
    def test_darwin_requires_both_macos_runners(self):
        with mock.patch("quality_gate.platform.system", return_value="Darwin"):
            self.assertCountEqual(required_checks({}), ["riscv64", "clang", "macos-arm64", "macos-x86_64"])


class ModuleFileTest(unittest.TestCase):
    def test_a_module_file_is_its_own_module(self):
        self.assertEqual(module_file(ROOT / "src/c.ccx"), ROOT / "src/c.ccx")

    def test_a_part_belongs_to_the_module_file_named_after_its_directory(self):
        self.assertEqual(module_file(ROOT / "src/c/types.ccx"), ROOT / "src/c.ccx")

    def test_a_directory_without_such_a_module_file_holds_modules(self):
        self.assertEqual(module_file(ROOT / "tests/unit/unit.ccx"), ROOT / "tests/unit/unit.ccx")


class SourceLengthTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def write(self, path, lines):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("".join(f"int line{i};\n" for i in range(lines)))

    def test_a_source_of_exactly_the_limit_passes(self):
        self.write("src/limit.ccx", 1500)
        self.assertEqual(oversized_sources(self.root), [])
        check_source_lengths(self.root)

    def test_compiler_and_runtime_sources_over_the_limit_are_listed_with_their_lengths(self):
        self.write("src/c/expressions.ccx", 1501)
        self.write("runtime/host.ccx", 2000)
        self.write("src/ir.ccx", 900)
        self.assertEqual(oversized_sources(self.root),
                         [("src/c/expressions.ccx", 1501), ("runtime/host.ccx", 2000)])

    def test_a_last_line_without_a_newline_still_counts(self):
        target = self.root / "src/tail.ccx"
        target.parent.mkdir(parents=True)
        target.write_text("int x;\n" * 1500 + "int y;")
        self.assertEqual(oversized_sources(self.root), [("src/tail.ccx", 1501)])

    def test_other_directories_and_other_files_are_not_limited(self):
        self.write("tests/native/large.ccx", 5000)
        self.write("tools/large.ccx", 5000)
        self.write("src/notes.md", 5000)
        self.write("runtime/generated.c", 5000)
        self.assertEqual(oversized_sources(self.root), [])

    def test_the_gate_names_each_oversized_file_and_the_rule(self):
        self.write("src/optimize/loops.ccx", 1600)
        self.write("runtime/linux.ccx", 1501)
        with self.assertRaises(GateError) as caught:
            check_source_lengths(self.root)
        message = str(caught.exception)
        self.assertIn("src/optimize/loops.ccx (1600 lines)", message)
        self.assertIn("runtime/linux.ccx (1501 lines)", message)
        self.assertIn("1500", message)
        self.assertIn("split", message)


if __name__ == "__main__":
    unittest.main()
