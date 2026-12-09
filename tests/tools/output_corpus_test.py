#!/usr/bin/env python3
"""Unit tests for tools/output_corpus.py."""

import io
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import output_corpus  # noqa: E402
from output_corpus import (COMPILERS, MANIFEST, STAGE, TARGETS, aggregate, compare, compiler_entry,  # noqa: E402
                           entries, generate, job, read_manifest, run_entry)

# Writes its first argument to the output and names the output on standard error. An input named
# tests/fail.c makes it fail without output, tests/crash.c ends it by SIGTERM and tests/usage.c makes
# it exit with status 2.
FAKE_COMPILER = """#!/bin/sh
for output do :; done
case " $* " in
    *" tests/fail.c "*) echo "tests/fail.c:1:1: rejected" >&2; exit 1 ;;
    *" tests/crash.c "*) kill -TERM $$ ;;
    *" tests/usage.c "*) exit 2 ;;
esac
printf '%s\\n' "$1" > "$output"
echo "wrote $output" >&2
"""


class EntriesTest(unittest.TestCase):
    def test_covers_every_source_target_and_bootstrap_compiler(self):
        listed = entries()
        names = [name for name, _ in listed]
        self.assertEqual(len(names), len(set(names)))
        sources = sorted(path.relative_to(ROOT).as_posix() for path in output_corpus.single_modules(ROOT))
        self.assertIn("tests/language/arrays.ccx", sources)
        self.assertIn("tests/language/members.ccx", sources)
        self.assertIn("tests/interop/elf/elf_abi.ccx", sources)
        self.assertIn("tests/coverage/native_coverage.ccx", sources)
        for target in TARGETS:
            for source in sources:
                self.assertIn(f"{target}/{source}.o", names)
                self.assertIn(f"{target}/{source}.ir", names)
            self.assertIn(f"{target}/tests/modules/build.ccx.o", names)
        self.assertIn("x86-64-windows-llp64/tests/language/compile.ccx.O1.exe", names)
        self.assertIn("wasm32-none/tests/language/compile.ccx.O1.obj", names)
        # Executable modules and images of the freestanding targets, and the C projection.
        for name in ("wasm32-none/tests/wasm/core.ccx.wasm", "wasm32-none/tests/wasm/module.build.wasm",
                     "riscv64-none-lp64/tests/virt/boot.build.elf", "host-c/tests/modules/bytes_host.ccx.c"):
            self.assertIn(name, names)
        for _, arguments in output_corpus.FREESTANDING:
            self.assertTrue((ROOT / arguments[-1] if arguments[0] != "build" else ROOT / arguments[1]).is_file())
        for source in (*ROOT.glob("tests/ir/*.ir"), *ROOT.glob("tests/interop/*/*.ir")):
            self.assertIn(f"ir/{source.relative_to(ROOT).as_posix()}.o", names)
        self.assertIn("ir/tests/ir/rv64.ir.o", names)
        self.assertIn("ir/tests/interop/coff/coff_bss.ir.o", names)
        commands = dict(listed)
        self.assertEqual(commands[compiler_entry("aarch64-macos-lp64")],
                         ["build", "bootstrap-macos.ccx", "--target-file=targets/aarch64-macos-lp64.target"])
        self.assertEqual({target for target, _ in COMPILERS},
                         {"riscv64-linux-lp64", "aarch64-linux-lp64", "x86-64-linux-lp64",
                          "aarch64-macos-lp64", "x86-64-macos-lp64"})
        for _, arguments in listed:
            self.assertFalse(any(Path(argument).is_absolute() for argument in arguments))
            self.assertFalse(any(argument.endswith(".c") for argument in arguments), arguments)

    def test_keeps_wasm_entry_only_for_standalone_module_fixtures(self):
        commands = dict(entries())
        for suffix in (".ir", ".o", ".O1.obj"):
            self.assertIn("--wasm-export=main=tests.members::main",
                          commands[f"wasm32-none/tests/language/members.ccx{suffix}"])
        for name in ("riscv64-linux-lp64/tests/language/members.ccx.o",
                     "wasm32-none/tests/interop/coff/coff_abi.ccx.o", "wasm32-none/tests/interop/macho/macho_abi.ccx.o"):
            self.assertFalse(any(arg.startswith("--wasm-export=") for arg in commands[name]), name)
        # These fixtures need their manifests.
        self.assertNotIn("wasm32-none/tests/unit/unit.ccx.o", commands)
        self.assertNotIn("wasm32-none/tests/coverage/native_coverage_test.ccx.o", commands)


class GenerateTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name)
        self.compiler = self.work / "fake-ccx"
        self.compiler.write_text(FAKE_COMPILER)
        self.compiler.chmod(0o755)

    def test_records_output_diagnostic_and_status(self):
        corpus = self.work / "corpus"
        (corpus / "out").mkdir(parents=True)
        line = run_entry(self.compiler, corpus, "a/b.o", ["--emit=obj", "tests/language/compile.ccx"])
        produced, diagnostic, status, name = line.split()
        self.assertEqual((status, name), ("0", "a/b.o"))
        self.assertEqual(produced, output_corpus.digest(b"--emit=obj\n"))
        self.assertEqual((corpus / "out/a/b.o.stderr").read_text(), "wrote $CORPUS/out/a/b.o\n")
        self.assertEqual(diagnostic, output_corpus.digest(b"wrote $CORPUS/out/a/b.o\n"))
        line = run_entry(self.compiler, corpus, "c.o", ["tests/fail.c"])
        self.assertEqual(line.split()[0::2], ["-", "1"])
        self.assertEqual(run_entry(self.compiler, corpus, "d.o", ["tests/crash.c"]).split()[2], "signal-15")
        self.assertEqual(run_entry(self.compiler, corpus, "e.o", ["tests/usage.c"]).split()[2], "2")

    def use_entries(self, listed):
        original = output_corpus.entries
        output_corpus.entries = lambda: listed
        self.addCleanup(setattr, output_corpus, "entries", original)

    def test_rejects_signals_and_other_statuses_even_when_compilers_agree(self):
        for source in ("tests/crash.c", "tests/usage.c"):
            with self.subTest(source=source):
                self.use_entries([("x.o", ["tests/language/compile.ccx"]), ("y.o", [source])])
                out = io.StringIO()
                directory = self.work / Path(source).stem
                self.assertFalse(job(self.compiler, self.compiler, "x86-64-linux-lp64", directory, out))
                self.assertFalse((directory / "upload").exists())
                self.assertIn(" failed: ", out.getvalue())
                self.assertIn(" y.o\n", out.getvalue())
                # Equal manifests of two crashed runs still fail the comparison.
                out = io.StringIO()
                self.assertFalse(compare(directory / "host", directory / "stage3", out))
                self.assertIn("abnormal end: ", out.getvalue())

    def test_directories_with_equal_outputs_compare_equal(self):
        listed = [("x.o", ["tests/language/compile.ccx"]), ("y.o", ["tests/fail.c"])]
        original = output_corpus.entries
        output_corpus.entries = lambda: listed
        self.addCleanup(setattr, output_corpus, "entries", original)
        generate(self.compiler, self.work / "first", jobs=2)
        generate(self.compiler, self.work / "second")
        self.assertEqual(list(read_manifest(self.work / "first" / MANIFEST)), ["x.o", "y.o"])
        out = io.StringIO()
        self.assertTrue(compare(self.work / "first", self.work / "second", out))
        self.assertEqual(out.getvalue(), "")
        with self.assertRaises(SystemExit):
            generate(self.compiler, self.work / "first")

        manifest = self.work / "second" / MANIFEST
        manifest.write_text(manifest.read_text().replace(" 1 y.o", " 2 y.o"))
        self.assertFalse(compare(self.work / "first", self.work / "second", out))
        self.assertIn("1 y.o\n", out.getvalue())
        self.assertIn("2 y.o\n", out.getvalue())
        self.assertIn("tests/fail.c:1:1: rejected", out.getvalue())
        self.assertIn("1 corpus entries differ", out.getvalue())

    def test_job_uploads_the_corpus_and_stage_digest_of_matching_compilers(self):
        original = output_corpus.entries
        output_corpus.entries = lambda: [("x.o", ["tests/language/compile.ccx"])]
        self.addCleanup(setattr, output_corpus, "entries", original)
        out = io.StringIO()
        self.assertTrue(job(self.compiler, self.compiler, "x86-64-linux-lp64", self.work / "job", out))
        upload = self.work / "job" / "upload"
        self.assertEqual((upload / MANIFEST).read_text(), (self.work / "job/host" / MANIFEST).read_text())
        stage = output_corpus.digest(self.compiler.read_bytes())
        self.assertEqual((upload / STAGE).read_text(), f"x86-64-linux-lp64 {stage}\n")

        other = self.work / "other-ccx"
        other.write_text(FAKE_COMPILER.replace("\"$1\"", "\"$1 changed\""))
        other.chmod(0o755)
        self.assertFalse(job(self.compiler, other, "x86-64-linux-lp64", self.work / "differs", out))
        self.assertFalse((self.work / "differs" / "upload").exists())
        self.assertIn("1 corpus entries differ", out.getvalue())


class AggregateTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name)
        self.manifest = f"{'1' * 64} - 0 a.o\n{'2' * 64} - 0 {compiler_entry('x86-64-linux-lp64')}\n"

    def job(self, name, manifest=None, stage="2" * 64):
        directory = self.work / name
        directory.mkdir()
        (directory / MANIFEST).write_text(self.manifest if manifest is None else manifest)
        if stage is not None:
            (directory / STAGE).write_text(f"x86-64-linux-lp64 {stage}\n")

    def check(self, *ids):
        out = io.StringIO()
        return aggregate(self.work, list(ids), out), out.getvalue()

    def test_accepts_equal_corpora_and_stages(self):
        self.job("first")
        self.job("second")
        self.assertEqual(self.check("first", "second"), (True, "2 jobs produced the same 2 corpus entries\n"))

    def test_rejects_a_missing_job(self):
        self.job("first")
        passed, output = self.check("first", "second")
        self.assertFalse(passed)
        self.assertIn("second: no corpus or stage digest", output)

    def test_rejects_a_missing_stage_digest(self):
        self.job("first", stage=None)
        passed, output = self.check("first")
        self.assertFalse(passed)
        self.assertIn("first: no corpus or stage digest", output)

    def test_rejects_a_stage_that_differs_from_the_corpus_compiler(self):
        self.job("first", stage="3" * 64)
        passed, output = self.check("first")
        self.assertFalse(passed)
        self.assertIn(f"first: Stage 3 {'3' * 64} differs from the corpus compiler for x86-64-linux-lp64", output)

    def test_rejects_different_corpora(self):
        self.job("first")
        self.job("second", manifest=self.manifest.replace("1" * 64, "4" * 64))
        passed, output = self.check("first", "second")
        self.assertFalse(passed)
        self.assertIn("first and second differ:", output)

    def test_rejects_a_command_that_ended_abnormally(self):
        self.manifest += f"- - signal-11 b.o\n"
        self.job("first")
        self.job("second")
        passed, output = self.check("first", "second")
        self.assertFalse(passed)
        self.assertIn("first: abnormal end: - - signal-11 b.o", output)
        self.assertIn("second: abnormal end: - - signal-11 b.o", output)

    def test_rejects_an_unexpected_corpus(self):
        self.job("first")
        self.job("extra")
        passed, output = self.check("first")
        self.assertFalse(passed)
        self.assertIn("extra: unexpected corpus", output)


if __name__ == "__main__":
    unittest.main()
