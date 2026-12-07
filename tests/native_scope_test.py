#!/usr/bin/env python3
"""Checks that make check runs the baseline native suites and the quality gate the full ones."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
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
    def native_scopes(self, *arguments, **variables):
        """Return the CCX_NATIVE_SCOPE that each native test command of make check sees. A stub
        shell records the commands of the recipe in place of running them."""
        env = {name: value for name, value in os.environ.items() if name not in MAKE_VARIABLES}
        with tempfile.TemporaryDirectory() as folder:
            shell, log = Path(folder, "shell"), Path(folder, "commands")
            shell.write_text('#!/bin/sh\nprintf \'%s\\t%s\\n\' "${CCX_NATIVE_SCOPE-unset}" "$2" >> "$COMMAND_LOG"\n')
            shell.chmod(0o755)
            subprocess.run(["make", "-o", "ccx", "-o", "build/unit", f"SHELL={shell}", "check", *arguments],
                           cwd=ROOT, env={**env, **variables, "COMMAND_LOG": str(log)},
                           capture_output=True, text=True, check=True)
            rows = [line.split("\t", 1) for line in log.read_text().splitlines()]
        return [scope for scope, command in rows if command == NATIVE_TEST]

    def test_runs_the_baseline_suites_by_default(self):
        self.assertEqual(self.native_scopes(), ["baseline"])

    def test_takes_the_scope_from_the_environment_or_the_command_line(self):
        self.assertEqual(self.native_scopes(CCX_NATIVE_SCOPE="full"), ["full"])
        self.assertEqual(self.native_scopes("CCX_NATIVE_SCOPE=full"), ["full"])

    def test_passes_the_scope_unchanged_for_native_test_to_check(self):
        self.assertEqual(self.native_scopes("CCX_NATIVE_SCOPE=full baseline"), ["full baseline"])


if __name__ == "__main__":
    unittest.main()
