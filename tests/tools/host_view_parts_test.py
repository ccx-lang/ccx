#!/usr/bin/env python3
"""Checks that a host view is regenerated when a module part its manifest lists changes."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
# Variables of an enclosing make, such as make quality, which runs these tests.
MAKE_VARIABLES = ("MAKEFLAGS", "MFLAGS", "MAKELEVEL", "MAKEOVERRIDES")
INTERFACES = ("src/location.ccx", "src/types.ccx", "src/abi.ccx", "runtime/text_builder.ccx",
              "targets/riscv64-linux-lp64.target")


class HostViewPartsTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        shutil.copy(ROOT / "Makefile", self.folder / "Makefile")
        types = "module ccx.types src/types.ccx\nmodule-part ccx.types src/types/layout.ccx\n"
        manifests = {
            "tools/c.ccx": types + "module ccx.c src/c.ccx\nmodule-part ccx.c src/c/statements.ccx\n",
            "tools/code.ccx": types + "module ccx.code src/code.ccx\n",
        }
        sources = ("src/c.ccx", "src/c/statements.ccx", "src/code.ccx", "src/types/layout.ccx", *INTERFACES)
        for path, text in {**manifests, **{path: "" for path in sources}}.items():
            (self.folder / path).parent.mkdir(parents=True, exist_ok=True)
            (self.folder / path).write_text(text)
        # The stub host view tool writes the C file and the header it is asked for.
        self.tool = self.folder / "tool"
        self.tool.write_text('#!/bin/sh\nfor last; do :; done\n: > "$last"; : > "$last.deps.h"\n')
        self.tool.chmod(0o755)
        self.views = ("build/c.c.deps.h", "build/code.c.deps.h")
        self.assertEqual(self.make(*self.views), 0)
        self.age(*manifests, *sources, "tool", seconds=200)
        self.age(*self.views, seconds=100)

    def age(self, *paths, seconds):
        for path in paths:
            when = (self.folder / path).stat().st_mtime - seconds
            os.utime(self.folder / path, (when, when))

    def make(self, *targets, question=False):
        env = {name: value for name, value in os.environ.items() if name not in MAKE_VARIABLES}
        return subprocess.run(["make", *(["-q"] if question else []), f"HOST_VIEW_CCX={self.tool}", *targets],
                              cwd=self.folder, env=env, capture_output=True, text=True).returncode

    def stale(self, view):
        return self.make(view, question=True) != 0

    def test_a_view_is_current_when_nothing_changed(self):
        self.assertEqual([self.stale(view) for view in self.views], [False, False])

    def test_a_changed_part_makes_its_view_stale(self):
        os.utime(self.folder / "src/c/statements.ccx")
        self.assertEqual([self.stale(view) for view in self.views], [True, False])

    def test_a_part_of_another_module_in_the_manifest_counts_too(self):
        os.utime(self.folder / "src/types/layout.ccx")
        self.assertEqual([self.stale(view) for view in self.views], [True, True])


if __name__ == "__main__":
    unittest.main()
