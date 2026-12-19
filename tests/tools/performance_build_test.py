#!/usr/bin/env python3
"""Check the performance gate's builds: layout padding, manifest rewriting, entry offsets, tree
exports and, with ./ccx on a supported native host, layouts that move the benchmark code."""

import hashlib
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from performance_build import (bench_manifest, build_layouts, entry_offset, export_tree, native_target,
                               pad_constants, pad_source, program_manifest, program_text_bytes)


def native_or_none():
    try:
        return native_target()
    except ValueError:
        return None


SOURCE = """\
target targets/aarch64-macos-lp64.target
module runtime.heap_abi runtime/heap_abi.ccx
module ccx.location src/location.ccx
module benchmarks.integer benchmarks/integer.ccx
module tests.macho_hot_loop tests/language/macho_hot_loop.ccx
link runtime.heap_abi
entry benchmarks.integer
"""


class PadTest(unittest.TestCase):
    def test_pad_constants_are_reproducible(self):
        self.assertEqual(pad_constants(7, 0), [])
        self.assertEqual(pad_constants(7, 3), pad_constants(7, 3))
        self.assertNotEqual(pad_constants(7, 3), pad_constants(7, 4))
        self.assertNotEqual(pad_constants(8, 3), pad_constants(7, 3))
        self.assertTrue(all(0 < c < 1 << 31 for c in pad_constants(7, 3)))
        self.assertTrue(1 <= len(pad_constants(7, 5)) <= 512)

    def test_pad_source_declares_the_first_module(self):
        text = pad_source([1, 70000])
        self.assertTrue(text.startswith("module aaa.layout_pad;\n"))
        self.assertIn("layout_pad_sink = 1u;", text)
        self.assertIn("layout_pad_sink = 70000u;", text)


class ManifestTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.tool, self.compiler, self.empty = base / "tool", base / "compiler", base / "empty"
        for root, paths in ((self.tool, ("benchmarks/integer.ccx", "tests/language/macho_hot_loop.ccx")),
                            (self.compiler, ("runtime/heap_abi.ccx", "src/location.ccx",
                                             "targets/aarch64-macos-lp64.target")),
                            (self.empty, ("targets/aarch64-macos-lp64.target",))):
            for path in paths:
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text("")
        self.source = base / "integer.build"
        self.source.write_text(SOURCE)
        self.pad = base / "pad.ccx"

    def test_manifest_takes_workloads_from_the_tool_tree(self):
        tool, compiler = self.tool, self.compiler
        lines = bench_manifest(self.source, tool, compiler, "aarch64-macos-lp64", self.pad).splitlines()
        self.assertEqual(lines[0], f"target {compiler}/targets/aarch64-macos-lp64.target")
        self.assertEqual(lines[1], f"module aaa.layout_pad {self.pad}")
        self.assertIn(f"module runtime.heap_abi {compiler}/runtime/heap_abi.ccx", lines)
        self.assertIn(f"module ccx.location {compiler}/src/location.ccx", lines)
        self.assertIn(f"module benchmarks.integer {tool}/benchmarks/integer.ccx", lines)
        self.assertIn(f"module tests.macho_hot_loop {tool}/tests/language/macho_hot_loop.ccx", lines)
        self.assertIn("link runtime.heap_abi", lines)
        self.assertIn("entry benchmarks.integer", lines)
        self.assertEqual(lines[-1], "link aaa.layout_pad")

    def test_manifest_without_pad_keeps_the_module_list(self):
        text = bench_manifest(self.source, self.tool, self.compiler, "aarch64-macos-lp64", None)
        self.assertNotIn("aaa.layout_pad", text)

    def test_manifest_names_a_missing_runtime_file(self):
        with self.assertRaisesRegex(FileNotFoundError, "runtime/heap_abi.ccx"):
            bench_manifest(self.source, self.tool, self.empty, "aarch64-macos-lp64", None)

    def test_program_manifest_takes_every_module_from_the_source_tree(self):
        source_root = self.tool
        for path in ("runtime/heap_abi.ccx", "src/location.ccx"):
            (source_root / path).parent.mkdir(parents=True, exist_ok=True)
            (source_root / path).write_text("")
        lines = program_manifest(self.source, source_root, self.compiler, "aarch64-macos-lp64").splitlines()
        self.assertEqual(lines[0], f"target {self.compiler}/targets/aarch64-macos-lp64.target")
        self.assertIn(f"module runtime.heap_abi {source_root}/runtime/heap_abi.ccx", lines)
        self.assertIn(f"module benchmarks.integer {source_root}/benchmarks/integer.ccx", lines)


class EntryTest(unittest.TestCase):
    def test_entry_offset_reads_macho_and_elf(self):
        command = struct.pack("<IIQQ", 0x80000028, 24, 0x4000, 0)
        macho = struct.pack("<IiiIIIII", 0xfeedfacf, 0x0100000c, 0, 2, 1, len(command), 0, 0) + command
        elf = b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack("<HHIQ", 2, 0xb7, 1, 0x10078) + bytes(40)
        self.assertEqual(entry_offset(macho), 0x4000)
        self.assertEqual(entry_offset(elf), 0x10078)
        with self.assertRaises(ValueError):
            entry_offset(bytes(64))


class ExportTest(unittest.TestCase):
    def test_export_reuses_the_tree_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder)
            first = export_tree("HEAD", cache)
            tree = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=ROOT, text=True).strip()
            self.assertEqual(first, cache / "trees" / tree)
            self.assertTrue((first / "Makefile").is_file())
            (first / "marker").write_text("kept")
            self.assertEqual(export_tree("HEAD", cache), first)
            self.assertTrue((first / "marker").exists())


@unittest.skipUnless(native_or_none() and (ROOT / "ccx").exists(), "needs a native target and ./ccx")
class NativeTest(unittest.TestCase):
    def test_layouts_move_the_benchmark(self):
        with tempfile.TemporaryDirectory() as folder:
            images = build_layouts(ROOT / "ccx", ROOT, ROOT, native_target(), 7, 3, Path(folder))
            self.assertEqual([image["layout"] for image in images], [0, 1, 2])
            self.assertEqual(len({image["entry"] for image in images}), 3)
            self.assertEqual(images[0]["shift"], 0)
            for image in images:
                data = image["image"].read_bytes()
                self.assertEqual(image["sha256"], hashlib.sha256(data).hexdigest())
                output = subprocess.check_output([image["image"], "fib", "12"], text=True)
                self.assertEqual(output.strip(), "144")

    def test_program_text_is_the_compiler_size(self):
        with tempfile.TemporaryDirectory() as folder:
            size = program_text_bytes(ROOT / "ccx", ROOT, ROOT, native_target(), Path(folder))
            self.assertGreater(size, 500_000)


if __name__ == "__main__":
    unittest.main()
