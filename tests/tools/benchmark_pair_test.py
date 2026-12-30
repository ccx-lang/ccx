#!/usr/bin/env python3
"""Check paired benchmark measurement with fixed timing samples, and that the slowdown budget gate is gone."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from benchmark_pair import measure_pairs, measurement, run_workload, sample_order


class BenchmarkPairTest(unittest.TestCase):
    def test_budget_option_is_gone(self):
        # tools/performance_gate.py judges performance; these tools only measure.
        for tool, arguments in (("benchmark_pair.py", ["a", "b", "out", "--case", "fib=1", "--max-slowdown-percent", "5"]),
                                ("benchmark_pair.py", ["a", "b", "out", "--case", "fib=1", "--min-pairs", "7"]),
                                ("benchmark_loops.py", ["ccx", "out", "--performance-gate"])):
            with self.subTest(tool=tool, arguments=arguments):
                result = subprocess.run([sys.executable, str(ROOT / "tools" / tool), *arguments], cwd=ROOT,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("unrecognized arguments", result.stderr)

    def test_three_images_take_each_position(self):
        labels = ("before", "after", "reference")
        orders = [sample_order(labels, index) for index in range(1, 7)]
        self.assertEqual(len(set(orders)), 6)

    def measure(self, reference_checksum, reference_time=80, timeout_candidate=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = {label: root / label for label in ("before", "after", "reference")}
            for image in paths.values():
                image.write_bytes(b"benchmark fixture")
            args = SimpleNamespace(runner=None, min_idle=.3, max_idle_delta=.15, max_swapins=128,
                                   min_sample_ms=0, repetitions=1, runs=7, thread_cpu=True, output=root,
                                   case=[("faster", "10"), ("slower", "10")])
            machine = SimpleNamespace(memory=lambda: {"Swapins": 0, "Swapouts": 0})

            def time_case(command, *unused):
                variant, case = command[0].name, command[1]
                if timeout_candidate and variant == "after":
                    raise subprocess.TimeoutExpired(command, 1)
                cpu = {"before": 100, "after": 60 if case == "faster" else 120, "reference": reference_time}[variant]
                sample = {"checksum": reference_checksum if variant == "reference" else 42,
                          "thread_cpu_ns": cpu, "cpu_ns": cpu + 10, "wall_ns": cpu + 20}
                return sample | {"runs": [sample], "idle": .8}

            with patch("benchmark_pair.platform.system", return_value="Linux"), \
                 patch("benchmark_pair.LinuxLoad", return_value=machine), \
                 patch("benchmark_pair.measurement", side_effect=time_case), redirect_stdout(StringIO()):
                if timeout_candidate:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        measure_pairs(paths, args, {})
                    return json.loads((root / "report.json").read_text())
                if reference_checksum != 42:
                    with self.assertRaisesRegex(ValueError, "inconsistent checksum"):
                        measure_pairs(paths, args, {})
                    report = json.loads((root / "report.json").read_text())
                    self.assertIn("checksum mismatch", report["cases"][0]["pairs"][0]["excluded"])
                    return
                exit_code = measure_pairs(paths, args, {})
            return exit_code, json.loads((root / "report.json").read_text())

    def test_measure_pairs_only_reports(self):
        exit_code, report = self.measure(42)
        self.assertEqual(exit_code, 0)
        self.assertNotIn("gate", report)
        fast, slow = report["cases"]
        self.assertNotIn("gate", fast)
        self.assertNotIn("gate", slow)
        self.assertEqual(fast["summary"]["thread_cpu_ns"]["after"], 60)
        self.assertEqual(slow["summary"]["thread_cpu_ns"]["after_over_c"], 1.5)

    def test_reference_c_has_to_produce_the_same_checksum(self):
        self.measure(43)

    def test_reference_c_needs_positive_cpu_time(self):
        exit_code, report = self.measure(42, reference_time=0)
        self.assertEqual(exit_code, 0)
        summary = report["cases"][0]["summary"]["thread_cpu_ns"]
        self.assertEqual(summary["reference"], 0)
        self.assertNotIn("after_over_c", summary)

    def test_timeout_identifies_the_workload_and_variant(self):
        report = self.measure(42, timeout_candidate=True)
        case = report["cases"][0]
        self.assertEqual(case["name"], "faster")
        self.assertEqual(case["pairs"][0]["failure"]["variant"], "after")
        self.assertIn("timed out", case["pairs"][0]["failure"]["message"])

    @unittest.skipUnless(hasattr(os, "wait4"), "requires POSIX child CPU timing")
    def test_measurement_passes_the_environment_to_the_child(self):
        machine = SimpleNamespace(cpu=lambda: [0, 0, 90, 10])
        args = SimpleNamespace(min_sample_ms=0, repetitions=1, thread_cpu=False, timeout=2,
                               env={"CCX_BENCH_STACK_PAD": "x" * 80})
        command = [sys.executable, "-c", "import os; print(len(os.environ['CCX_BENCH_STACK_PAD']))"]
        self.assertEqual(measurement(command, machine, args, ("cpu_ns",))["checksum"], 80)

    @unittest.skipUnless(hasattr(os, "wait4"), "requires POSIX child CPU timing")
    def test_hung_workload_hits_the_deadline(self):
        command = [sys.executable, "-c", "import time; time.sleep(10)"]
        with self.assertRaises(subprocess.TimeoutExpired):
            run_workload(command, object(), False, timeout=.05)


if __name__ == "__main__":
    unittest.main()
