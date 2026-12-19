#!/usr/bin/env python3
"""Check the performance gate's orchestration with a fake workspace and fake timings: the round
plan, the C reference, confirmation, checksums, short kernels, interrupts, records and the
historical, compile time and size verdicts."""

from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import random
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from performance_build import BuildError, FROZEN_REVISION
from performance_gate import GATE_CASES, Workspace, main, measure_units, plan_round
from performance_records import validate_record
from performance_verdict import COMPILE_ROUNDS, LAYOUTS, ROUNDS


def object_id(text):
    return hashlib.sha1(text.encode()).hexdigest()


class FakeMachine:
    """CPU ticks that advance by IDLE percent idle on each read; BUSY lists the reads that see a busy host."""

    def __init__(self, busy=()):
        self.ticks = [0, 0, 0, 0]
        self.reads = 0
        self.busy = set(busy)

    def cpu(self):
        self.reads += 1
        idle = 5 if self.reads in self.busy else 90
        self.ticks = [self.ticks[0] + 100 - idle, self.ticks[1], self.ticks[2] + idle, self.ticks[3]]
        return list(self.ticks)

    def memory(self):
        return {"Swapins": 0, "Swapouts": 0, "Pageouts": 0}


class FakeWorkspace:
    """Builds nothing: each compiler is a name, each layout a small file named after its side."""

    def __init__(self, directory):
        self.root = directory / "repo"
        self.cache = directory / "cache"
        self.target = "aarch64-macos-lp64"
        self.min_sample_ms = 0
        self.short_sample_ms = 7
        self.load_window_ms = 0
        self.same = False
        self.seeds = Counter()
        self.text = {"base": 1_000_000, "candidate": 1_000_000}
        self.compile = {"base": 100_000_000, "candidate": 100_000_000, "frozen": 100_000_000}
        self.best = {}
        self.broken = None
        self.seed = 0
        self.compile_spike = 0

    def new_seed(self):
        self.seed += 1
        return self.seed

    def machine(self):
        return FakeMachine()

    def revision(self, rev):
        return object_id("commit " + rev)

    def measured(self, rev):
        return object_id("tree " + rev)

    def content(self):
        return "content"

    def branch(self):
        return "perf/test"

    def side(self, rev):
        return {"HEAD": "base", "content": "candidate", FROZEN_REVISION: "frozen"}.get(rev, rev)

    def compiler(self, rev):
        if self.broken == rev:
            raise BuildError(f"{rev}: make ccx failed, see build.log")
        side = self.side(rev)
        return Path(f"/compilers/{side}/ccx"), Path(f"/trees/{side}")

    def layouts(self, compiler, compiler_root, seed, directory):
        side = compiler.parent.name
        self.seeds[(side, seed)] += 1
        directory.mkdir(parents=True, exist_ok=True)
        images = []
        for layout in range(LAYOUTS):
            image = directory / f"{side}-layout-{layout}"
            content = f"{'same' if self.same and side in ('base', 'candidate') else side} {seed} {layout}"
            image.write_text(content)
            images.append({"layout": layout, "image": image, "entry": 0x4000 + 4 * layout, "shift": 4 * layout,
                           "sha256": hashlib.sha256(content.encode()).hexdigest()})
        return images

    def text_bytes(self, compiler, compiler_root, source_root, directory):
        return self.text[compiler.parent.name]

    def reference(self, compiler, compiler_root, directory):
        if self.broken == "reference":
            raise ValueError("C compiler not found: clang")
        directory.mkdir(parents=True, exist_ok=True)
        image = directory / "reference-c"
        image.write_text("c")
        return image

    def compile_ns(self, compiler, compiler_root, source_root, level, directory):
        side = compiler.parent.name
        spike = 0
        if side == "candidate" and self.compile_spike:
            self.compile_spike -= 1
            spike = .03
        # Without jitter a compile verdict depends only on the configured times, never on the seed.
        return self.compile[side] * (1 + spike)

    def history(self, cases):
        return {case: self.best.get(case, "HEAD") for case in cases}


class Timing:
    """Fake measurement: SLOWER maps (side, case) to a relative change of the thread CPU time."""

    def __init__(self, slower=None, checksum=None, kernel=10_000_000, interrupt_after=None, stalled=(), noise=.0005):
        self.noise = noise
        self.stalled = set(stalled)
        self.slower = slower or {}
        self.checksum = checksum or {}
        self.kernel = kernel
        self.interrupt_after = interrupt_after
        self.calls = []
        self.sample_ms = []

    def __call__(self, command, machine, args, metrics):
        image, case = Path(command[0]), command[1]
        side = "reference" if image.name == "reference-c" else image.name.split("-layout-")[0]
        self.calls.append((side, case))
        self.sample_ms.append((case, args.min_sample_ms))
        if self.interrupt_after is not None and len(self.calls) > self.interrupt_after:
            raise KeyboardInterrupt
        jitter = random.uniform(-self.noise, self.noise)
        kernel = self.kernel.get(case, 10_000_000) if isinstance(self.kernel, dict) else self.kernel
        ns = round(kernel * (1 + self.slower.get((side, case), 0) + jitter))
        checksum = self.checksum.get((side, case), 42)
        wall = 2 * ns if (side, case) in self.stalled else ns + 2000
        run = {"checksum": checksum, "thread_cpu_ns": ns, "cpu_ns": ns + 1000, "wall_ns": wall, "max_rss": 1}
        return {"checksum": checksum, "thread_cpu_ns": ns, "cpu_ns": ns + 1000, "wall_ns": wall, "max_rss": 1,
                "idle": .9, "cpu_ticks": [0, 0, 90, 10], "runs": [run]}


class WorkspaceTest(unittest.TestCase):
    """Build failures name the revision that failed, not only its measured tree or compiler path."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.workspace = Workspace()
        self.workspace.cache = self.folder / "cache"

    def test_compiler_build_failure_names_the_revision(self):
        with mock.patch("performance_build.export_tree", return_value=self.folder), \
                mock.patch("performance_build.run_logged", side_effect=BuildError("failed")) as run:
            with self.assertRaises(BuildError):
                self.workspace.compiler("HEAD")
        self.assertTrue(run.call_args.args[4].startswith("HEAD "))

    def test_layout_build_failure_names_the_revision(self):
        compiler = self.folder / "compilers" / "tree" / "ccx-self"
        self.workspace.names[compiler] = "HEAD (0123456789ab)"
        with mock.patch("performance_build.build_layouts", side_effect=BuildError("layout 3 failed")):
            with self.assertRaises(BuildError) as raised:
                self.workspace.layouts(compiler, self.folder, 1, self.folder / "layouts")
        self.assertEqual(str(raised.exception), "HEAD (0123456789ab): layout 3 failed")


class WindowTest(unittest.TestCase):
    """Host load is checked over windows of units; each sample is checked for time off the CPU."""

    def run_units(self, machine, timing, rounds=4):
        with tempfile.TemporaryDirectory() as folder:
            images = {label: [Path(folder) / f"{label}-layout-0"] for label in ("base", "candidate")}
            args = SimpleNamespace(min_sample_ms=0, repetitions=1, thread_cpu=True, timeout=None, load_window_ms=0)
            results = measure_units([(("main", "vm", 0), ("base", "candidate"))], images, rounds, random.Random(1),
                                    timing, machine, args)
        return results[("main", "vm", 0)]

    def test_busy_window_excludes_only_its_pairs(self):
        # Read 1 opens the first window; read N + 1 closes window N, so read 3 closes the second.
        pairs = self.run_units(FakeMachine(busy={3}), Timing())
        self.assertEqual([bool(pair["excluded"]) for pair in pairs], [False, True, False, False])
        self.assertIn("CPU availability", pairs[1]["excluded"])

    def test_sample_off_the_cpu_is_excluded(self):
        pairs = self.run_units(FakeMachine(), Timing(stalled={("candidate", "vm")}))
        self.assertTrue(all("time off the CPU" in pair["excluded"] for pair in pairs))


class GateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = FakeWorkspace(Path(folder.name))
        random.seed(1)

    def run_gate(self, timing, *argv):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = main(list(argv), measure=timing, workspace=self.workspace)
        reports = sorted(self.workspace.cache.glob("run-*/report.json"))
        report = json.loads(reports[-1].read_text()) if reports else None
        return code, report

    def records(self):
        return sorted((self.workspace.root / "performance" / "records").glob("*.json"))

    def test_each_unit_runs_once_per_round_in_both_orders(self):
        units = [(("main", "vm", layout), ("base", "candidate")) for layout in range(LAYOUTS)]
        seen, orders = Counter(), set()
        for number in range(ROUNDS):
            for unit, order in plan_round(units, random.Random(number)):
                seen[unit] += 1
                orders.add(order)
        self.assertEqual(set(seen.values()), {ROUNDS})
        self.assertEqual(len(seen), LAYOUTS)
        for seed in range(20):
            orders.update(order for _, order in plan_round(units, random.Random(seed)))
        self.assertEqual(orders, {("base", "candidate"), ("candidate", "base")})

    def test_reference_runs_only_in_the_default_layout(self):
        timing = Timing()
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual(code, 3)
        self.assertEqual(sum(side == "reference" for side, _ in timing.calls), ROUNDS * 2)
        self.assertEqual(sum(side == "control" for side, _ in timing.calls), ROUNDS * LAYOUTS)

    def test_confirmation_reruns_only_flagged_cases_with_new_layouts(self):
        timing = Timing(slower={("candidate", "vm"): .03})
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        calls = Counter(case for side, case in timing.calls if side == "candidate")
        self.assertEqual(calls["sort"], 1 + ROUNDS * LAYOUTS)
        self.assertEqual(calls["vm"], 1 + 2 * ROUNDS * LAYOUTS)
        self.assertEqual(len([key for key in self.workspace.seeds if key[0] == "candidate"]), 2)
        vm = next(case for case in report["cases"] if case["name"] == "vm")
        self.assertEqual(vm["status"], "slower")
        self.assertEqual(vm["first"]["status"], "slower")

    def test_flagged_control_voids_the_run(self):
        timing = Timing(slower={("control", "fib"): .03})
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertEqual(report["control"]["status"], "slower")
        self.assertEqual(Counter(side for side, _ in timing.calls)["control"], ROUNDS * LAYOUTS)

    def test_noisy_host_is_unreliable(self):
        # 4% noise hides a 2% slowdown of vm; the gate must not call that run neutral.
        timing = Timing(slower={("candidate", "vm"): .02}, noise=.04)
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertEqual(report["control"]["reason"], "too noisy")

    def test_checksum_mismatch_fails_without_a_record(self):
        code, report = self.run_gate(Timing(checksum={("candidate", "vm"): 43}))
        self.assertEqual((code, report["verdict"]), (1, "failed"))
        self.assertIn("checksum", report["error"])
        self.assertEqual(self.records(), [])

    def test_short_kernel_is_unreliable(self):
        code, report = self.run_gate(Timing(kernel=500_000), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertEqual(report["cases"][0]["reason"], "kernel below 1 ms")

    def test_interrupt_writes_no_record(self):
        code, report = self.run_gate(Timing(interrupt_after=20))
        self.assertEqual(code, 130)
        self.assertTrue(report["interrupted"])
        self.assertEqual(self.records(), [])
        # The 21st sample is interrupted, so the report keeps the ten complete warmup pairs.
        self.assertEqual(len(report["samples"]["warmup"]), 10)

    def test_report_keeps_every_sample(self):
        code, report = self.run_gate(Timing(stalled={("candidate", "sort")}), "--case", "vm", "--case", "sort")
        self.assertEqual(code, 2)
        main_pairs = report["samples"]["main"]
        self.assertEqual(len(main_pairs), ROUNDS * 3 * LAYOUTS)
        sort = [pair for pair in main_pairs if pair["unit"][1] == "sort"]
        self.assertEqual(len(sort), ROUNDS * LAYOUTS)
        self.assertTrue(all("time off the CPU" in pair["excluded"] for pair in sort))
        self.assertLessEqual({"base", "candidate"}, set(sort[0]["samples"]))
        self.assertIn("window_idle", sort[0])
        self.assertEqual(len(report["samples"]["warmup"]), 2)
        self.assertNotIn("samples", json.loads(self.records()[0].read_text()) if self.records() else {})

    def test_earlier_attempts_are_listed_in_the_record(self):
        # A run of another change is not an attempt of this one.
        self.workspace.text["other"], self.workspace.compile["other"] = 1_000_000, 100_000_000
        self.assertEqual(self.run_gate(Timing(), "--base", "other", "--case", "vm")[0], 3)
        _, first = self.run_gate(Timing(slower={("candidate", "vm"): .03}))
        code, report = self.run_gate(Timing())
        self.assertEqual(code, 3)
        [attempt] = report["attempts"]
        self.assertEqual((attempt["verdict"], attempt["record"]), ("slower", first["record"]))
        record = json.loads((self.workspace.root / report["record"]).read_text())
        self.assertEqual(record["attempts"], report["attempts"])

    def test_explicit_candidate_writes_no_record(self):
        code, report = self.run_gate(Timing(), "--base", "HEAD", "--candidate", "content")
        self.assertEqual(code, 3)
        self.assertTrue(report["history"]["skipped"])
        self.assertEqual(self.records(), [])

    def test_unbuildable_revision_is_unreliable(self):
        self.workspace.broken = "HEAD"
        code, report = self.run_gate(Timing())
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertIn("HEAD: make ccx failed", report["error"])
        self.assertEqual(self.records(), [])

    def test_missing_c_compiler_is_unreliable(self):
        self.workspace.broken = "reference"
        code, report = self.run_gate(Timing())
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertIn("C compiler not found", report["error"])
        self.assertEqual(self.records(), [])

    def test_full_run_writes_a_valid_record(self):
        code, report = self.run_gate(Timing())
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        [path] = self.records()
        record = json.loads(path.read_text())
        self.assertEqual(validate_record(record), [])
        self.assertEqual([case["name"] for case in record["cases"]], [name for name, _ in GATE_CASES])
        self.assertEqual(record["base"]["tree"], self.workspace.measured("HEAD"))
        self.assertEqual(record["candidate"]["tree"], self.workspace.measured("content"))
        self.assertEqual(record["branch"], "perf/test")
        self.assertFalse(record["history"]["skipped"])
        self.assertEqual(len(record["cases"][0]["layouts"]), LAYOUTS)
        self.assertEqual(len(record["cases"][0]["layouts"][0]["pairs"]), ROUNDS)
        self.assertEqual([level["level"] for level in record["compile"]], ["O0", "O1"])
        self.assertTrue(path.name.endswith(self.workspace.measured("content")[:12] + ".json"))
        self.assertRegex(record["tool"]["workloads"], "^[0-9a-f]{64}$")
        self.assertIn("model", record["host"])
        layouts = record["layouts"]
        self.assertLessEqual({"base", "candidate"}, set(layouts))
        self.assertEqual([entry["shift"] for entry in layouts["base"]], [4 * layout for layout in range(LAYOUTS)])
        self.assertNotIn("image", layouts["base"][0])

    def test_skipped_history_is_recorded(self):
        code, report = self.run_gate(Timing(), "--skip-history")
        [path] = self.records()
        self.assertTrue(json.loads(path.read_text())["history"]["skipped"])

    def test_slower_than_the_historical_best_fails(self):
        self.workspace.best = {"vm": "best"}
        timing = Timing(slower={("best", "vm"): -.03})
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        [comparison] = report["history"]["comparisons"]
        self.assertEqual(comparison["revision"], self.workspace.revision("best"))
        self.assertEqual([case["name"] for case in comparison["cases"]], ["vm"])
        self.assertEqual(report["cases"][0]["status"], "neutral")

    def test_retest_of_a_case_keeps_its_unflagged_historical_comparison(self):
        # The candidate is slower than its base but as fast as the historical best, so only the
        # case itself is retested.
        self.workspace.best = {"vm": "best"}
        timing = Timing(slower={("candidate", "vm"): .03, ("best", "vm"): .03})
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        [comparison] = report["history"]["comparisons"]
        self.assertEqual(comparison["cases"][0]["status"], "neutral")
        self.assertNotIn("first", comparison["cases"][0])
        self.assertEqual(Counter(case for side, case in timing.calls if side == "best")["vm"], ROUNDS * LAYOUTS)

    def test_short_kernels_take_longer_samples(self):
        timing = Timing(kernel={"hashmap": 9_000_000, "vm": 11_000_000})
        code, report = self.run_gate(timing, "--case", "hashmap", "--case", "vm")
        self.assertEqual(code, 3)
        warmup, timed = timing.sample_ms[:4], [(case, ms) for case, ms in timing.sample_ms[4:] if case != "fib"]
        self.assertEqual(sorted(warmup), [("hashmap", 0), ("hashmap", 0), ("vm", 0), ("vm", 0)])
        self.assertEqual({ms for case, ms in timed if case == "hashmap"}, {7})
        self.assertEqual({ms for case, ms in timed if case == "vm"}, {0})
        self.assertEqual(report["settings"]["sample_ms"], {"hashmap": 7, "vm": 0})

    def test_identical_images_skip_the_cases(self):
        self.workspace.same = True
        timing = Timing()
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual(timing.calls, [])
        self.assertEqual({case["reason"] for case in report["cases"]}, {"identical images"})
        self.assertTrue(report["settings"]["identical_images"])
        self.assertEqual([level["level"] for level in report["compile"]], ["O0", "O1"])

    def test_measure_identical_measures_anyway(self):
        self.workspace.same = True
        timing = Timing()
        code, report = self.run_gate(timing, "--case", "vm", "--measure-identical")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual(Counter(side for side, _ in timing.calls)["candidate"], 1 + ROUNDS * LAYOUTS)

    def test_identical_images_still_compare_history(self):
        self.workspace.same = True
        self.workspace.best = {"vm": "best"}
        timing = Timing(slower={("best", "vm"): -.03})
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        sides = Counter(side for side, _ in timing.calls)
        self.assertEqual(sides["base"], 0)
        self.assertEqual(sides["best"], 1 + 2 * ROUNDS * LAYOUTS)
        self.assertEqual(report["cases"][0]["reason"], "identical images")

    def test_compile_slowdown_fails(self):
        self.workspace.compile["candidate"] = 103_000_000
        code, report = self.run_gate(Timing(), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (4, "compile_slower"))

    def test_unconfirmed_compile_slowdown_passes(self):
        self.workspace.compile_spike = 2 * COMPILE_ROUNDS
        code, report = self.run_gate(Timing(), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual([level["first"]["status"] for level in report["compile"]], ["slower", "slower"])
        self.assertEqual({level["reason"] for level in report["compile"]}, {"not confirmed"})

    def test_size_reduction_without_speed_change(self):
        self.workspace.text["candidate"] = 995_000
        self.assertEqual(self.run_gate(Timing(), "--case", "vm")[0], 11)
        self.workspace.text["candidate"] = 985_000
        self.assertEqual(self.run_gate(Timing(), "--case", "vm")[0], 10)

    def test_gain_is_faster(self):
        code, report = self.run_gate(Timing(slower={("candidate", "vm"): -.03}), "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (0, "faster"))

    def test_unknown_case_is_refused(self):
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            main(["--case", "nope"], measure=Timing(), workspace=self.workspace)


if __name__ == "__main__":
    unittest.main()
