#!/usr/bin/env python3
"""Check the performance gate's builds: layout padding, manifest rewriting, entry offsets, tree
exports and, with ./ccx on a supported native host, layouts that move the benchmark code."""

import hashlib
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import performance_build
from performance_build import (BuildError, bench_manifest, build_layouts, entry_offset, export_tree,
                               module_pad_source, native_target, pad_constants, pad_source, pad_workload,
                               program_manifest, program_text_bytes, workload_tree)


def native_or_none():
    try:
        return native_target()
    except ValueError:
        return None


SOURCE = """\
target targets/aarch64-macos-lp64.target
module runtime.heap_abi runtime/heap_abi.ccx
module ccx.location src/location.ccx
module-part ccx.location src/location/path.ccx
module benchmarks.integer benchmarks/integer.ccx
module-part benchmarks.integer benchmarks/integer/kernel part.ccx
module tests.macho_hot_loop tests/language/macho_hot_loop.ccx
module-part tests.macho_hot_loop tests/language/macho_hot_loop/kernel.ccx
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


class ModulePadTest(unittest.TestCase):
    def test_pad_goes_after_the_module_line_and_imports(self):
        source = "module a.b;\nimport c.d as d;\n\nint x;\n"
        self.assertEqual(pad_workload(source, "PAD\n"), "module a.b;\nimport c.d as d;\n\n\nPAD\nint x;\n")
        self.assertEqual(pad_workload("module a.b;\nint x;\n", "PAD\n"), "module a.b;\n\nPAD\nint x;\n")
        with self.assertRaisesRegex(BuildError, "module line"):
            pad_workload("int x;\n", "PAD\n")

    def test_pad_function_name_sorts_before_module_functions(self):
        text = module_pad_source([5, 70000], 3)
        self.assertIn('export extern "C" void AAA_pad_3(void)', text)
        self.assertEqual(text.count("ccx_layout_pad_sink = "), 2)
        # Module functions link as __ccx_m_... or ccx.module...; uppercase letters sort before both.
        self.assertLess("AAA_pad_3", "__ccx_m_33_ccx.module.benchmarks.integer.Rng_4_next")
        self.assertLess("_AAA_pad_3", "__ccx_m_33_ccx.module.benchmarks.integer.Rng_4_next")


def fake_macho(entry):
    command = struct.pack("<IIQQ", 0x80000028, 24, entry, 0)
    return struct.pack("<IiiIIIII", 0xfeedfacf, 0x0100000c, 0, 2, 1, len(command), 0, 0) + command


class FakeCompiler:
    """Stands in for `ccx build`: the entry moves with the program pad modulo SLOTS lines, and the
    meta map lists each workload object's functions, the pad first unless PAD_LAST."""

    def __init__(self, slots, pad_last=False):
        self.slots, self.pad_last, self.builds = slots, pad_last, 0

    def __call__(self, command, cwd, log, label, program):
        self.builds += 1
        manifest, sidecar, image = Path(command[2]), Path(command[4].split("=", 1)[1]), Path(command[6])
        self.assertions(command)
        modules = [line.split() for line in manifest.read_text().splitlines() if line.startswith("module ")]
        pad = next((Path(path) for _, name, path in modules if name == "aaa.layout_pad"), None)
        statements = pad.read_text().count("layout_pad_sink = ") if pad else 0
        data = fake_macho(0x4000 + 64 * (statements % self.slots))
        image.write_bytes(data)
        rows = []
        for _, name, path in modules:
            if name == "aaa.layout_pad" or not name.startswith(("benchmarks.", "tests.")):
                continue
            text = Path(path).read_text()
            pads = re.findall(r"void (AAA_pad_\d+)\(", text)
            body = 4 * text.count("ccx_layout_pad_sink = ") + 8 if pads else 0
            functions = [(0, body, pads[0])] if pads else []
            functions.append((body, body + 40, "ccx.module.kernel"))
            if self.pad_last and pads:
                functions = [(0, 40, "ccx.module.kernel"), (40, 40 + body, pads[0])]
            rows.append(f"object 4096 {path.encode().hex()}")
            rows += [f"{first} {end} 1 {name.encode().hex()} 1 00 1 1" for first, end, name in functions]
        sidecar.write_text(f"ccx-meta-map 2\nsha256 {hashlib.sha256(data).hexdigest()}\ntarget t\n"
                           "address-space vma\ntext-base 4096\nmanifest 00\n" + "\n".join(rows) + "\n")

    @staticmethod
    def assertions(command):
        assert command[1] == "build" and command[3] == "-O1" and command[4].startswith("--meta-map="), command


class LayoutTest(unittest.TestCase):
    def build(self, compiler, count=8):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with mock.patch.object(performance_build, "run_logged", compiler):
            return build_layouts(Path("ccx"), ROOT, ROOT, "aarch64-macos-lp64", 7, count, Path(folder.name))

    def test_colliding_layouts_are_rebuilt_with_another_pad(self):
        compiler = FakeCompiler(slots=11)
        images = self.build(compiler)
        self.assertEqual([image["layout"] for image in images], list(range(8)))
        self.assertEqual(len({image["entry"] for image in images}), 8)
        self.assertGreater(max(image["attempt"] for image in images), 0)
        self.assertEqual(compiler.builds, 8 + sum(image["attempt"] for image in images))
        self.assertEqual(images[0]["shift"], 0)

    def test_layouts_that_never_separate_are_refused(self):
        with self.assertRaisesRegex(BuildError, "layout padding did not move the program"):
            self.build(FakeCompiler(slots=3))

    def test_workload_modules_carry_their_own_pad(self):
        images = self.build(FakeCompiler(slots=101), count=3)
        self.assertEqual(images[0]["module_shift"]["benchmarks/integer.ccx"], 0)
        for image in images[1:]:
            shifts = image["module_shift"]
            self.assertEqual(set(shifts), {"benchmarks/integer.ccx", "benchmarks/integer_macos.ccx",
                                           "benchmarks/integer_variants.ccx", "benchmarks/trap_paths.ccx",
                                           "benchmarks/integer_managed.ccx", "benchmarks/struct_copy.ccx",
                                           "tests/language/macho_hot_loop.ccx"})
            self.assertEqual(len(set(shifts.values())), 1)
            self.assertGreater(shifts["benchmarks/integer.ccx"], 8)

    def test_a_pad_that_does_not_lead_its_module_is_refused(self):
        with self.assertRaisesRegex(BuildError, "did not precede"):
            self.build(FakeCompiler(slots=101, pad_last=True), count=2)


class ManifestTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.tool, self.compiler, self.empty = base / "tool", base / "compiler", base / "empty"
        for root, paths in ((self.tool, ("benchmarks/integer.ccx", "benchmarks/integer/kernel part.ccx",
                                         "tests/language/macho_hot_loop.ccx", "tests/language/macho_hot_loop/kernel.ccx")),
                            (self.compiler, ("runtime/heap_abi.ccx", "src/location.ccx", "src/location/path.ccx",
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
        self.assertIn(f"module-part ccx.location {compiler}/src/location/path.ccx", lines)
        self.assertIn(f"module-part benchmarks.integer {tool}/benchmarks/integer/kernel part.ccx", lines)
        self.assertIn(f"module-part tests.macho_hot_loop {tool}/tests/language/macho_hot_loop/kernel.ccx", lines)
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
        for path in ("runtime/heap_abi.ccx", "src/location.ccx", "src/location/path.ccx"):
            (source_root / path).parent.mkdir(parents=True, exist_ok=True)
            (source_root / path).write_text("")
        lines = program_manifest(self.source, source_root, self.compiler, "aarch64-macos-lp64").splitlines()
        self.assertEqual(lines[0], f"target {self.compiler}/targets/aarch64-macos-lp64.target")
        self.assertIn(f"module runtime.heap_abi {source_root}/runtime/heap_abi.ccx", lines)
        self.assertIn(f"module benchmarks.integer {source_root}/benchmarks/integer.ccx", lines)
        self.assertIn(f"module-part ccx.location {source_root}/src/location/path.ccx", lines)

    def test_padding_copies_parts_without_another_padding_function(self):
        root = self.source.parent / "padded"
        for name, module in (("benchmarks/integer.ccx", "benchmarks.integer"),
                             ("tests/language/macho_hot_loop.ccx", "tests.macho_hot_loop")):
            (self.tool / name).write_text(f"module {module};\n")
        part = "benchmarks/integer/kernel part.ccx"
        contents = b"module benchmarks.integer;\nint kernel(void) { return 42; }\n"
        (self.tool / part).write_bytes(contents)
        paths = workload_tree(self.source, self.tool, root, [5])
        self.assertEqual(paths, ["benchmarks/integer.ccx", "tests/language/macho_hot_loop.ccx"])
        self.assertEqual((root / part).read_bytes(), contents)
        self.assertIn("AAA_pad_0", (root / paths[0]).read_text())
        self.assertIn(f"module-part benchmarks.integer {root}/{part}",
                      bench_manifest(self.source, root, self.compiler, "aarch64-macos-lp64", None))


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


class FrozenPatchTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.cache = self.repo / "build" / "performance"
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        (self.repo / "program.ccx").write_text("old\n")
        subprocess.run(["git", "add", "program.ccx"], cwd=self.repo, check=True)
        self.tree = subprocess.check_output(["git", "write-tree"], cwd=self.repo, text=True).strip()
        root = mock.patch.object(performance_build, "ROOT", self.repo)
        root.start()
        self.addCleanup(root.stop)

    def patch(self, old, new):
        return (f"--- a/program.ccx\n+++ b/program.ccx\n@@ -1 +1 @@\n-{old}\n+{new}\n").encode()

    def migrated(self, patch):
        digest = hashlib.sha256(patch).hexdigest()
        return performance_build.migrated_frozen_source(self.tree, patch, digest, self.cache)

    def test_patch_applies_to_an_archive_inside_the_checkout_and_content_keys_the_cache(self):
        original = export_tree(self.tree, self.cache)
        (original / "host-build-output").touch()
        first_patch = self.patch("old", "first")
        first = self.migrated(first_patch)
        self.assertEqual((first / "program.ccx").read_text(), "first\n")
        self.assertEqual(first, self.migrated(first_patch))
        self.assertFalse((first / "host-build-output").exists())
        second = self.migrated(self.patch("old", "second"))
        self.assertNotEqual(first, second)
        self.assertEqual((first / "program.ccx").read_text(), "first\n")
        self.assertEqual((second / "program.ccx").read_text(), "second\n")
        self.assertEqual((original / "program.ccx").read_text(), "old\n")

    def test_rejected_patch_leaves_no_cached_tree(self):
        broken = self.patch("wrong context", "new")
        with self.assertRaisesRegex(BuildError, r"Update benchmarks/frozen-source\.patch"):
            self.migrated(broken)
        self.assertEqual(list((self.cache / "frozen-sources" / self.tree).iterdir()), [])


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

    def test_program_reads_parts_from_the_same_tree_as_their_module(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            source, compiler = work / "source", work / "compiler"
            source.mkdir()
            compiler.mkdir()
            (compiler / "targets").symlink_to(ROOT / "targets", target_is_directory=True)
            (source / "main.ccx").write_text("module tests.parts;\nint answer(void);\nint main(void) { return answer(); }\n")
            for root, answer in ((source, 42), (compiler, 91)):
                (root / "part one.ccx").write_text(f"module tests.parts;\nint answer(void) {{ return {answer}; }}\n")
            manifest = source / "original.build"
            manifest.write_text(f"target targets/{native_target()}.target\n"
                                "module tests.parts main.ccx\nmodule-part tests.parts part one.ccx\nentry tests.parts\n")
            rebuilt = work / "rewritten.build"
            rebuilt.write_text(program_manifest(manifest, source, compiler, native_target()))
            program = work / "program"
            subprocess.run([ROOT / "ccx", "build", rebuilt, "-o", program], cwd=compiler, check=True)
            self.assertEqual(subprocess.run([program]).returncode, 42)

    def test_program_text_is_the_compiler_size(self):
        with tempfile.TemporaryDirectory() as folder:
            size = program_text_bytes(ROOT / "ccx", ROOT, ROOT, native_target(), Path(folder))
            self.assertGreater(size, 500_000)


if __name__ == "__main__":
    unittest.main()
