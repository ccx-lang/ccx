#!/usr/bin/env python3
"""Unit tests for the checks in tools/bootstrap_linux.py and the native test target selection."""

import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from bootstrap_linux import PT_DYNAMIC, PT_INTERP, elf_problem, executed_programs, trace_problem  # noqa: E402

PT_LOAD = 1


def elf(machine=243, kinds=(PT_LOAD,), entry_size=56, ident=b"\x7fELF\x02\x01"):
    """Build a 64-bit ELF header followed by program headers of the given types."""
    header = bytearray(64)
    header[:len(ident)] = ident
    header[18:20] = machine.to_bytes(2, "little")
    header[32:40] = (64).to_bytes(8, "little")
    header[54:56] = entry_size.to_bytes(2, "little")
    header[56:58] = len(kinds).to_bytes(2, "little")
    table = b"".join(kind.to_bytes(4, "little") + bytes(52) for kind in kinds)
    return bytes(header) + table


class ElfTest(unittest.TestCase):
    def test_accepts_static_executable(self):
        self.assertIsNone(elf_problem(elf(kinds=(PT_LOAD, PT_LOAD)), "riscv64-linux-lp64"))
        self.assertIsNone(elf_problem(elf(machine=62), "x86-64-linux-lp64"))
        self.assertIsNone(elf_problem(elf(machine=183), "aarch64-linux-lp64"))

    def test_rejects_interpreter_and_dynamic_section(self):
        for kind in (PT_INTERP, PT_DYNAMIC):
            self.assertEqual(elf_problem(elf(kinds=(PT_LOAD, kind)), "riscv64-linux-lp64"),
                             "not a static executable")

    def test_rejects_other_machine(self):
        self.assertEqual(elf_problem(elf(machine=62), "riscv64-linux-lp64"), "not a riscv64-linux-lp64 ELF")

    def test_rejects_other_formats(self):
        for ident in (b"\x7fELF\x01\x01", b"\x7fELF\x02\x02", b"\xcf\xfa\xed\xfe\x02\x01"):
            self.assertEqual(elf_problem(elf(ident=ident), "riscv64-linux-lp64"),
                             "not a 64-bit little-endian ELF")
        self.assertEqual(elf_problem(elf()[:63], "riscv64-linux-lp64"), "not a 64-bit little-endian ELF")

    def test_rejects_truncated_program_headers(self):
        self.assertEqual(elf_problem(elf(kinds=(PT_LOAD, PT_INTERP))[:-1], "riscv64-linux-lp64"),
                         "malformed program header table")
        self.assertEqual(elf_problem(elf(entry_size=32), "riscv64-linux-lp64"),
                         "malformed program header table")


class TraceTest(unittest.TestCase):
    def test_lists_each_executed_program(self):
        trace = "\n".join([
            '100 execve("/out/ccx-stage1", ["/out/ccx-stage1", "build"], 0x7ffd /* 3 vars */) = 0',
            '100 openat(AT_FDCWD, "bootstrap.ccx", O_RDONLY) = 3',
            '101 execveat(3, "tool \\"x\\"", ["tool"], 0x0, 0 <unfinished ...>',
            '101 <... execveat resumed>) = -1 ENOENT (No such file or directory)',
            '102 +++ exited with 0 +++',
        ])
        self.assertEqual(executed_programs(trace), ["/out/ccx-stage1", 'tool \\"x\\"'])

    def test_ignores_other_calls_naming_execve(self):
        self.assertEqual(executed_programs('100 openat(AT_FDCWD, "/bin/execve(", O_RDONLY) = 3'), [])
        self.assertEqual(executed_programs('100 myexecve("/bin/true") = 0'), [])

    def test_accepts_only_the_compiler(self):
        compiler = '100 execve("/out/ccx", ["/out/ccx"], 0x0 /* 1 var */) = 0'
        self.assertIsNone(trace_problem(compiler, "/out/ccx"))
        self.assertIsNone(trace_problem(f"{compiler}\n{compiler}", "/out/ccx"))

    def test_rejects_other_or_missing_programs(self):
        compiler = '100 execve("/out/ccx", ["/out/ccx"], 0x0 /* 1 var */) = 0'
        other = '101 execve("/usr/bin/as", ["as"], 0x0 /* 1 var */) = 0'
        self.assertEqual(trace_problem(f"{compiler}\n{other}", "/out/ccx"),
                         "executed other programs: ['/usr/bin/as']")
        self.assertEqual(trace_problem(f"{other}\n{compiler}", "/out/ccx"),
                         "executed other programs: ['/usr/bin/as']")
        self.assertEqual(trace_problem(other, "/out/ccx"), "no execution of /out/ccx")
        self.assertEqual(trace_problem("", "/out/ccx"), "no execution of /out/ccx")


class NativeTargetTest(unittest.TestCase):
    def native_test(self, **variables):
        return subprocess.run(["sh", "tests/native_test.sh", "/nonexistent/ccx"], cwd=ROOT,
                              env={**os.environ, **variables}, capture_output=True, text=True, check=False)

    def test_rejects_unknown_target_before_testing(self):
        result = self.native_test(CCX_NATIVE_TARGET="x86-64-windows-llp64")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "native_test.sh: unsupported CCX_NATIVE_TARGET: x86-64-windows-llp64\n")

    def test_rejects_unknown_scope_before_testing(self):
        result = self.native_test(CCX_NATIVE_TARGET="x86-64-macos-lp64", CCX_NATIVE_SCOPE="mutation")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "native_test.sh: unsupported CCX_NATIVE_SCOPE: mutation\n")


if __name__ == "__main__":
    unittest.main()
