#!/usr/bin/env python3
"""Check the performance gate's orchestration with a fake workspace and fake timings: the round
plan, the C reference, confirmation, checksums, short kernels, busy hosts, pairs and outliers measured again,
interrupts, records and the historical, compile time and size verdicts."""

from collections import Counter, deque
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
import random
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
from textwrap import dedent
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from performance_build import BuildError, FROZEN_PATCH, FROZEN_REVISION
from performance_gate import (CONTROL_RERUNS, GATE_CASES, REMEASURE_ATTEMPTS, STACK_PADDING_ENV, GateFailure,
                              HostBusy, Pace, Workspace, default_jobs, main, measure_compile, measure_units,
                              plan_round, run_jobs, stack_padding, summary)
from performance_records import validate_record
from performance_verdict import COMPILE_ROUNDS, LAYOUTS, OUTLIER_PASSES, ROUNDS


def object_id(text):
    return hashlib.sha1(text.encode()).hexdigest()


class FakeMachine:
    """CPU ticks that advance by 100 on each read, 90 of them idle; BUSY holds the reads that see a busy
    host, and FROZEN the reads that see no new ticks. busy_next and freeze_next make the next reads so."""

    def __init__(self, busy=(), frozen=(), busy_idle=5):
        self.ticks = [0, 0, 0, 0]
        self.reads = 0
        self.times = []
        self.busy = busy
        self.frozen = frozen
        self.busy_idle = busy_idle
        self.busy_left = self.frozen_left = 0
        self.lock = threading.Lock()

    def busy_next(self, reads):
        with self.lock:
            self.busy_left = reads

    def freeze_next(self, reads):
        with self.lock:
            self.frozen_left = reads

    def cpu(self):
        with self.lock:
            self.reads += 1
            self.times.append(time.monotonic())
            busy = self.reads in self.busy or self.busy_left > 0
            frozen = self.reads in self.frozen or self.frozen_left > 0
            self.busy_left, self.frozen_left = max(0, self.busy_left - 1), max(0, self.frozen_left - 1)
            if not frozen:
                idle = self.busy_idle if busy else 90
                self.ticks = [self.ticks[0] + 100 - idle, self.ticks[1], self.ticks[2] + idle, self.ticks[3]]
            return list(self.ticks)

    def memory(self):
        return {"Swapins": 0, "Swapouts": 0, "Pageouts": 0}


class DisturbedPairMachine(FakeMachine):
    """Freeze CPU ticks at the selected pair's boundary. A worker can switch to busy readings with
    busy_started, and the sampler resumes quiet readings after judging the pair unless STAY_BUSY is set."""

    def __init__(self, *, busy_idle=5, stay_busy=False):
        super().__init__(busy_idle=busy_idle)
        self.stay_busy = stay_busy
        self.busy_started = threading.Event()
        self.busy_read = threading.Event()
        self.target = None

    def watch_pair(self, kept, index):
        self.target = kept, index

    def cpu(self):
        if self.target is not None:
            pairs, index = self.target
            prior_judged = index == 0 or len(pairs) >= index and "window_idle" in pairs[index - 1]
            judged = len(pairs) > index and "window_idle" in pairs[index]
            if prior_judged and (not judged or self.stay_busy):
                if self.busy_started.is_set():
                    self.busy_next(1)
                    ticks = super().cpu()
                    self.busy_read.set()
                    return ticks
                self.freeze_next(1)
        return super().cpu()


class TimedMachine(FakeMachine):
    """CPU ticks that advance with time, 10 a millisecond: 90% of them idle while the host is quiet and
    none while it is busy, so that a reading covers exactly the time since the previous one. hold_next
    makes the next read take its ticks at once but return only SECONDS later; the host is busy from that
    read on for SECONDS + BUSY_FOR."""

    def __init__(self):
        super().__init__()
        self.last = time.monotonic()
        self.changes = [(self.last, False)]
        self.hold = None

    def set_busy(self, busy):
        with self.lock:
            self.changes.append((time.monotonic(), busy))

    def hold_next(self, seconds, busy_for):
        with self.lock:
            self.hold = (seconds, busy_for)

    def busy_seconds(self, start, end):
        changes = sorted(self.changes)
        bounds = [moment for moment, _ in changes[1:]] + [math.inf]
        return sum(max(0, min(end, until) - max(start, since))
                   for (since, busy), until in zip(changes, bounds) if busy)

    def cpu(self):
        with self.lock:
            now = time.monotonic()
            self.reads += 1
            self.times.append(now)
            total = max(1, round((now - self.last) * 10_000))
            idle = round((now - self.last - self.busy_seconds(self.last, now)) * 10_000 * .9)
            self.last = now
            self.ticks = [self.ticks[0] + total - idle, self.ticks[1], self.ticks[2] + idle, self.ticks[3]]
            ticks, hold, self.hold = list(self.ticks), self.hold, None
            if hold:
                self.changes += [(now, True), (now + sum(hold), False)]
        if hold:
            time.sleep(hold[0])
        return ticks


class FakeWorkspace:
    """Builds nothing: each compiler is a name, each layout a small file named after its side."""

    def __init__(self, directory):
        self.root = directory / "repo"
        self.cache = directory / "cache"
        patch = self.root / FROZEN_PATCH
        patch.parent.mkdir(parents=True)
        patch.write_bytes(b"frozen-source fixture")
        self.patched = directory / "patched-frozen"
        self.compiler_revisions = []
        self.frozen_input = None
        self.preflight_inputs = []
        self.size_inputs = []
        self.timed_inputs = set()
        self.target = "aarch64-macos-lp64"
        self.min_sample_ms = 0
        self.short_sample_ms = 7
        self.load_window_ms = 2
        self.same = False
        self.same_candidate = ()
        self.same_history = {}
        self.same_base_history = {}
        self.seeds = Counter()
        self.text = {"base": 1_000_000, "candidate": 1_000_000}
        self.compile = {"base": 100_000_000, "candidate": 100_000_000, "frozen": 100_000_000}
        self.best = {}
        self.broken = None
        self.seed = 0
        self.compile_spike = 0
        self.compile_spike_change = .03
        # Compile times by (side, level), in place of self.compile.
        self.level_compile = {}
        # Relative changes of the next candidate builds at each level, one per build.
        self.compile_noise = {}
        # Nanoseconds that the next builds take beyond their CPU time, one per build.
        self.compile_stalls = []
        self.jobs = 1
        self.cpus = 10
        self.remeasure_seconds = 5
        self.quiet_seconds = 0
        self.remeasure_quiet_seconds = 0
        self.busy = self.frozen = ()
        self.processes = [("hog", 97.0)]

    def new_seed(self):
        self.seed += 1
        return self.seed

    def machine(self):
        self.made = FakeMachine(self.busy, self.frozen)
        return self.made

    def busy_processes(self):
        return self.processes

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
        self.compiler_revisions.append(rev)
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
            image_side = side
            if layout in self.same_history.get(side, ()):
                image_side = "candidate"
            elif layout in self.same_base_history.get(side, ()):
                image_side = "base"
            elif side == "candidate" and layout in self.same_candidate:
                image_side = "base"
            if self.same and image_side in ("base", "candidate"):
                image_side = "same"
            content = f"{image_side} {seed} {layout}"
            image.write_text(content)
            images.append({"layout": layout, "image": image, "entry": 0x4000 + 4 * layout, "shift": 4 * layout,
                           "sha256": hashlib.sha256(content.encode()).hexdigest()})
        return images

    def migrated_frozen_source(self, tree, patch, digest):
        self.frozen_input = tree, patch, digest
        if self.broken == "patch":
            raise BuildError(f"patch does not apply. Update {FROZEN_PATCH}")
        return self.patched

    def preflight(self, compiler, compiler_root, source_root, level, directory):
        side = compiler.parent.name
        self.preflight_inputs.append((side, compiler_root, source_root, level))
        if self.broken == (side, level):
            raise BuildError("compiler rejected input")

    def text_bytes(self, compiler, compiler_root, source_root, directory):
        self.preflight(compiler, compiler_root, source_root, "O1", directory)
        side = compiler.parent.name
        self.size_inputs.append((side, source_root))
        return self.text[side]

    def reference(self, compiler, compiler_root, directory):
        if self.broken == "reference":
            raise ValueError("C compiler not found: clang")
        directory.mkdir(parents=True, exist_ok=True)
        image = directory / "reference-c"
        image.write_text("c")
        return image

    def compile_sample(self, compiler, compiler_root, source_root, level, directory, machine, timeout, env):
        side = compiler.parent.name
        self.timed_inputs.add((side, compiler_root, source_root, level))
        spike = 0
        if side == "candidate" and self.compile_spike:
            self.compile_spike -= 1
            spike = self.compile_spike_change
        if side == "candidate" and self.compile_noise.get(level):
            spike = self.compile_noise[level].pop(0)
        stall = self.compile_stalls.pop(0) if self.compile_stalls else 0
        # Without jitter a compile verdict depends only on the configured times, never on the seed.
        cpu = round(self.level_compile.get((side, level), self.compile[side]) * (1 + spike))
        return {"cpu_ns": cpu, "wall_ns": cpu + stall}

    def history(self, cases):
        return {case: self.best.get(case, "HEAD") for case in cases}


class Timing:
    """Fake measurement: SLOWER maps (side, case) to a relative change of the thread CPU time. SPIKES maps
    (side, case, layout) to the extra relative changes of its first samples, one each, and ON_SAMPLE maps
    (side, case, layout, n) to an action taken as sample n of that layout begins, counted from 0."""

    def __init__(self, slower=None, checksum=None, kernel=10_000_000, interrupt_after=None, stalled=(), noise=.0005,
                 stalled_calls=None, on_call=None, spikes=None, on_sample=None, noisy=None):
        self.noise = noise
        # The (side, case) pairs that NOISE applies to, all of them by default; the others vary by 0.05%.
        self.noisy = noisy
        self.spikes = {key: list(changes) for key, changes in (spikes or {}).items()}
        self.on_sample = on_sample or {}
        self.seen = Counter()
        self.spike_lock = threading.Lock()
        # Actions to take when the sample of each number, counted from 1, begins.
        self.on_call = on_call or {}
        self.stalled = set(stalled)
        # How many samples of the STALLED sides run partly off the CPU; None stalls every one.
        self.stalled_calls = stalled_calls
        self.reads = []
        self.times = []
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
        self.reads.append(getattr(machine, "reads", None))
        self.times.append(time.monotonic())
        if len(self.calls) in self.on_call:
            self.on_call[len(self.calls)]()
        layout = int(image.name.split("-layout-")[1]) if "-layout-" in image.name else None
        with self.spike_lock:
            number = self.seen[(side, case, layout)]
            self.seen[(side, case, layout)] += 1
            changes = self.spikes.get((side, case, layout))
            spike = changes.pop(0) if changes else 0
        if (side, case, layout, number) in self.on_sample:
            self.on_sample[(side, case, layout, number)]()
        if self.interrupt_after is not None and len(self.calls) > self.interrupt_after:
            raise KeyboardInterrupt
        noise = self.noise if self.noisy is None or (side, case) in self.noisy else .0005
        jitter = random.uniform(-noise, noise)
        kernel = self.kernel.get(case, 10_000_000) if isinstance(self.kernel, dict) else self.kernel
        ns = round(kernel * (1 + self.slower.get((side, case), 0) + jitter) * (1 + spike))
        checksum = self.checksum.get((side, case), 42)
        stalled = (side, case) in self.stalled and self.stalled_calls != 0
        if stalled and self.stalled_calls is not None:
            self.stalled_calls -= 1
        wall = 2 * ns if stalled else ns + 2000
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

    def test_compilers_and_build_arguments_have_equal_launch_lengths(self):
        compilers = {}
        for revision in ("main", "candidate-with-a-long-name", "frozen"):
            folder = self.folder / revision
            folder.mkdir()
            compiler = folder / "ccx-self"
            compiler.write_text(revision)
            compilers[revision] = compiler, folder
        args = SimpleNamespace(load_window_ms=1, environment={"KEEP": "yes"}, stack_padding=stack_padding(12))
        launches = []
        process = mock.MagicMock(returncode=0)
        process.__enter__.return_value = process

        def spawn(command, **options):
            self.assertTrue(Path(command[0]).is_file())
            launches.append((tuple(len(os.fsencode(word)) for word in command), options["env"]))
            return process

        pairs = []
        with mock.patch("performance_gate.build.program_manifest", return_value=""), \
                mock.patch("performance_gate.subprocess.Popen", side_effect=spawn), \
                mock.patch("performance_gate.wait_workload", return_value=(100_000_000, 0)):
            measure_compile(self.workspace, compilers, self.folder, self.folder / "runs", random.Random(1),
                            lambda _: None, FakeMachine(), args, Pace(1, 10, 5, 0), levels=("O0",), kept=pairs)
        self.assertEqual(len(launches), len(compilers) * COMPILE_ROUNDS)
        self.assertEqual(len({pair["stack_padding_bytes"] for pair in pairs}), COMPILE_ROUNDS)
        for index, pair in enumerate(pairs):
            length = pair["stack_padding_bytes"]
            batch = launches[index * len(compilers):(index + 1) * len(compilers)]
            self.assertEqual(len({sizes for sizes, _ in batch}), 1)
            self.assertTrue(all(env == {"KEEP": "yes", STACK_PADDING_ENV: "x" * length} for _, env in batch))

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

    def test_busiest_processes_leave_out_the_gate_and_idle_ones(self):
        listing = (f" 97.0 {os.getpid()} /usr/bin/python3\n"
                   " 18.0   999 /System/Library/ExtensionKit/Extensions/Drift.appex/Contents/MacOS/Drift Screensaver\n"
                   "  3.0   400 /bin/zsh\n"
                   " 90.5   311 /usr/libexec/syspolicyd\n"
                   " 50.2   120 /System/Library/PrivateFrameworks/SkyLight.framework/Resources/WindowServer\n")
        with mock.patch("performance_gate.subprocess.run", return_value=SimpleNamespace(stdout=listing)):
            self.assertEqual(self.workspace.busy_processes(),
                             [("syspolicyd", 90.5), ("WindowServer", 50.2), ("Drift Screensaver", 18.0)])

    def test_busiest_processes_are_empty_without_ps(self):
        with mock.patch("performance_gate.subprocess.run", side_effect=OSError("no ps")):
            self.assertEqual(self.workspace.busy_processes(), [])


class SamplerTest(unittest.TestCase):
    """A sampler reads the host load while units are measured. It judges each pair by the load over the
    time it ran, and a round measures a unit again until it has a valid pair. While the host has no
    room for a unit, none starts until the readings of a quiet stretch without units find room."""

    def run_units(self, machine, timing, rounds=4, pace=None, kept=None):
        with tempfile.TemporaryDirectory() as folder:
            images = {label: [Path(folder) / f"{label}-layout-0"] for label in ("base", "candidate")}
            args = SimpleNamespace(min_sample_ms=0, repetitions=1, thread_cpu=True, timeout=None, load_window_ms=2)
            results = measure_units([(("main", "vm", 0), ("base", "candidate"))], images, rounds, random.Random(1),
                                    timing, machine, args, pace=pace or Pace(1, 10, 5, quiet_seconds=0), kept=kept)
        return results[("main", "vm", 0)]

    def assert_accounting_with_delayed_clock(self, *, delay_sampler):
        machine = FakeMachine()
        local = threading.local()
        now = 0
        unit_started = threading.Event()
        clock_read = threading.Event()
        pair_finished = threading.Event()
        sample_accounted = threading.Event()

        class CompletedPairs(list):
            def append(self, pair):
                super().append(pair)
                pair_finished.set()

        def clock():
            stamp = now
            if getattr(local, "delay_clock", False):
                local.delay_clock = False
                clock_read.set()
                # In the fixed code the clock is read with the condition held, so the
                # other thread cannot account until this wait expires.
                (pair_finished if delay_sampler else sample_accounted).wait(.5)
            return stamp

        read_cpu = machine.cpu

        def cpu():
            nonlocal now
            ticks = read_cpu()
            if machine.reads == 2:
                if delay_sampler:
                    self.assertTrue(unit_started.wait(5))
                    now = 1
                    local.delay_clock = True
                else:
                    self.assertTrue(clock_read.wait(5))
                    now = 2
            elif machine.reads == 3:
                self.assertTrue(pair_finished.wait(5))
                now = 4
            return ticks

        def finish_sample():
            nonlocal now
            if delay_sampler:
                self.assertTrue(clock_read.wait(5))
                now = 3
            else:
                now = 1
                local.delay_clock = True

        log, averages = [], []
        pace = Pace(1, 10, 5, quiet_seconds=0, clock=clock, log=log.append)
        room = pace.room

        def record_room(idle, units):
            averages.append(units)
            sample_accounted.set()
            return room(idle, units)

        machine.cpu = cpu
        pace.room = record_room
        timing = Timing(on_call={1: unit_started.set, 2: finish_sample})
        self.run_units(machine, timing, rounds=1, pace=pace, kept=CompletedPairs())
        self.assertTrue(averages)
        self.assertTrue(all(0 <= units <= 1 for units in averages), averages)
        self.assertEqual(log, [])

    def test_worker_clock_cannot_backdate_accounting(self):
        # The sampler accounts first, after the worker has read its end time.
        self.assert_accounting_with_delayed_clock(delay_sampler=False)

    def test_sampler_clock_cannot_backdate_accounting(self):
        # The worker accounts first, after the sampler has read its end time.
        self.assert_accounting_with_delayed_clock(delay_sampler=True)

    def test_pair_that_ran_on_a_busy_host_is_measured_again_in_its_round(self):
        # The second round begins with frozen ticks, then reports a busy host until its first pair is judged.
        machine = DisturbedPairMachine()
        kept = []
        machine.watch_pair(kept, 1)
        pairs = self.run_units(machine, Timing(on_call={3: machine.busy_started.set}), kept=kept)
        self.assertEqual([bool(pair["excluded"]) for pair in pairs], [False, True, False, False, False])
        self.assertIn("CPU availability", pairs[1]["excluded"])
        self.assertEqual([pair["round"] for pair in pairs], [0, 1, 1, 2, 3])

    def test_pair_is_judged_over_all_the_time_it_ran(self):
        # The host is busy while the third sample runs for a second and quiet for the 20 ms of the fourth,
        # so the last readings before the pair ended are quiet, although the pair ran mostly on a busy host.
        machine = TimedMachine()

        def busy_sample():
            machine.set_busy(True)
            time.sleep(1)

        def quiet_sample():
            machine.set_busy(False)
            time.sleep(.02)

        pairs = self.run_units(machine, Timing(on_call={3: busy_sample, 4: quiet_sample}))
        self.assertEqual([bool(pair["excluded"]) for pair in pairs], [False, True, False, False, False])

    def test_reading_begun_before_a_pair_ended_does_not_judge_it(self):
        # The read that begins during the fourth sample takes its ticks then and returns after the pair
        # ended. The host is busy from that read on, so the readings that cover the end of the pair are busy.
        machine = TimedMachine()

        def slow_sample():
            machine.hold_next(.5, .05)
            time.sleep(.3)

        pairs = self.run_units(machine, Timing(on_call={4: slow_sample}))
        self.assertEqual([bool(pair["excluded"]) for pair in pairs], [False, True, False, False, False])

    def test_paused_gate_waits_until_a_unit_would_leave_enough_idle(self):
        # Other programs leave 35% of the 10 CPUs idle: above the 30% a reading needs, but one unit would
        # take it to 25%. Start already paused so the test exercises resumption with no room for a unit.
        timing = ConcurrentTiming()
        pace = Pace(1, 10, .3, quiet_seconds=0)
        pace.allowed = 0
        with self.assertRaises(HostBusy):
            self.run_units(LoadedMachine(.35), timing, pace=pace)
        self.assertEqual(timing.calls, [])

    def test_pair_off_the_cpu_is_measured_again(self):
        pairs = self.run_units(FakeMachine(), Timing(stalled={("candidate", "vm")}, stalled_calls=1), rounds=2)
        self.assertEqual([bool(pair["excluded"]) for pair in pairs], [True, False, False])
        self.assertIn("time off the CPU", pairs[0]["excluded"])

    def test_pairs_excluded_on_a_host_with_room_stop_at_the_deadline(self):
        # The host stays quiet, so the gate never pauses, but every pair runs off the CPU and is excluded;
        # the first exclusion starts the deadline. A thread keeps a regression from hanging.
        pace = Pace(1, 10, .2, quiet_seconds=0)
        raised = []

        def run():
            try:
                self.run_units(FakeMachine(), Timing(stalled={("candidate", "vm")}), rounds=1, pace=pace)
            except HostBusy as error:
                raised.append(error)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(10)
        self.assertFalse(worker.is_alive(), "the gate never stopped")
        self.assertEqual(len(raised), 1)
        self.assertEqual(pace.allowed, 1)

    def test_paused_gate_starts_no_unit_until_a_quiet_stretch(self):
        machine = FakeMachine()

        def busy_sample():
            machine.busy_next(20)
            time.sleep(.01)

        timing = Timing(on_call={4: busy_sample})
        log = []
        pace = Pace(1, 10, 5, quiet_seconds=.1, log=lambda message: log.append((time.monotonic(), message)))
        self.run_units(machine, timing, pace=pace)
        [(paused, waiting), (resumed, room)] = log
        self.assertIn("the host is busy; waiting", waiting)
        self.assertIn("the host has room again", room)
        self.assertGreaterEqual(resumed - paused, .1)
        self.assertFalse([moment for moment in timing.times if paused < moment < resumed])

    def test_quiet_stretch_begins_after_the_last_unit_ended(self):
        # The host is busy for the first 100 ms of the second sample, which pauses the gate, and quiet for
        # the 500 ms it still runs; the second round waits for room. The readings while the sample runs say
        # nothing of the room the host has without the gate, so the quiet stretch begins only after it ended.
        machine = TimedMachine()
        ended = []

        def long_sample():
            machine.set_busy(True)
            time.sleep(.1)
            machine.set_busy(False)
            time.sleep(.5)
            ended.append(time.monotonic())

        log = []
        pace = Pace(1, 10, 5, quiet_seconds=.1, log=lambda message: log.append((time.monotonic(), message)))
        self.run_units(machine, Timing(on_call={2: long_sample}), rounds=2, pace=pace)
        [(_, waiting), (resumed, room)] = log
        self.assertIn("the host is busy; waiting", waiting)
        self.assertIn("the host has room again", room)
        self.assertGreaterEqual(resumed - ended[0], .1)

    def test_host_that_stays_busy_stops_at_the_deadline(self):
        with self.assertRaises(HostBusy) as raised:
            self.run_units(FakeMachine(busy=range(2, 10 ** 9)), Timing(), pace=Pace(1, 10, .2, quiet_seconds=0))
        self.assertIn("were not all measured within", str(raised.exception))

    def test_gate_paused_before_any_pair_stops_at_the_deadline(self):
        # The previous measurement ended with no room for a unit and the host stays busy, so no pair is ever
        # measured, let alone excluded; the wait must still end. A thread keeps a regression from hanging.
        pace = Pace(1, 10, .2, quiet_seconds=0)
        pace.allowed = 0
        raised = []

        def run():
            try:
                self.run_units(FakeMachine(busy=range(2, 10 ** 9)), Timing(), pace=pace)
            except HostBusy as error:
                raised.append(error)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(10)
        self.assertFalse(worker.is_alive(), "the paused gate never stopped")
        self.assertEqual(len(raised), 1)

    def test_failed_host_reading_stops_the_run(self):
        machine = FakeMachine()
        machine.cpu = mock.Mock(side_effect=[[0, 0, 0, 0], OSError("host_statistics failed")])
        with self.assertRaises(OSError):
            self.run_units(machine, Timing())

    def test_interrupt_while_waiting_for_a_quiet_host_ends_the_run(self):
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        timer = threading.Timer(.2, signal.raise_signal, (signal.SIGINT,))
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        timer.start()
        with self.assertRaises(KeyboardInterrupt):
            self.run_units(FakeMachine(busy=range(2, 10 ** 9)), Timing(), pace=Pace(1, 10, 60, quiet_seconds=.05))
        self.assertLess(time.monotonic() - started, 5)


class PaceTest(unittest.TestCase):
    def test_single_cpu_cannot_fit_a_sample_and_the_idle_reserve(self):
        with self.assertRaisesRegex(HostBusy, "at least two CPUs"):
            Pace(1, 1, 5)

    def test_retry_concurrency_is_capped_at_idle_capacity(self):
        pace = Pace(4, 2, 5)
        pace.wait_for_quiet(FakeMachine(), 0, 1, lambda: "advice")
        self.assertEqual((pace.quiet_jobs, pace.allowed), (1, 1))

    def test_readings_without_new_ticks_cannot_establish_quiet(self):
        now = 0

        def sleep(seconds):
            nonlocal now
            now += seconds

        machine = FakeMachine(frozen=range(2, 5))
        pace = Pace(4, 10, 5, clock=lambda: now)
        with mock.patch("performance_gate.time.sleep", side_effect=sleep):
            pace.wait_for_quiet(machine, .02, 10, lambda: "advice")
        self.assertEqual(machine.reads, 6)
        self.assertAlmostEqual(now, .05)

    def test_wait_for_quiet_needs_a_quiet_stretch_with_room_for_every_job(self):
        # Reads 1 to 5 see a busy host. A window that still holds one of them leaves room for fewer than four
        # units, so the wait ends only once a whole stretch of quiet readings lies behind it.
        now = 0

        def sleep(seconds):
            nonlocal now
            now += seconds

        machine = FakeMachine(busy=range(1, 6))
        pace = Pace(4, 10, 5, clock=lambda: now)
        pace.allowed = 1
        with mock.patch("performance_gate.time.sleep", side_effect=sleep):
            pace.wait_for_quiet(machine, .02, 1, lambda: "advice")
        self.assertEqual(machine.reads, 25)
        self.assertEqual(pace.allowed, 4)
        self.assertIsNotNone(pace.deadline)

    def test_wait_for_quiet_ends_at_the_deadline(self):
        pace = Pace(4, 10, .05)
        with self.assertRaises(HostBusy) as raised:
            pace.wait_for_quiet(FakeMachine(busy=range(1, 10 ** 9)), .01, 1, lambda: "Busiest other processes: hog.")
        self.assertIn("no 0.01 seconds of a quiet host", str(raised.exception))
        self.assertIn("Busiest other processes: hog.", str(raised.exception))

    def test_room_adds_back_the_units_that_ran(self):
        # On 10 CPUs a reading must keep 30% of them idle, and each unit of the gate takes one CPU; units that
        # ran for part of the time count for that part.
        pace = Pace(4, 10, 60)
        self.assertEqual([pace.room(idle, units) for idle, units in
                          ((.6, 0), (.6, 2), (.1, 4), (.35, 1), (.05, 1), (.29, 0), (.25, 2.6))], [3, 4, 2, 1, 0, 0, 2])


class LoadedMachine(FakeMachine):
    """A host of 10 CPUs whose other programs leave OTHERS_IDLE of them idle. Each claimed unit
    uses one CPU through completion. The simulated clock advances only when the CPU is read."""

    def __init__(self, others_idle, *, start_loaded=True):
        super().__init__()
        self.others_idle = others_idle
        self.loaded = start_loaded
        self.active = 0

    def clock(self):
        with self.lock:
            # Use a binary fraction close to the fixture's two-millisecond sampling interval.
            return self.reads / 512

    def start_unit(self):
        with self.lock:
            self.active += 1
            self.loaded = True

    def finish_unit(self):
        with self.lock:
            self.active -= 1

    def cpu(self):
        with self.lock:
            self.reads += 1
            idle_fraction = self.others_idle if self.loaded else .9
            idle = max(0, round(100 * (idle_fraction - self.active / 10)))
            self.ticks = [self.ticks[0] + 100 - idle, self.ticks[1], self.ticks[2] + idle, self.ticks[3]]
            return list(self.ticks)

    @contextmanager
    def track_units(self):
        machine = self

        class UnitQueue(deque):
            def popleft(self):
                unit = super().popleft()
                machine.start_unit()
                return unit

        class CompletedPairs(list):
            def append(self, pair):
                machine.finish_unit()
                super().append(pair)

        with mock.patch("performance_gate.deque", UnitQueue):
            yield CompletedPairs()


class ConcurrentTiming(Timing):
    """Timing whose samples take DELAY seconds, by layout, and record which thread ran them and when."""

    def __init__(self, delay=None, fail_at=None, **kwargs):
        super().__init__(**kwargs)
        self.delay = delay or {}
        self.fail_at = fail_at
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.running = []
        self.by_thread = {}

    def __call__(self, command, machine, args, metrics):
        name = Path(command[0]).name
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.running.append(self.active)
            self.by_thread.setdefault(threading.get_ident(), []).append(name)
        try:
            time.sleep(self.delay.get(int(name.rsplit("-", 1)[1]), .005))
            with self.lock:
                if self.fail_at is not None and len(self.calls) + 1 == self.fail_at:
                    self.calls.append(("failed", command[1]))
                    raise OSError("workload crashed")
                return super().__call__(command, machine, args, metrics)
        finally:
            with self.lock:
                self.active -= 1


class ParallelTest(unittest.TestCase):
    """With several jobs, units overlap, but each unit's samples still run back to back in one worker."""

    def run_units(self, timing, jobs, rounds=2, kept=None, cases=("vm",), machine=None, pace=None):
        with tempfile.TemporaryDirectory() as folder:
            images = {label: [Path(folder) / f"{label}-layout-{layout}" for layout in range(LAYOUTS)]
                      for label in ("base", "candidate")}
            args = SimpleNamespace(min_sample_ms=0, repetitions=1, thread_cpu=True, timeout=None, load_window_ms=2)
            units = [(("main", case, layout), ("base", "candidate")) for case in cases for layout in range(LAYOUTS)]
            return measure_units(units, images, rounds, random.Random(1), timing, machine or FakeMachine(), args,
                                 kept=kept, jobs=jobs, pace=pace or Pace(jobs, 10, 5, quiet_seconds=0))

    def test_partly_busy_host_runs_fewer_units_at_once(self):
        # Other programs leave 55% of the 10 CPUs idle: two units at once keep a window 35% idle, three
        # leave 25%. The gate settles on two at once without pausing and gives every unit its valid pairs.
        timing = ConcurrentTiming()
        log = []
        machine = LoadedMachine(.55)

        pace = Pace(4, 10, 5, quiet_seconds=0, log=log.append, clock=machine.clock)
        with machine.track_units() as kept:
            results = self.run_units(timing, jobs=4, cases=("vm", "sort"), machine=machine,
                                     pace=pace, kept=kept)
        self.assertEqual(log, [])
        self.assertEqual({sum(not pair["excluded"] for pair in pairs) for pairs in results.values()}, {2})
        self.assertLessEqual(max(timing.running[-12:]), 2, timing.running)

    def test_running_gate_pauses_when_one_unit_leaves_25_percent_idle(self):
        machine = LoadedMachine(.35, start_loaded=False)
        messages = []
        paused = threading.Event()

        def log(message):
            messages.append(message)
            if message.startswith("the host is busy; waiting"):
                paused.set()

        pace = Pace(1, 10, .2, quiet_seconds=0, log=log, clock=machine.clock)

        def wait_for_pause():
            self.assertTrue(paused.wait(5), "the gate did not pause with a unit running")

        timing = Timing(on_call={1: wait_for_pause})
        with machine.track_units() as kept, self.assertRaises(HostBusy):
            self.run_units(timing, jobs=1, rounds=1, machine=machine, pace=pace, kept=kept)
        self.assertEqual(len(messages), 1)
        self.assertIn("the host is busy; waiting", messages[0])
        self.assertEqual(len(timing.calls), 2)

    def test_units_overlap_up_to_the_jobs(self):
        timing = ConcurrentTiming()
        results = self.run_units(timing, jobs=4)
        self.assertEqual(timing.peak, 4)
        self.assertEqual(len(results), LAYOUTS)
        self.assertEqual({len(pairs) for pairs in results.values()}, {2})

    def test_one_job_runs_one_sample_at_a_time(self):
        timing = ConcurrentTiming()
        self.run_units(timing, jobs=1)
        self.assertEqual(timing.peak, 1)

    def test_unit_samples_run_back_to_back_in_one_worker(self):
        timing = ConcurrentTiming()
        self.run_units(timing, jobs=4)
        self.assertGreater(len(timing.by_thread), 1)
        for names in timing.by_thread.values():
            self.assertEqual(len(names) % 2, 0)
            for first, second in zip(names[::2], names[1::2]):
                self.assertEqual(first.rsplit("-", 1)[1], second.rsplit("-", 1)[1])
                self.assertNotEqual(first.split("-")[0], second.split("-")[0])

    def test_rounds_do_not_overlap(self):
        # Layout 0 is slow; without a barrier the other workers would finish round 1 units before it.
        kept = []
        self.run_units(ConcurrentTiming(delay={0: .1}), jobs=4, kept=kept)
        self.assertEqual([pair["round"] for pair in kept], sorted(pair["round"] for pair in kept))

    def test_worker_failure_stops_the_run(self):
        # The first sample fails; the other three workers finish their units and start no more of the 32.
        timing = ConcurrentTiming(fail_at=1)
        with self.assertRaises(GateFailure):
            self.run_units(timing, jobs=4, rounds=1, cases=("vm", "sort", "fib", "sieve"))
        self.assertLessEqual(len(timing.calls), 1 + 2 * 3)

    def test_interrupt_keeps_only_finished_pairs(self):
        kept = []
        timing = ConcurrentTiming(interrupt_after=9)
        with self.assertRaises(KeyboardInterrupt):
            self.run_units(timing, jobs=4, kept=kept)
        self.assertLessEqual(len(kept), 4)
        self.assertTrue(all(len(pair["samples"]) == 2 for pair in kept))
        self.assertLessEqual(len(timing.calls), 9 + 4)

    def test_ctrl_c_is_an_interrupt_not_a_failure(self):
        # Ctrl-C reaches the gate and its workloads together: the main thread sees the interrupt, the
        # workers see their workloads die. The run must end as interrupted, after the workers stop.
        started, finished = [], []

        def work(item):
            started.append(item)
            if item == 0:
                signal.raise_signal(signal.SIGINT)
            time.sleep(.05)
            finished.append(item)
            raise GateFailure(f"workload {item} killed")

        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        with self.assertRaises(KeyboardInterrupt):
            run_jobs(range(8), 4, work)
        self.assertIn(0, started)
        self.assertEqual(sorted(finished), sorted(started))

    def test_ctrl_c_waits_for_the_last_workload(self):
        # The gate is waiting for the first worker when Ctrl-C arrives. That worker
        # must finish even after the other worker has already stopped.
        threads = []
        stop = threading.Event()
        both_running = threading.Barrier(2)
        other_finished = threading.Event()
        finished = threading.Event()
        start = threading.Thread.start

        def record_start(thread):
            threads.append(thread)
            start(thread)

        def work(_):
            both_running.wait(5)
            if threading.current_thread() is threads[0]:
                time.sleep(.25)
                signal.raise_signal(signal.SIGINT)
                if other_finished.wait(5):
                    time.sleep(.2)
                    finished.set()
            elif stop.wait(5):
                other_finished.set()

        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        self.addCleanup(finished.wait, 5)
        with mock.patch.object(threading.Thread, "start", record_start):
            with self.assertRaises(KeyboardInterrupt):
                run_jobs(range(2), 2, work, stop)
        self.assertTrue(other_finished.is_set())
        self.assertTrue(finished.is_set(), "the gate returned while the first workload was still running")

    def test_no_work_begins_until_every_worker_has_started(self):
        # A workload can die, and Ctrl-C can arrive, as soon as work begins. An interrupt inside
        # Thread.start can leave its startup lock held: the run then hung, or raised RuntimeError
        # instead of ending as interrupted. Work waits until the gate has started every worker.
        before = threading.active_count()
        alive = []
        run_jobs(range(32), 32, lambda item: alive.append(threading.active_count() - before))
        self.assertEqual(alive[0], 32)

    def test_default_jobs_use_half_the_performance_cores_up_to_four(self):
        self.assertEqual([default_jobs(cores) for cores in (0, 1, 2, 4, 6, 8, 10, 16)], [1, 1, 1, 2, 3, 4, 4, 4])


class ConcurrentCompiles:
    """compile_sample that takes 5 ms, returns a distinct time per build and records who built what, where."""

    def __init__(self):
        self.lock = threading.Lock()
        self.active = set()
        self.peak = 0
        self.shared = []
        self.builds = {}
        self.sequence = Counter()

    def compile_sample(self, compiler, compiler_root, source_root, level, directory, machine, timeout, env):
        thread = threading.get_ident()
        with self.lock:
            if directory in self.active:
                self.shared.append(directory)
            self.active.add(directory)
            self.peak = max(self.peak, len(self.active))
        time.sleep(.005)
        with self.lock:
            self.active.discard(directory)
            self.sequence[thread] += 1
            ns = 100_000_000 + len(self.builds)
            self.builds[ns] = (thread, self.sequence[thread], compiler.parent.name)
        return {"cpu_ns": ns, "wall_ns": ns}


class CompileTimingTest(unittest.TestCase):
    """Compile rounds run like units: one round's compilers back to back in one worker, rounds at once."""

    def measure(self, workspace, jobs, machine=None, kept=None):
        compilers = {tree: (Path(f"/compilers/{tree}/ccx"), Path(f"/trees/{tree}"))
                     for tree in ("frozen", "base", "candidate")}
        args = SimpleNamespace(load_window_ms=2)
        with tempfile.TemporaryDirectory() as folder:
            return measure_compile(workspace, compilers, Path("/trees/frozen"), Path(folder), random.Random(1),
                                   lambda message: None, machine or FakeMachine(), args, Pace(jobs, 10, 5, 0),
                                   kept=kept, jobs=jobs)

    def test_compile_rounds_overlap_up_to_the_jobs(self):
        workspace = ConcurrentCompiles()
        times = self.measure(workspace, jobs=4)
        self.assertEqual(workspace.peak, 4)
        self.assertEqual({len(series) for level in times.values() for series in level.values()}, {COMPILE_ROUNDS})
        one = ConcurrentCompiles()
        self.measure(one, jobs=1)
        self.assertEqual(one.peak, 1)

    def test_each_round_pairs_builds_of_one_worker(self):
        # The verdict pairs the i-th time of each compiler, so those three must be one round's builds.
        workspace = ConcurrentCompiles()
        times = self.measure(workspace, jobs=4)
        for level in times.values():
            for number in range(COMPILE_ROUNDS):
                builds = sorted(workspace.builds[level[tree][number]] for tree in level)
                self.assertEqual({thread for thread, _, _ in builds}, {builds[0][0]})
                self.assertEqual([sequence for _, sequence, _ in builds],
                                 list(range(builds[0][1], builds[0][1] + 3)))
                self.assertEqual(sorted(tree for _, _, tree in builds), ["base", "candidate", "frozen"])

    def test_concurrent_builds_never_share_a_directory(self):
        workspace = ConcurrentCompiles()
        self.measure(workspace, jobs=4)
        self.assertEqual(workspace.shared, [])

    def test_compile_round_built_on_a_busy_host_is_built_again(self):
        workspace = ConcurrentCompiles()
        machine = DisturbedPairMachine()
        build = workspace.compile_sample
        kept = []
        machine.watch_pair(kept, 0)

        def compile_sample(*args):
            machine.busy_started.set()
            self.assertTrue(machine.busy_read.wait(5), "the sampler did not read the busy host")
            return build(*args)

        with mock.patch.object(workspace, "compile_sample", side_effect=compile_sample):
            times = self.measure(workspace, jobs=2, machine=machine, kept=kept)
        rejected = [pair for pair in kept if pair["excluded"] == ["CPU availability"]]
        accepted = [pair for pair in kept if not pair["excluded"]]
        self.assertTrue(rejected, "no compile round was rejected for running on the busy host")
        self.assertIn((rejected[0]["unit"], rejected[0]["order"]),
                      [(pair["unit"], pair["order"]) for pair in accepted])
        self.assertEqual(len(accepted), 2 * COMPILE_ROUNDS)
        self.assertNotIn(None, [value for level in times.values() for series in level.values() for value in series])

    def test_compile_round_built_off_the_cpu_is_built_again(self):
        # The first build takes 20 ms beyond its 1 ms of CPU time, so its round is built again.
        with tempfile.TemporaryDirectory() as folder:
            workspace = FakeWorkspace(Path(folder))
        workspace.compile = {"base": 1_000_000, "candidate": 1_000_000, "frozen": 1_000_000}
        workspace.compile_stalls = [20_000_000]
        kept = []
        self.measure(workspace, jobs=1, kept=kept)
        self.assertEqual(kept[0]["excluded"], ["time off the CPU"])
        self.assertTrue(any(pair["unit"] == kept[0]["unit"] and not pair["excluded"] for pair in kept[1:]))
        self.assertEqual(len([pair for pair in kept if not pair["excluded"]]), 2 * COMPILE_ROUNDS)


class GateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.workspace = FakeWorkspace(self.directory)
        random.seed(1)

    def run_gate(self, timing, *argv):
        runs_before = set(self.workspace.cache.glob("run-*"))
        output, log = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(log):
            code = main(list(argv), measure=timing, workspace=self.workspace)
        self.output = output.getvalue()
        self.log = log.getvalue()
        [run] = set(self.workspace.cache.glob("run-*")) - runs_before
        path = run / "report.json"
        report = json.loads(path.read_text()) if path.is_file() else None
        return code, report

    def run_gate_with_disturbed_unit(self, timing, machine, phase, *argv):
        def measure_units_with_disturbance(units, images, rounds, rng, measure, host, args,
                                           checksums=None, sample_ms=None, kept=None, *options, **kwargs):
            # Hold the readings until the sampler judges the first pair of the selected measurement.
            if machine.target is None and rounds == 1 and units and units[0][0][0] == phase:
                machine.watch_pair(kept, len(kept))
            return measure_units(units, images, rounds, rng, measure, host, args, checksums,
                                 sample_ms, kept, *options, **kwargs)

        with mock.patch.object(self.workspace, "machine", return_value=machine), \
                mock.patch("performance_gate.measure_units", side_effect=measure_units_with_disturbance):
            return self.run_gate(timing, *argv)

    def records(self):
        return sorted((self.workspace.root / "performance" / "records").glob("*.json"))

    def child_gate(self, script):
        setup = dedent("""\
            import json
            import os
            from pathlib import Path
            import signal
            import sys
            import tempfile
            from unittest import mock
            from performance_gate_test import FROZEN_REVISION, FakeWorkspace, Timing, main

            directory = Path(sys.argv[1])
            workspace = FakeWorkspace(Path(tempfile.mkdtemp(dir=directory)))
            workspace.cache = directory / "cache"
            """)
        return [sys.executable, "-c", setup + dedent(script), str(self.directory)]

    def test_gate_case_names_match_integer_workloads(self):
        script = (ROOT / "tests/integer_workloads.sh").read_text()
        _, opening, tail = script.partition("done <<'CASES'\n")
        rows, closing, _ = tail.partition("\nCASES\n")
        self.assertTrue(opening and closing, "integer_workloads.sh is missing its CASES table")
        tested = {line.split()[0] for line in rows.splitlines()}
        self.assertEqual(tested, {name for name, _ in GATE_CASES})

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

    def test_compared_programs_use_equal_paths_and_seeded_environments(self):
        self.workspace.best = {"vm": "older-compiler"}
        timing = Timing(noise=0, slower={("candidate", "vm"): .04})
        launches = []

        def measure(command, machine, args, metrics):
            launches.append((len(os.fsencode(command[0])), args.env))
            return timing(command, machine, args, metrics)

        with mock.patch.dict(os.environ, {"KEEP": "same across the pair"}, clear=True):
            code, report = self.run_gate(measure, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        padding = report["settings"]["stack_padding_bytes"]
        self.assertEqual(padding, stack_padding(report["settings"]["seed"]))
        confirmation = report["settings"]["confirmation_stack_padding_bytes"]
        self.assertEqual(confirmation, stack_padding(report["settings"]["confirmation_seed"]))
        self.assertNotEqual(padding, confirmation)
        opened = iter(launches)
        main = report["samples"]["main"]
        self.assertTrue(any("history older-compiler" in pair["order"] for pair in main))
        self.assertTrue(any("reference" in pair["order"] for pair in main))
        self.assertEqual(len({pair["stack_padding_bytes"] for pair in main if pair["unit"][0] == "main"}),
                         ROUNDS * LAYOUTS)
        self.assertEqual(len(report["samples"]["confirm"]), ROUNDS * LAYOUTS)
        for phase, schedule in (("warmup", padding), ("main", padding), ("confirm", confirmation)):
            for pair in report["samples"][phase]:
                batch = [next(opened) for _ in pair["order"]]
                self.assertEqual(len({length for length, _ in batch}), 1, phase)
                length = schedule[pair["round"] * LAYOUTS + pair["unit"][2]]
                self.assertEqual(pair["stack_padding_bytes"], length)
                expected = {"KEEP": "same across the pair", STACK_PADDING_ENV: "x" * length}
                self.assertTrue(all(environment == expected for _, environment in batch))
        self.assertIsNone(next(opened, None))

    def test_parallel_run_finds_the_slowdown(self):
        self.workspace.jobs = 4
        timing = Timing(slower={("candidate", "vm"): .03})
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        self.assertEqual(report["settings"]["jobs"], 4)
        self.assertEqual(Counter(case for side, case in timing.calls if side == "candidate")["vm"],
                         1 + 2 * ROUNDS * LAYOUTS)

    def test_jobs_option_overrides_the_default(self):
        self.workspace.jobs = 4
        code, report = self.run_gate(Timing(), "--case", "vm", "--jobs", "2")
        self.assertEqual(code, 3)
        self.assertEqual(report["settings"]["jobs"], 2)

    def test_jobs_must_be_positive(self):
        errors = io.StringIO()
        with self.assertRaises(SystemExit) as raised, redirect_stderr(errors):
            main(["--jobs", "0"], measure=Timing(), workspace=self.workspace)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--jobs: must be a positive integer", errors.getvalue())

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

    def test_flagged_control_measures_every_case_again(self):
        # The control stays 3% slow, so both reruns of the main measurement flag it too.
        timing = Timing(slower={("control", "fib"): .03})
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertEqual(report["control"]["status"], "slower")
        self.assertEqual(len(report["control"]["voided_runs"]), CONTROL_RERUNS)
        self.assertEqual(Counter(side for side, _ in timing.calls)["control"], (1 + CONTROL_RERUNS) * ROUNDS * LAYOUTS)
        self.assertEqual(Counter(case for side, case in timing.calls if side == "candidate")["vm"],
                         1 + (1 + CONTROL_RERUNS) * ROUNDS * LAYOUTS)
        self.assertIn("the environment control is slower; measuring every case again in full", self.log)
        self.assertIn(f"control: slower, measured every case again {CONTROL_RERUNS} times", self.output)

    def test_control_flag_that_a_rerun_does_not_find_again_is_voided(self):
        # The control runs 3% slow in the main measurement only; the rerun judges every case anew.
        self.workspace.best = {"vm": "best"}
        self.workspace.same_base_history = {"best": range(LAYOUTS)}
        timing = Timing(spikes={("control", "fib", layout): [.03] * ROUNDS for layout in range(LAYOUTS)})
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual(report["control"]["status"], "neutral")
        self.assertEqual([run["status"] for run in report["control"]["voided_runs"]], ["slower"])
        self.assertEqual(len([pair for pair in report["samples"]["rerun"] if pair["unit"][1] == "vm"]),
                         ROUNDS * LAYOUTS)
        self.assertEqual(timing.calls.count(("best", "vm")), 0)
        [comparison] = report["history"]["comparisons"]
        base = {key: value for key, value in report["cases"][0].items() if key != "size"}
        self.assertEqual(comparison["cases"], [base | {"reason": "same images as base"}])

    def test_noisy_host_is_unreliable(self):
        # 4% noise hides a 2% slowdown of vm; the gate must not call that run neutral.
        timing = Timing(slower={("candidate", "vm"): .02}, noise=.04)
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertEqual(report["control"]["reason"], "too noisy")

    def test_host_busy_past_the_deadline_stops_the_run(self):
        # Every read sees a busy host, so no compile round is valid before the deadline.
        self.workspace.busy = range(1, 10 ** 9)
        self.workspace.remeasure_seconds = .2
        self.workspace.jobs = 4
        code, report = self.run_gate(Timing(), "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertEqual(report["samples"]["main"], [])
        self.assertTrue(report["error"].startswith("host busy: "), report["error"])
        self.assertIn("were not all measured within", report["error"])
        self.assertIn("Busiest other processes: hog 97%. The gate leaves other programs running; rerun once the host "
                      "is quiet.", report["error"])
        self.assertNotIn("--jobs", report["error"])
        self.assertEqual(self.records(), [])

    def test_busy_host_advice_without_busy_processes_only_says_to_wait(self):
        self.workspace.busy = range(1, 10 ** 9)
        self.workspace.remeasure_seconds = .2
        self.workspace.processes = []
        code, report = self.run_gate(Timing(), "--case", "vm")
        self.assertEqual(code, 2)
        self.assertIn("No other process uses 10% of the CPU now. The gate leaves other programs running; "
                      "rerun once the host is quiet.", report["error"])

    def test_busy_warmup_pairs_are_measured_again(self):
        # All four warm-up pairs are excluded and measured again once the host is quiet.
        machine = DisturbedPairMachine()
        timing = Timing(on_call={1: machine.busy_started.set})
        code, report = self.run_gate_with_disturbed_unit(timing, machine, "warmup", "--case", "vm", "--case",
                                                        "sort", "--case", "fib", "--case", "sieve")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        warmup = report["samples"]["warmup"]
        self.assertTrue(any(pair["excluded"] for pair in warmup))
        self.assertTrue(all(pair["excluded"] == ["CPU availability"] for pair in warmup if pair["excluded"]))
        self.assertEqual(sorted(pair["unit"][1] for pair in warmup if not pair["excluded"]),
                         ["fib", "sieve", "sort", "vm"])
        self.assertIn("the host is busy; waiting", self.log)
        self.assertIn("the host has room again", self.log)

    def test_warmup_pairs_without_new_cpu_ticks_are_measured_again(self):
        # Darwin can report unchanged CPU ticks throughout a pair. The first warm-up pair sees none.
        code, report = self.run_gate_with_disturbed_unit(Timing(), DisturbedPairMachine(), "warmup", "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        warmup = report["samples"]["warmup"]
        self.assertEqual(warmup[0]["excluded"], ["too few CPU ticks"])
        self.assertEqual([pair["unit"][1] for pair in warmup if not pair["excluded"]], ["vm"])

    def outlier_pairs(self, report, part="main"):
        return [pair["unit"] for pair in report["samples"][part] if pair["excluded"] == ["outlier"]]

    def test_outlier_pair_of_a_noisy_case_is_measured_again(self):
        # One pair of vm runs 15% slow in layout 3 and its other pairs are steady: that alone makes vm too
        # noisy, so the gate measures the pair's unit once more and judges vm on the new pair.
        timing = Timing(spikes={("candidate", "vm", 3): [0, .15]})
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual(self.outlier_pairs(report), [["main", "vm", 3]])
        pairs = [pair for pair in report["samples"]["main"] if pair["unit"] == ["main", "vm", 3]]
        outlier = next(pair for pair in pairs if pair["excluded"] == ["outlier"])
        self.assertEqual(outlier["round"], 1)
        self.assertEqual(pairs[-1]["stack_padding_bytes"], outlier["stack_padding_bytes"])
        self.assertEqual(Counter(case for side, case in timing.calls if side == "candidate")["vm"],
                         1 + ROUNDS * LAYOUTS + 1)
        self.assertIn("outlier 1", self.output)
        self.assertIn("measuring 1 outlier pair again", self.log)
        vm = report["cases"][0]
        self.assertEqual((vm["name"], vm["status"], vm["layouts"][3]["excluded"]), ("vm", "neutral", 1))

    def test_fast_outlier_pair_is_measured_again_too(self):
        timing = Timing(spikes={("base", "vm", 5): [.15]})
        code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual(self.outlier_pairs(report), [["main", "vm", 5]])

    def test_outlier_pair_of_a_neutral_case_is_kept(self):
        # An 8% pair leaves vm under the noise limit, so nothing is measured again.
        timing = Timing(spikes={("candidate", "vm", 3): [.08]})
        code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual(self.outlier_pairs(report), [])
        self.assertEqual(Counter(case for side, case in timing.calls if side == "candidate")["vm"],
                         1 + ROUNDS * LAYOUTS)

    def test_noisy_history_confirmation_measures_only_candidate_and_history(self):
        self.workspace.best = {"vm": "best"}
        # History is 2% faster. The main comparison flags it, but the confirmation has
        # opposing layout shifts and broad within-layout noise. Only the history pair is retried.
        spikes = {("best", "vm", layout): [0] * (ROUNDS + (layout == 0)) +
                  [shift + .04, shift - .04, shift] for layout, shift in
                  enumerate([.05, -.05] * (LAYOUTS // 2))}
        code, report = self.run_gate(Timing(slower={("best", "vm"): -.02}, spikes=spikes), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        self.assertEqual(report["cases"][0]["status"], "neutral")
        history = report["history"]["comparisons"][0]["cases"][0]
        self.assertEqual((history["status"], history["first"]["status"]), ("slower", "slower"))
        self.assertEqual([sample["status"] for sample in history["voided"]], ["unreliable", "slower"])
        confirm = report["samples"]["confirm"]
        self.assertEqual(len(confirm), 3 * ROUNDS * LAYOUTS)
        self.assertTrue(all(set(pair["samples"]) == {"candidate", "history best"} for pair in confirm))

    def test_disturbed_results_cannot_agree_to_accept_a_slowdown(self):
        # Initial noise hides a 2% slowdown. The first two full retries appear neutral, but the
        # sampler reports both as disturbed. Only the next two and the usual confirmation count.
        noisy = [.08, -.08, 0]
        timing = Timing(slower={("candidate", "vm"): .02},
                        spikes={("candidate", "vm", layout): [0] * (layout == 0) +
                                [shift + spike for spike in noisy] + [-.02] * (2 * ROUNDS)
                                for layout, shift in enumerate([.06, -.06] * (LAYOUTS // 2))})
        measured = measure_units
        attempts = 0

        def disturb(units, images, rounds, *args, **kwargs):
            nonlocal attempts
            results = measured(units, images, rounds, *args, **kwargs)
            if rounds == ROUNDS and all(set(labels) == {"base", "candidate"} for _, labels in units):
                attempts += 1
                if attempts <= 2:
                    args[-1].disturbed = True
            return results

        with mock.patch("performance_gate.measure_units", side_effect=disturb):
            code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        discarded = report["cases"][0]["first"]["voided"]
        self.assertEqual([sample["status"] for sample in discarded], ["unreliable", "neutral", "neutral", "slower"])
        self.assertEqual([sample.get("discarded") for sample in discarded], [None, "host load", "host load", None])

    def test_two_disturbed_pairs_are_measured_again_in_full(self):
        # Two pairs 15% slow in different layouts are noise, not one disturbed pair, so no single pair is
        # measured again. The whole comparison is, twice: the two remeasures agree, and vm is judged on the
        # later one alone.
        timing = Timing(spikes={("candidate", "vm", 3): [.15], ("candidate", "vm", 5): [.15]})
        code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual(self.outlier_pairs(report), [])
        vm = report["cases"][0]
        self.assertEqual((vm["status"], [(voided["status"], voided["reason"]) for voided in vm["voided"]]),
                         ("neutral", [("unreliable", "too noisy"), ("neutral", None)]))
        self.assertEqual(len([pair for pair in report["samples"]["remeasure"] if pair["unit"][1] == "vm"]),
                         2 * ROUNDS * LAYOUTS)
        self.assertIn("measuring vm again in full", self.log)
        self.assertIn("measured again in full: vm 2", self.output)

    def test_remeasure_that_the_next_one_does_not_reproduce_is_unreliable(self):
        # Only the second and the fourth remeasure of vm are under the noise limit, so no two remeasures in a
        # row agree: under noise that lasts, one remeasure under the limit is luck, not a verdict.
        noisy, clean = [.04, -.04, 0], [0, 0, 0]
        timing = Timing(spikes={("candidate", "vm", layout): [0] * (layout == 0) + noisy + noisy + clean + noisy +
                                clean for layout in range(LAYOUTS)})
        code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        vm = report["cases"][0]
        self.assertEqual((vm["status"], vm["reason"]), ("unreliable", "not reproduced"))
        self.assertEqual(len(vm["voided"]), REMEASURE_ATTEMPTS)
        self.assertEqual([voided["status"] for voided in vm["voided"]],
                         ["unreliable", "unreliable", "neutral", "unreliable"])
        self.assertRegex(self.output, r"\nvm +unreliable .*not reproduced\n")

    def test_slowdown_hidden_by_noise_is_found_by_the_remeasure(self):
        # vm is 2% slower. In the main measurement each layout's samples also move by up to 9%, so vm is too
        # noisy and its layouts disagree; measured again on a quiet host, the slowdown shows and is confirmed.
        # Layout 0 also runs the warm-up sample.
        spikes = {("candidate", "vm", layout): [0] * (layout == 0) + [shift + .04, shift - .04, shift]
                  for layout, shift in enumerate([.05, -.05] * (LAYOUTS // 2))}
        timing = Timing(slower={("candidate", "vm"): .02}, spikes=spikes)
        code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        vm = report["cases"][0]
        self.assertEqual((vm["status"], vm["first"]["status"]), ("slower", "slower"))
        self.assertEqual([voided["status"] for voided in vm["first"]["voided"]], ["unreliable", "slower"])

    def test_disturbed_remeasure_does_not_count(self):
        # Every measurement of vm is too noisy. The host turns busy as the first remeasure begins, so that
        # remeasure does not count and the gate takes one more.
        timing = Timing(noise=.08, noisy={("candidate", "vm")},
                        on_sample={("candidate", "vm", 0, 1 + ROUNDS):
                                   lambda: (self.workspace.made.busy_next(3), time.sleep(.01))})
        code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertEqual(len(report["cases"][0]["voided"]), REMEASURE_ATTEMPTS + 1)
        self.assertIn("a busy host disturbed the remeasure, so it does not count", self.log)

    def test_noise_spread_over_all_pairs_stays_unreliable(self):
        # 4% noise in every sample puts several pairs far from their layouts' medians, so measuring pairs
        # again cannot trim the noise away: the case stays too noisy.
        timing = Timing(noise=.08, noisy={("candidate", "vm")})
        code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertIn(report["cases"][0]["reason"], ("too noisy", "not reproduced"))
        # Measured again in full on a quiet host, vm never settles twice in a row.
        self.assertEqual(len(report["cases"][0]["voided"]), REMEASURE_ATTEMPTS)
        for part in ("main", "remeasure", "confirm"):
            again = Counter(map(tuple, self.outlier_pairs(report, part)))
            self.assertLessEqual(max(again.values(), default=0), OUTLIER_PASSES)
        self.assertLessEqual(len([pair for pair in report["samples"]["main"] if pair["unit"][1] == "vm"]),
                             ROUNDS * LAYOUTS + OUTLIER_PASSES * LAYOUTS)

    def test_outlier_pair_of_the_control_is_measured_again(self):
        timing = Timing(spikes={("control", "fib", 2): [.15]})
        code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual(report["control"]["status"], "neutral")
        self.assertEqual(self.outlier_pairs(report), [["control", "fib", 2]])

    def test_outlier_pair_of_a_historical_comparison_is_measured_again(self):
        self.workspace.best = {"vm": "best"}
        timing = Timing(spikes={("best", "vm", 4): [.15]})
        code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        [comparison] = report["history"]["comparisons"]
        self.assertEqual(comparison["cases"][0]["status"], "neutral")
        self.assertEqual(self.outlier_pairs(report), [["main", "vm", 4]])

    def test_outlier_pair_of_a_retest_is_measured_again(self):
        # sort is 3% slower in the first run only, so it is retested. In the retest the change is gone, but
        # its first sample in layout 3 runs 15% slow, which alone makes the retest too noisy; measured again,
        # the retest is neutral and the slowdown is not confirmed. Layout 0 also runs the warm-up sample.
        spikes = {("candidate", "sort", layout): [.03] * (ROUNDS + (layout == 0)) for layout in range(LAYOUTS)}
        spikes[("candidate", "sort", 3)].append(.15)
        timing = Timing(spikes=spikes)
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        sort = report["cases"][1]
        self.assertEqual((sort["name"], sort["status"], sort["reason"], sort["first"]["status"]),
                         ("sort", "neutral", "not confirmed", "slower"))
        self.assertEqual(self.outlier_pairs(report, "confirm"), [["main", "sort", 3]])

    def test_outlier_pair_measured_on_a_busy_host_is_measured_again(self):
        # The outlier is first remeasured at 25% idle, below the 30% minimum. That pair is measured once more.
        machine = DisturbedPairMachine(busy_idle=25)
        timing = Timing(spikes={("candidate", "vm", 3): [.15]},
                        on_sample={("candidate", "vm", 3, ROUNDS): machine.busy_started.set})
        code, report = self.run_gate_with_disturbed_unit(timing, machine, "main", "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        again = [pair for pair in report["samples"]["main"] if pair["unit"] == ["main", "vm", 3]][ROUNDS:]
        self.assertIn("CPU availability", again[0]["excluded"])
        self.assertEqual(again[0]["window_idle"], .25)
        self.assertEqual(again[-1]["excluded"], [])

    def test_host_busy_while_outliers_are_measured_again_stops_at_the_deadline(self):
        self.workspace.remeasure_seconds = .2
        machine = DisturbedPairMachine(stay_busy=True)
        timing = Timing(spikes={("candidate", "vm", 3): [.15]},
                        on_sample={("candidate", "vm", 3, ROUNDS): machine.busy_started.set})
        code, report = self.run_gate_with_disturbed_unit(timing, machine, "main", "--case", "vm")
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertTrue(report["error"].startswith("host busy: "), report["error"])
        self.assertEqual(self.records(), [])

    def test_unreliable_cases_name_their_cause(self):
        code, report = self.run_gate(Timing(noise=.04), "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertRegex(self.output, r"\nvm +unreliable .*too noisy\n")
        self.assertIn("\nBusiest other processes: hog 97%. The gate leaves other programs running; rerun once the "
                      "host is quiet.\n", self.output)

    def test_host_advice_stays_out_of_the_record(self):
        # The advice names programs on this host; only the local report keeps it.
        code, report = self.run_gate(Timing(slower={("control", "fib"): .03}))
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertIn("hog 97%", report["advice"])
        [path] = self.records()
        self.assertNotIn("hog", path.read_text())

    def test_quiet_run_gives_no_host_advice(self):
        code, report = self.run_gate(Timing(), "--case", "vm", "--case", "sort")
        self.assertEqual(code, 3)
        self.assertIn(f"\nexcluded pairs: 0 of {ROUNDS * 3 * LAYOUTS}\n", self.output)
        self.assertNotIn("Busiest", self.output)

    def test_noisy_compile_level_is_measured_again(self):
        # The first 12 candidate -O0 builds move by 10% either way; the level is measured again in full.
        self.workspace.compile_noise = {"O0": [.1, -.1] * (COMPILE_ROUNDS // 2)}
        code, report = self.run_gate(Timing(), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        level = report["compile"][0]
        self.assertEqual((level["level"], level["status"]), ("O0", "ok"))
        self.assertEqual([voided["status"] for voided in level["voided"]], ["unreliable", "ok"])
        self.assertIn("measuring compile -O0 again in full", self.log)
        self.assertIn("measured again in full: compile -O0 2", self.output)

    def test_compile_level_that_stays_noisy_is_unreliable(self):
        self.workspace.compile_noise = {"O0": [.1, -.1] * ((1 + REMEASURE_ATTEMPTS) * COMPILE_ROUNDS // 2)}
        code, report = self.run_gate(Timing(), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertEqual(len(report["compile"][0]["voided"]), REMEASURE_ATTEMPTS)

    def test_noisy_compile_retest_is_measured_again(self):
        # -O1 compiles 5% faster. Its retest builds move by 10% either way, so the retest is measured again.
        self.workspace.level_compile = {("candidate", "O1"): 95_000_000}
        self.workspace.compile_noise = {"O1": [0] * COMPILE_ROUNDS + [.1, -.1] * (COMPILE_ROUNDS // 2)}
        code, report = self.run_gate(Timing(), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (12, "compile_faster"))
        level = report["compile"][1]
        self.assertEqual((level["level"], level["status"], level["first"]["status"]), ("O1", "faster", "faster"))
        self.assertEqual([voided["status"] for voided in level["voided"]], ["unreliable", "faster"])

    def test_unreliable_compile_level_is_shown_as_unreliable(self):
        level = lambda status: {"level": "O0", "ok": status == "ok", "status": status,
                                "single": {"effect_percent": .1}, "cumulative": {"effect_percent": .2}}
        report = {"cases": [], "history": {"comparisons": []}, "compile": [level("unreliable"), level("slower")],
                  "size": {}, "control": {"status": "neutral"}, "verdict": "unreliable", "exit_code": 2,
                  "samples": {}}
        lines = summary(report).splitlines()
        self.assertIn("compile -O0: unreliable (single +0.10%, cumulative +0.20%)", lines)
        self.assertIn("compile -O0: slower (single +0.10%, cumulative +0.20%)", lines)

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
        # The first three candidate samples of sort run partly off the CPU; their pairs are measured again.
        timing = Timing(stalled={("candidate", "sort")}, stalled_calls=3)
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual(code, 3)
        pairs = report["samples"]["warmup"] + report["samples"]["main"]
        self.assertEqual(len(pairs), 2 + ROUNDS * 3 * LAYOUTS + 3)
        excluded = [pair for pair in pairs if pair["excluded"]]
        self.assertEqual(len(excluded), 3)
        self.assertTrue(all(pair["unit"][1] == "sort" and "time off the CPU" in pair["excluded"] for pair in excluded))
        self.assertLessEqual({"base", "candidate"}, set(excluded[0]["samples"]))
        self.assertIn("window_idle", excluded[0])
        self.assertNotIn("samples", json.loads(self.records()[0].read_text()) if self.records() else {})

    def test_earlier_attempts_are_listed_in_the_record(self):
        # A run of another change is not an attempt of this one. Without noise, the 2.5% chance that the
        # environment control flags a run cannot void one of the three.
        self.workspace.text["other"], self.workspace.compile["other"] = 1_000_000, 100_000_000
        self.assertEqual(self.run_gate(Timing(noise=0), "--base", "other", "--case", "vm")[0], 3)
        _, first = self.run_gate(Timing(slower={("candidate", "vm"): .03}, noise=0))
        code, report = self.run_gate(Timing(noise=0))
        self.assertEqual(code, 3)
        [attempt] = report["attempts"]
        self.assertEqual((attempt["verdict"], attempt["record"]), ("slower", first["record"]))
        record = json.loads((self.workspace.root / report["record"]).read_text())
        self.assertEqual(record["attempts"], report["attempts"])

    def test_clock_rollback_keeps_attempts_with_later_directory_names(self):
        before = datetime(2027, 1, 2, 10, 0, 5, tzinfo=timezone.utc)
        after = datetime(2027, 1, 2, 10, 0, 0, tzinfo=timezone.utc)
        with mock.patch("performance_gate.datetime") as clock:
            clock.now.return_value = before
            self.assertEqual(self.run_gate(Timing(noise=0), "--case", "vm")[0], 3)
            clock.now.return_value = after
            code, report = self.run_gate(Timing(noise=0), "--case", "vm")

        self.assertEqual(code, 3)
        [attempt] = report["attempts"]
        self.assertEqual(attempt["run"], "run-20270102T100005Z-000")
        self.assertEqual(attempt["verdict"], "neutral")
        self.assertFalse(attempt["interrupted"])

    def test_terminated_runs_are_listed_after_identifying_the_trees(self):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            command = self.child_gate(f"""\
                measured = workspace.measured

                def stop_at_frozen_tree(revision):
                    if revision == FROZEN_REVISION:
                        os.kill(os.getpid(), {int(sig)})
                    return measured(revision)

                workspace.measured = stop_at_frozen_tree
                sys.exit(main(["--case", "vm"], measure=Timing(noise=0), workspace=workspace))
                """)
            result = subprocess.run(command, cwd=Path(__file__).parent, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, -sig, result.stderr.decode())

        code, report = self.run_gate(Timing(noise=0))
        self.assertEqual(code, 3)
        self.assertEqual(len(report["attempts"]), 2)
        runs = [attempt["run"] for attempt in report["attempts"]]
        self.assertEqual(runs, sorted(runs))
        for attempt in report["attempts"]:
            self.assertTrue(attempt["interrupted"])
            self.assertIsNone(attempt["verdict"])
            self.assertIsNone(attempt["record"])
            self.assertEqual(attempt["arguments"], ["--case", "vm"])
        record = json.loads((self.workspace.root / report["record"]).read_text())
        self.assertEqual(record["attempts"], report["attempts"])

    def test_kill_during_report_write_keeps_the_checkpoint(self):
        command = self.child_gate("""\
            write_text = Path.write_text

            def write_partial_report(path, text, *args, **kwargs):
                if path.name in ("report.json", "report.json.tmp") and json.loads(text)["verdict"] is not None:
                    write_text(path, text[:20], *args, **kwargs)
                    os.kill(os.getpid(), signal.SIGKILL)
                return write_text(path, text, *args, **kwargs)

            with mock.patch.object(Path, "write_text", write_partial_report):
                sys.exit(main(["--case", "vm"], measure=Timing(noise=0), workspace=workspace))
            """)
        result = subprocess.run(command, cwd=Path(__file__).parent, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, -signal.SIGKILL, result.stderr.decode())
        [previous] = self.workspace.cache.glob("run-*/report.json")
        checkpoint = json.loads(previous.read_text())
        self.assertTrue(checkpoint["interrupted"])
        self.assertIsNone(checkpoint["verdict"])
        self.assertEqual(len(previous.with_suffix(".json.tmp").read_text()), 20)

        code, report = self.run_gate(Timing(noise=0), "--case", "vm")
        self.assertEqual(code, 3)
        [attempt] = report["attempts"]
        self.assertEqual(attempt["run"], previous.parent.name)
        self.assertTrue(attempt["interrupted"])
        self.assertIsNone(attempt["verdict"])

    def test_running_gate_is_an_attempt_without_a_verdict(self):
        command = self.child_gate("""\
            measured = workspace.measured

            def pause_at_frozen_tree(revision):
                if revision == FROZEN_REVISION:
                    print("ready", flush=True)
                    sys.stdin.read(1)
                return measured(revision)

            workspace.measured = pause_at_frozen_tree
            sys.exit(main(["--case", "vm"], measure=Timing(noise=0), workspace=workspace))
            """)
        with subprocess.Popen(command, cwd=Path(__file__).parent, text=True, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            try:
                self.assertTrue(select.select([child.stdout], [], [], 15)[0], "first gate did not reach the pause")
                self.assertEqual(child.stdout.readline().strip(), "ready")
                [previous] = self.workspace.cache.glob("run-*/report.json")

                code, report = self.run_gate(Timing(noise=0), "--case", "vm")
                self.assertEqual((code, report["verdict"]), (3, "neutral"))
                self.assertEqual(report["attempts"], [{"run": previous.parent.name, "arguments": ["--case", "vm"],
                                                        "verdict": None, "interrupted": True, "record": None}])
                [later] = set(self.workspace.cache.glob("run-*/report.json")) - {previous}
                _, log = child.communicate("x", timeout=15)
                self.assertEqual(child.returncode, 3, log)
            finally:
                if child.poll() is None:
                    child.kill()

        final = json.loads(previous.read_text())
        self.assertEqual(final["verdict"], "neutral")
        self.assertFalse(final["interrupted"])
        self.assertEqual(final["attempts"], [{"run": later.parent.name, "arguments": ["--case", "vm"],
                                              "verdict": "neutral", "interrupted": False, "record": None}])

    def test_explicit_candidate_writes_no_record(self):
        code, report = self.run_gate(Timing(), "--base", "HEAD", "--candidate", "content")
        self.assertEqual(code, 3)
        self.assertTrue(report["history"]["skipped"])
        self.assertEqual(self.records(), [])

    def test_unbuildable_revision_is_unreliable(self):
        self.workspace.broken = "HEAD"
        code, report = self.run_gate(Timing())
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertFalse(report["interrupted"])
        self.assertIn("HEAD: make ccx failed", report["error"])
        self.assertEqual(self.records(), [])

    def test_invalid_patch_stops_before_building_compilers_or_timing(self):
        self.workspace.broken = "patch"
        code, report = self.run_gate(mock.Mock(side_effect=AssertionError("timing started")))
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertIn(f"Update {FROZEN_PATCH}", report["error"])
        self.assertEqual(report["frozen"]["patch_sha256"], self.workspace.frozen_input[2])
        self.assertEqual(self.workspace.compiler_revisions, [])
        self.assertEqual(self.workspace.timed_inputs, set())
        self.assertEqual(self.records(), [])

    def test_incompatible_compilers_stop_in_preflight_at_either_level(self):
        for side, level in (("frozen", "O0"), ("candidate", "O1")):
            with self.subTest(side=side, level=level):
                self.workspace.broken = side, level
                code, report = self.run_gate(mock.Mock(side_effect=AssertionError("timing started")))
                self.assertEqual((code, report["verdict"]), (2, "unreliable"))
                self.assertIn(f"{side} -{level}", report["error"])
                self.assertIn(f"Update {FROZEN_PATCH}", report["error"])
                self.assertEqual(self.workspace.timed_inputs, set())
                self.assertEqual(self.records(), [])

    def test_missing_c_compiler_is_unreliable(self):
        self.workspace.broken = "reference"
        code, report = self.run_gate(Timing())
        self.assertEqual((code, report["verdict"]), (2, "unreliable"))
        self.assertIn("C compiler not found", report["error"])
        self.assertEqual(self.records(), [])

    def test_full_run_writes_a_valid_record(self):
        self.workspace.best = {"vm": "best"}
        self.workspace.same_base_history = {"best": range(LAYOUTS)}
        code, report = self.run_gate(Timing())
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertFalse(report["interrupted"])
        [path] = self.records()
        record = json.loads(path.read_text())
        self.assertEqual(validate_record(record), [])
        self.assertEqual([case["name"] for case in record["cases"]], [name for name, _ in GATE_CASES])
        self.assertEqual(record["base"]["tree"], self.workspace.measured("HEAD"))
        self.assertEqual(record["candidate"]["tree"], self.workspace.measured("content"))
        self.assertEqual(record["frozen"]["commit"], FROZEN_REVISION)
        patch = (self.workspace.root / FROZEN_PATCH).read_bytes()
        digest = hashlib.sha256(patch).hexdigest()
        self.assertEqual(self.workspace.frozen_input, (record["frozen"]["tree"], patch, digest))
        self.assertEqual(record["frozen"]["patch_sha256"], digest)
        self.assertEqual(report["frozen"], record["frozen"])
        self.assertEqual(self.workspace.compiler_revisions, ["HEAD", "content", FROZEN_REVISION, "best"])
        expected = {
            (side, Path(f"/trees/{side}"), self.workspace.patched, level)
            for side in ("base", "candidate", "frozen") for level in ("O0", "O1")
        }
        self.assertCountEqual(self.workspace.preflight_inputs, expected)
        self.assertEqual(self.workspace.timed_inputs, expected)
        self.assertEqual(self.workspace.size_inputs, [("base", self.workspace.patched),
                                                      ("candidate", self.workspace.patched)])
        self.assertEqual(record["branch"], "perf/test")
        self.assertFalse(record["history"]["skipped"])
        [comparison] = record["history"]["comparisons"]
        self.assertEqual(comparison["revision"], self.workspace.revision("best"))
        vm = next(case for case in record["cases"] if case["name"] == "vm")
        base = {key: value for key, value in vm.items() if key != "size"}
        self.assertEqual(comparison["cases"], [base | {"reason": "same images as base"}])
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
        self.assertEqual({key: record["settings"][key] for key in ("cpus", "remeasure_seconds", "quiet_seconds")},
                         {"cpus": 10, "remeasure_seconds": 5, "quiet_seconds": 0})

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

    def test_short_kernel_choice_uses_a_valid_warmup_pair(self):
        # The first warm-up pair runs partly off the CPU and reads a 9 ms kernel. Measured again, it reads
        # 11 ms, so vm keeps the ordinary sample time.
        timing = Timing(kernel={"vm": 9_000_000}, stalled={("candidate", "vm")}, stalled_calls=1)
        timing.on_call = {3: lambda: timing.kernel.update(vm=11_000_000)}
        code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual(report["samples"]["warmup"][0]["excluded"], ["time off the CPU"])
        self.assertEqual(report["settings"]["sample_ms"], {"vm": 0})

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

    def test_identical_base_and_candidate_skip_distinct_history(self):
        self.workspace.same = True
        self.workspace.best = {"vm": "best"}
        timing = Timing(slower={("best", "vm"): -.03}, noise=0)
        code, report = self.run_gate(timing)
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual(timing.calls, [])
        self.assertEqual(report["control"], {"status": "neutral", "reason": "nothing timed"})
        self.assertEqual({case["reason"] for case in report["cases"]}, {"identical images"})
        [path] = self.records()
        record = json.loads(path.read_text())
        self.assertEqual(validate_record(record), [])
        self.assertEqual(record["history"], report["history"])
        self.assertFalse(record["history"]["skipped"])
        [comparison] = record["history"]["comparisons"]
        self.assertEqual(comparison["revision"], self.workspace.revision("best"))
        self.assertEqual(comparison["tree"], self.workspace.measured("best"))
        [case] = comparison["cases"]
        self.assertEqual((case["name"], case["status"], case["reason"], case["valid_layouts"]),
                         ("vm", "neutral", "candidate images match base (no timing)", 0))

    def test_identical_base_and_candidate_use_compile_and_size_verdicts(self):
        self.workspace.same = True
        self.workspace.best = {"vm": "best"}
        self.workspace.text["candidate"] = 980_000
        for compile_ns, expected in ((103_000_000, (4, "compile_slower")), (100_000_000, (10, "size_o1"))):
            with self.subTest(compile_ns=compile_ns):
                self.workspace.compile["candidate"] = compile_ns
                timing = Timing(slower={("best", "vm"): -.03}, noise=0)
                code, report = self.run_gate(timing, "--case", "vm")
                self.assertEqual((code, report["verdict"]), expected)
                self.assertEqual(timing.calls, [])

    def test_one_different_candidate_layout_still_compares_history(self):
        self.workspace.best = {"vm": "best"}
        for changed_layout in (0, LAYOUTS - 1):
            with self.subTest(changed_layout=changed_layout):
                self.workspace.same_candidate = set(range(LAYOUTS)) - {changed_layout}
                timing = Timing(slower={("best", "vm"): -.03}, noise=0)
                code, report = self.run_gate(timing, "--case", "vm")
                self.assertEqual((code, report["verdict"]), (1, "slower"))
                images = report["digests"]["images"]
                self.assertEqual([layout for layout, pair in enumerate(zip(images["base"], images["candidate"]))
                                  if pair[0] != pair[1]], [changed_layout])
                self.assertEqual(report["cases"][0]["status"], "neutral")
                [comparison] = report["history"]["comparisons"]
                [case] = comparison["cases"]
                self.assertEqual((case["first"]["status"], case["status"]), ("slower", "slower"))
                self.assertEqual(timing.calls.count(("best", "vm")), 2 * ROUNDS * LAYOUTS)

    def test_identical_history_cannot_report_a_slowdown(self):
        self.workspace.best = {"vm": "best"}
        self.workspace.same_history = {"best": range(LAYOUTS)}
        timing = Timing(slower={("best", "vm"): -.02})
        code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertNotIn(("best", "vm"), timing.calls)
        self.assertFalse(report["history"]["skipped"])
        comparison, = report["history"]["comparisons"]
        case, = comparison["cases"]
        self.assertEqual((case["status"], case["reason"]), ("neutral", "identical images"))
        self.assertEqual(case["valid_layouts"], 0)

    def test_history_with_base_images_reuses_the_final_base_verdict(self):
        self.workspace.best = {"vm": "best"}
        self.workspace.same_base_history = {"best": range(LAYOUTS)}
        # In the neutral case the first judgement is slower and the retest clears it.
        first_run_only = {("candidate", "vm", layout): [.03] * (ROUNDS + (layout == 0))
                          for layout in range(LAYOUTS)}
        for status, exit_code, timing in (
                ("neutral", 3, Timing(spikes=first_run_only, noise=0)),
                ("faster", 0, Timing(slower={("candidate", "vm"): -.03}, noise=0)),
                ("slower", 1, Timing(slower={("candidate", "vm"): .03}, noise=0)),
                ("unreliable", 2, Timing(kernel={"vm": 900_000}, noise=0))):
            with self.subTest(status=status):
                code, report = self.run_gate(timing, "--case", "vm")
                self.assertEqual((code, report["verdict"]), (exit_code, status))
                [base] = report["cases"]
                [comparison] = report["history"]["comparisons"]
                self.assertEqual(comparison["revision"], self.workspace.revision("best"))
                self.assertEqual(comparison["tree"], self.workspace.measured("best"))
                self.assertEqual(timing.calls.count(("best", "vm")), 0)
                self.assertEqual(base["status"], status)
                passes = 1
                if status != "unreliable":
                    self.assertEqual(base["first"]["status"], "slower" if status == "neutral" else status)
                    passes = 2
                self.assertEqual(timing.calls.count(("candidate", "vm")), 1 + passes * ROUNDS * LAYOUTS)
                expected = {key: value for key, value in base.items() if key != "size"}
                self.assertEqual(comparison["cases"], [expected | {"reason": "same images as base"}])

    def test_history_with_base_images_reuses_the_full_remeasure(self):
        self.workspace.best = {"vm": "best"}
        self.workspace.same_base_history = {"best": range(LAYOUTS)}
        # Two noisy pairs in different layouts force a full remeasure. The later samples agree.
        timing = Timing(spikes={("candidate", "vm", 3): [.15], ("candidate", "vm", 5): [.15]}, noise=0)
        code, report = self.run_gate(timing, "--case", "vm")
        [base] = report["cases"]
        self.assertEqual((base["voided"][0]["status"], base["voided"][0]["reason"]), ("unreliable", "too noisy"))
        self.assertEqual(len(report["samples"]["remeasure"]), 2 * ROUNDS * LAYOUTS)
        [comparison] = report["history"]["comparisons"]
        [history] = comparison["cases"]
        self.assertEqual(history["status"], base["status"])
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        expected = {key: value for key, value in base.items() if key != "size"}
        self.assertEqual(history, expected | {"reason": "same images as base"})
        lines = [line for line in self.output.splitlines() if line.startswith("measured again in full: ")]
        self.assertEqual(lines, ["measured again in full: vm 2"])

    def test_partly_identical_base_images_still_measure_history(self):
        self.workspace.best = {"vm": "best", "sort": "partly-matching"}
        self.workspace.same_base_history = {"best": range(LAYOUTS), "partly-matching": range(LAYOUTS - 1)}
        timing = Timing(slower={("partly-matching", "sort"): -.03}, noise=0)
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        self.assertEqual([case["status"] for case in report["cases"]], ["neutral", "neutral"])
        histories = {case["name"]: case for group in report["history"]["comparisons"] for case in group["cases"]}
        self.assertEqual((histories["vm"]["status"], histories["vm"]["reason"]), ("neutral", "same images as base"))
        self.assertEqual(histories["sort"]["status"], "slower")
        sides = Counter(side for side, _ in timing.calls)
        self.assertEqual(sides["best"], 0)
        self.assertEqual(sides["partly-matching"], 2 * ROUNDS * LAYOUTS)

    def test_measure_identical_measures_history_with_base_images(self):
        self.workspace.best = {"vm": "best"}
        self.workspace.same_base_history = {"best": range(LAYOUTS)}
        timing = Timing(slower={("best", "vm"): -.02}, noise=0)
        code, report = self.run_gate(timing, "--case", "vm", "--measure-identical")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        self.assertEqual(report["cases"][0]["status"], "neutral")
        self.assertEqual(Counter(side for side, _ in timing.calls)["best"], 2 * ROUNDS * LAYOUTS)

    def test_distinct_history_is_still_measured_when_another_image_matches(self):
        self.workspace.best = {"vm": "best", "sort": "partly-matching"}
        self.workspace.same_history = {"best": range(LAYOUTS), "partly-matching": range(LAYOUTS - 1)}
        timing = Timing(slower={("best", "vm"): -.02, ("partly-matching", "sort"): -.03})
        code, report = self.run_gate(timing, "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        histories = {case["name"]: case for group in report["history"]["comparisons"] for case in group["cases"]}
        self.assertEqual((histories["vm"]["status"], histories["vm"]["reason"]), ("neutral", "identical images"))
        self.assertEqual(histories["sort"]["status"], "slower")
        sides = Counter(side for side, _ in timing.calls)
        self.assertEqual(sides["best"], 0)
        self.assertEqual(sides["partly-matching"], 2 * ROUNDS * LAYOUTS)
        self.assertEqual(report["control"]["status"], "neutral")

    def test_measure_identical_also_measures_identical_history(self):
        self.workspace.same = True
        self.workspace.best = {"vm": "best"}
        self.workspace.same_history = {"best": range(LAYOUTS)}
        timing = Timing(slower={("best", "vm"): -.02})
        code, report = self.run_gate(timing, "--case", "vm", "--measure-identical")
        self.assertEqual((code, report["verdict"]), (1, "slower"))
        vm_calls = Counter(side for side, case in timing.calls if case == "vm")
        self.assertEqual(vm_calls, {"base": 1 + ROUNDS * LAYOUTS, "candidate": 1 + 2 * ROUNDS * LAYOUTS,
                                   "best": 2 * ROUNDS * LAYOUTS, "reference": ROUNDS})

    def test_identical_confirmation_cannot_confirm_history_slowdown(self):
        self.workspace.best = {"vm": "best"}
        layouts = self.workspace.layouts

        def match_confirmation(compiler, root, seed, directory):
            if directory.parent.name == "confirm":
                self.workspace.same_history["best"] = range(LAYOUTS)
            return layouts(compiler, root, seed, directory)

        timing = Timing(slower={("best", "vm"): -.02})
        with mock.patch.object(self.workspace, "layouts", side_effect=match_confirmation):
            code, report = self.run_gate(timing, "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual(report["samples"]["confirm"], [])
        case = report["history"]["comparisons"][0]["cases"][0]
        self.assertEqual((case["status"], case["reason"], case["first"]["status"]),
                         ("neutral", "identical images", "slower"))

    def test_compile_slowdown_fails(self):
        self.workspace.compile["candidate"] = 103_000_000
        code, report = self.run_gate(Timing(), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (4, "compile_slower"))

    def test_parallel_compile_slowdown_fails(self):
        self.workspace.jobs = 4
        self.workspace.compile["candidate"] = 103_000_000
        code, report = self.run_gate(Timing(), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (4, "compile_slower"))
        self.assertEqual([len(level["cpu_ns"]["candidate"]) for level in report["compile"]], [COMPILE_ROUNDS] * 2)

    def test_unconfirmed_compile_slowdown_passes(self):
        self.workspace.compile_spike = 2 * COMPILE_ROUNDS
        code, report = self.run_gate(Timing(), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual([level["first"]["status"] for level in report["compile"]], ["slower", "slower"])
        self.assertEqual({level["reason"] for level in report["compile"]}, {"not confirmed"})

    def test_compile_speedup_is_compile_faster(self):
        self.workspace.compile["candidate"] = 97_000_000
        code, report = self.run_gate(Timing(), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (12, "compile_faster"))
        self.assertEqual([(level["status"], level["first"]["status"]) for level in report["compile"]],
                         [("faster", "faster")] * 2)
        self.assertIn("retesting the compile time of -O0, -O1", self.log)
        self.assertIn("compile -O0: faster (single -3.00%", self.output)

    def test_unconfirmed_compile_speedup_is_neutral(self):
        self.workspace.compile_spike = 2 * COMPILE_ROUNDS
        self.workspace.compile_spike_change = -.03
        code, report = self.run_gate(Timing(), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (3, "neutral"))
        self.assertEqual([level["first"]["status"] for level in report["compile"]], ["faster", "faster"])
        self.assertEqual({(level["status"], level["reason"]) for level in report["compile"]}, {("ok", "not confirmed")})

    def test_compile_speedup_at_one_level_and_slowdown_at_the_other_fails(self):
        self.workspace.level_compile = {("candidate", "O0"): 103_000_000, ("candidate", "O1"): 97_000_000}
        code, report = self.run_gate(Timing(), "--case", "vm")
        self.assertEqual((code, report["verdict"]), (4, "compile_slower"))

    def test_runtime_gain_with_a_compile_speedup_is_faster(self):
        self.workspace.compile["candidate"] = 97_000_000
        code, report = self.run_gate(Timing(slower={("candidate", "vm"): -.03}), "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (0, "faster"))

    def test_runtime_slowdown_with_a_compile_speedup_fails(self):
        self.workspace.compile["candidate"] = 97_000_000
        code, report = self.run_gate(Timing(slower={("candidate", "vm"): .03}), "--case", "vm", "--case", "sort")
        self.assertEqual((code, report["verdict"]), (1, "slower"))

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
