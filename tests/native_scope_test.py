#!/usr/bin/env python3
"""Checks that make check runs the baseline native suites and the quality gate the full ones."""

import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from quality_gate import native_environment  # noqa: E402

NATIVE_TEST = "sh tests/native_test.sh ./ccx"
# Variables of an enclosing make, such as make quality, which runs these tests.
MAKE_VARIABLES = ("MAKEFLAGS", "MFLAGS", "MAKELEVEL", "MAKEOVERRIDES", "CCX_NATIVE_SCOPE")


class QualityGateTest(unittest.TestCase):
    def test_selects_every_suite_on_the_host_target(self):
        env = native_environment({"PATH": "/bin", "CCX_NATIVE_SCOPE": "baseline",
                                  "CCX_NATIVE_TARGET": "riscv64-linux-lp64"})
        self.assertEqual(env, {"PATH": "/bin", "CCX_NATIVE_SCOPE": "full"})


class MakeCheckTest(unittest.TestCase):
    def native_commands(self, *arguments, **variables):
        """Return the native test commands that make check would run, without building anything."""
        env = {name: value for name, value in os.environ.items() if name not in MAKE_VARIABLES}
        result = subprocess.run(["make", "-n", "-o", "ccx", "-o", "build/unit", "check", *arguments],
                                cwd=ROOT, env={**env, **variables}, capture_output=True, text=True, check=True)
        return [line for line in result.stdout.splitlines() if "tests/native_test.sh" in line]

    def test_runs_the_baseline_suites_by_default(self):
        self.assertEqual(self.native_commands(), [f"CCX_NATIVE_SCOPE=baseline {NATIVE_TEST}"])

    def test_takes_the_scope_from_the_environment_or_the_command_line(self):
        full = [f"CCX_NATIVE_SCOPE=full {NATIVE_TEST}"]
        self.assertEqual(self.native_commands(CCX_NATIVE_SCOPE="full"), full)
        self.assertEqual(self.native_commands("CCX_NATIVE_SCOPE=full"), full)


if __name__ == "__main__":
    unittest.main()
