#!/usr/bin/env python3
"""Checks how the quality gate finds the module that a source file belongs to."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from quality_gate import module_file  # noqa: E402


class ModuleFileTest(unittest.TestCase):
    def test_a_module_file_is_its_own_module(self):
        self.assertEqual(module_file(ROOT / "src/c.ccx"), ROOT / "src/c.ccx")

    def test_a_part_belongs_to_the_module_file_named_after_its_directory(self):
        self.assertEqual(module_file(ROOT / "src/c/types.ccx"), ROOT / "src/c.ccx")

    def test_a_directory_without_such_a_module_file_holds_modules(self):
        self.assertEqual(module_file(ROOT / "tests/unit/unit.ccx"), ROOT / "tests/unit/unit.ccx")


if __name__ == "__main__":
    unittest.main()
