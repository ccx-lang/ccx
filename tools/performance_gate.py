#!/usr/bin/env python3
"""Performance gate: judge every workload case of a candidate against its base and the historical best.

Each side is built from a git revision in several code layouts. Every round runs each (case, layout)
unit with its images back to back in a random order, so both sides meet the same host conditions;
several units run at once. A sampler reads the host load throughout: a pair that ran while the host
was busy is measured again in its round, and while the host has no room for a unit the gate waits for
a quiet stretch. A run that cannot finish its pairs within an hour of the first excluded pair or wait
for room stops and names the busiest other processes; it never stops them. The verdict of each case
comes from the spread of its per-layout means; slower and faster verdicts are retested with new
layouts. A comparison too noisy to judge is measured again in full once the host is quiet, and judged on
the new data alone; a flagged environment control has every case measured again. Compile rounds are
units too, and compile time and the compiler's own text size are judged as well. See
docs/ci.md#本机性能门禁.
"""

import argparse
import bisect
from collections import Counter, defaultdict, deque
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import queue
import random
import shutil
from statistics import median
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from datetime import datetime, timezone

from benchmark_loops import EXTENDED_CASES, INTEGER_CASES, build_reference
from benchmark_pair import HostLoad, LinuxLoad, cpu_availability, measurement, memory_reasons, wait_workload
import performance_build as build
from performance_build import FROZEN_REVISION, MODULE_DIRECTIVES, BuildError
import performance_records as records
from performance_verdict import (COMPILE_ROUNDS, EXIT_CODES, LAYOUTS, OUTLIER_PASSES, ROUNDS, confirm, confirm_compile,
                                 judge_case, judge_compile, lone_outlier, overall, percent, size_status, trimmed_mean)

ROOT = Path(__file__).resolve().parent.parent
VARIANT_CASES = (
    ("mm_ikj", "512"), ("mm64_ikj", "512"), ("mm_ijk", "512"), ("floyd", "512"), ("conv2d", "1024"),
    ("mm_five", "384"), ("stencil3d", "128"), ("multi_acc", "2000000"), ("short_inner", "1000000"),
    ("thin1", "10000"), ("thin2", "10000"), ("thin4", "10000"), ("preheader_foreach", "20000"),
    ("preheader_pre", "20000"),
)
AGGREGATE_CASES = (("copy_small", "6000000"), ("copy_large", "3000000"), ("copy_by_value", "1500000"))
GATE_CASES = INTEGER_CASES + EXTENDED_CASES + VARIANT_CASES + AGGREGATE_CASES
SIZES = dict(GATE_CASES)
CONTROL_CASE = ("fib", "34")
SAME_IMAGES_AS_BASE = "same images as base"
MIN_KERNEL_NS = 1_000_000
LEVELS = ("O0", "O1")
METRICS = ("thread_cpu_ns", "cpu_ns", "wall_ns")
LIMITS = {"min_idle": .30, "max_idle_delta": .15, "max_swapins": 128}
# Runs of a kernel shorter than this vary more, so its samples gather runs for longer.
SHORT_KERNEL_NS = 10_000_000
# Allow for process startup and I/O. In the M1 Max measurements accompanying the retry design, four
# concurrent cold compiler builds spent at most 2.6% (12.9 ms) more wall time than CPU time.
OFF_CPU_FRACTION = .05
OFF_CPU_SLACK_NS = 5_000_000
TIMEOUT_SECONDS = 60
RECORD_KEYS = records.REQUIRED
# Once a pair is excluded or the gate waits for room, every unit of the run must have its valid pairs
# within this time.
REMEASURE_SECONDS = 3600
# A gate with no room for a unit starts one again once the host load over this stretch without units of
# the gate leaves room for it.
QUIET_SECONDS = 10
# How often a worker waiting for room or for the sampler looks again.
POLL_SECONDS = .1
# A comparison or compile level still too noisy after the outlier passes is measured again in full, judged on
# the new data alone. A remeasure waits until the host had room for every unit of the gate over this stretch
# without units of the gate: the noise of 2026-12-23 came while the sampler still found room for some units.
REMEASURE_QUIET_SECONDS = 30
# The new verdict stands only once two remeasures in a row are not too noisy and agree. Under noise that
# lasts, a single remeasure whose noise happens to fall under the limit would understate it, and taking the
# first such one would turn hidden slowdowns into neutral verdicts and noise into gains or slowdowns.
# Only a remeasure during which no pair was excluded and the gate never ran fewer units than its jobs counts;
# after this many without two agreeing in a row, the comparison is unreliable. A remeasure that a busy host
# disturbed is repeated once the host is quiet again, within the deadline.
REMEASURE_ATTEMPTS = 4
# A flagged environment control voids the main measurement, which is taken again in full at most this many
# undisturbed times.
CONTROL_RERUNS = 2
# Unreliable reasons that a quieter host may cure.
HOST_REASONS = frozenset({"too few layouts", "too noisy", "not reproduced"})
BUSY_PROCESS_PERCENT = 10
# Units measured at once by default; the host load check counts the gate's own workers as busy.
MAX_JOBS = 4
STACK_PADDING_ENV = "CCX_BENCH_STACK_PAD"
STACK_ALIGNMENT = 16
STACK_POSITIONS = 32
TOOL_FILES = ("tools/performance_gate.py", "tools/performance_build.py", "tools/performance_verdict.py",
              "tools/performance_records.py", "tools/benchmark_pair.py", "tools/benchmark_loops.py")


class GateFailure(Exception):
    pass


class HostBusy(Exception):
    pass


class Pace:
    """How many units the host has room for at once, carried from one measurement to the next of a gate
    run, and the deadline by which the run must have every valid pair once a pair was excluded or the
    gate began to wait for room."""

    def __init__(self, jobs, cpus, seconds, quiet_seconds=QUIET_SECONDS, log=None, clock=time.monotonic):
        self.jobs = self.allowed = jobs
        self.cpus = cpus or os.cpu_count() or 1
        self.quiet_jobs = self.room(1, 0)
        if not self.quiet_jobs:
            raise HostBusy("performance sampling needs at least two CPUs to reserve 30% host idle capacity")
        self.seconds = seconds
        self.quiet_seconds = quiet_seconds
        self.deadline = None
        self.log = log or (lambda message: None)
        self.clock = clock
        # Set when a pair is excluded or the gate runs fewer units than its jobs; a remeasure clears it first.
        self.disturbed = False

    def room(self, idle, units):
        """Units the host had room for over readings that found IDLE of its CPU idle while UNITS of the
        gate ran on average: a reading must keep LIMITS["min_idle"] of the CPU idle, and each unit takes
        one CPU."""
        return max(0, min(self.jobs, math.floor((idle - LIMITS["min_idle"]) * self.cpus + units + 1e-9)))

    def start_deadline(self):
        if self.deadline is None:
            self.deadline = self.clock() + self.seconds

    def wait_for_quiet(self, machine, seconds, window_ms, advice):
        """Wait for a continuous stretch of CPU readings with room for the retry's full concurrency."""
        self.start_deadline()
        quiet_since = self.clock()
        previous = machine.cpu()
        self.log(f"waiting for {seconds:g} seconds of a quiet host before measuring again in full")
        while (remaining := self.deadline - self.clock()) > 0:
            time.sleep(min(max(window_ms, 1) / 1000, remaining))
            ticks = machine.cpu()
            now = self.clock()
            if now >= self.deadline:
                break
            idle = cpu_availability(previous, ticks)["idle"]
            previous = ticks
            if idle is None or self.room(idle, 0) < self.quiet_jobs:
                quiet_since = now
            elif now - quiet_since >= seconds:
                self.allowed = self.quiet_jobs
                self.disturbed = False
                return
        raise HostBusy(f"host busy: no {seconds:g} seconds of a quiet host to measure again in full within "
                       f"{self.seconds / 60:g} minutes of the first exclusion or wait for a quiet host. {advice()}")


class Workspace:
    """The repository, its build cache and the native host."""

    def __init__(self):
        self.root = ROOT
        self.cache = ROOT / "build" / "performance"
        self.target = build.native_target()
        # Darwin may return the same host CPU snapshot throughout a shorter sample.
        # Darwin updates host CPU ticks once a second, so host load is read over windows of units
        # rather than per sample.
        self.min_sample_ms = 200
        self.short_sample_ms = 1200
        self.load_window_ms = 1200 if platform.system() == "Darwin" else 250
        self.jobs = default_jobs(performance_cores())
        self.cpus = os.cpu_count() or 1
        self.remeasure_seconds = REMEASURE_SECONDS
        self.quiet_seconds = QUIET_SECONDS
        self.remeasure_quiet_seconds = REMEASURE_QUIET_SECONDS
        # The revision and measured tree that built each compiler, for build errors.
        self.names = {}

    def machine(self):
        return HostLoad() if platform.system() == "Darwin" else LinuxLoad()

    def new_seed(self):
        return int.from_bytes(os.urandom(4), "big")

    def revision(self, rev):
        return records.git("rev-parse", "--verify", f"{rev}^{{commit}}", repo=self.root)

    def measured(self, rev):
        return records.measured_tree(rev, repo=self.root)

    def content(self):
        return records.content_tree(repo=self.root)

    def branch(self):
        return records.git("branch", "--show-current", repo=self.root)

    def compiler(self, rev):
        # Revisions that differ only in Markdown or performance records share a build.
        tree = self.measured(rev)
        name = f"{rev} ({tree[:12]})"
        compiler = build.build_compiler(tree, self.cache, self.target, name)
        self.names[compiler] = name
        return compiler, build.export_tree(tree, self.cache)

    def named(self, compiler, action, *args, **kwargs):
        """Run ACTION, prefixing a build error with the revision of COMPILER."""
        try:
            return action(*args, **kwargs)
        except BuildError as error:
            raise BuildError(f"{self.names.get(compiler, compiler)}: {error}") from error

    def layouts(self, compiler, compiler_root, seed, directory):
        return self.named(compiler, build.build_layouts, compiler, compiler_root, self.root, self.target, seed,
                          LAYOUTS, directory)

    def migrated_frozen_source(self, tree, patch, digest):
        return build.migrated_frozen_source(tree, patch, digest, self.cache)

    def preflight(self, compiler, compiler_root, source_root, level, directory):
        self.named(compiler, build.build_program, compiler, compiler_root, source_root, self.target,
                   level, directory, timeout=TIMEOUT_SECONDS)

    def text_bytes(self, compiler, compiler_root, source_root, directory):
        return self.named(compiler, build.program_text_bytes, compiler, compiler_root, source_root, self.target,
                          directory, timeout=TIMEOUT_SECONDS)

    def reference(self, compiler, compiler_root, directory):
        return self.named(compiler, build_reference, compiler, self.root, compiler_root, self.target,
                          directory)["image"]

    def compile_sample(self, compiler, compiler_root, source_root, level, directory, machine, timeout, env):
        """Process CPU and elapsed time of one cold build of SOURCE_ROOT's compiler at LEVEL."""
        directory.mkdir(parents=True, exist_ok=True)
        manifest = directory / "program.build"
        if not manifest.is_file():
            bootstrap = Path(source_root) / build.TARGETS[self.target]["bootstrap"]
            manifest.write_text(build.program_manifest(bootstrap, source_root, compiler_root, self.target))
        executable = directory / "ccx"
        if not executable.is_file():
            os.link(compiler, executable)
        output = directory / f"program-{level}"
        output.unlink(missing_ok=True)
        with open(directory / "compile.log", "a") as log:
            start = time.monotonic_ns()
            command = [str(executable), "build", str(manifest), f"-{level}", "-o", str(output)]
            with subprocess.Popen(command, cwd=compiler_root, env=env, stdout=log,
                                  stderr=subprocess.STDOUT) as process:
                try:
                    cpu, _ = wait_workload(process, machine, timeout)
                except subprocess.TimeoutExpired:
                    process.kill()
                    raise
                wall = time.monotonic_ns() - start
        if process.returncode:
            raise BuildError(f"{self.names.get(compiler, compiler)}: -{level} build of migrated frozen source failed, "
                             f"see {directory / 'compile.log'}")
        return {"cpu_ns": cpu, "wall_ns": wall}

    def busy_processes(self, limit=5):
        """The other processes using the most CPU now, as (name, percent); the gate never stops them."""
        try:
            listing = subprocess.run(["ps", "-A", "-o", "pcpu=,pid=,comm="], capture_output=True, text=True,
                                     timeout=10, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        processes = []
        for line in listing.splitlines():
            fields = line.split(None, 2)
            try:
                share, pid = float(fields[0]), int(fields[1])
            except (IndexError, ValueError):
                continue
            if len(fields) == 3 and pid != os.getpid() and share >= BUSY_PROCESS_PERCENT:
                processes.append((os.path.basename(fields[2]), share))
        return sorted(processes, key=lambda process: -process[1])[:limit]

    def history(self, cases):
        try:
            records.git("rev-parse", "--verify", "origin/main^{commit}", repo=self.root)
        except subprocess.CalledProcessError:
            raise BuildError("origin/main is missing; run git fetch origin main") from None
        return records.history_best("origin/main", cases, repo=self.root)


def default_jobs(performance_cores):
    """Units measured at once: half the performance cores, so the host keeps cores for everything else."""
    return max(1, min(MAX_JOBS, performance_cores // 2))


def performance_cores():
    if platform.system() == "Darwin":
        try:
            return int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.perflevel0.physicalcpu"], text=True))
        except (OSError, ValueError, subprocess.CalledProcessError):
            pass
    return os.cpu_count() or 1


def run_jobs(items, jobs, work, stop=None):
    """Call WORK on each of ITEMS from JOBS threads. The first error stops further items and is raised
    once the running items end. An interrupt takes precedence over the errors it causes in workers.
    Nothing starts until every Thread.start has returned, so an interrupt during startup can stop
    the run before any item begins. STOP lets running work know when an interrupt or error arrives."""
    items = iter(items)
    stop = stop or threading.Event()
    lock = threading.Lock()
    errors = []
    go = threading.Event()

    def worker(finished):
        try:
            go.wait()
            while not errors:
                with lock:
                    item = next(items, None)
                if item is None:
                    return
                try:
                    work(item)
                except BaseException as error:
                    errors.append(error)
                    stop.set()
        finally:
            finished.set()

    finished_workers = []
    try:
        for _ in range(jobs):
            finished = threading.Event()
            threading.Thread(target=worker, args=(finished,), daemon=True).start()
            finished_workers.append(finished)
        go.set()
        # Python 3.12 can mark a live worker as stopped when Ctrl-C interrupts Thread.join.
        for finished in finished_workers:
            while not finished.wait(POLL_SECONDS):
                pass
    except KeyboardInterrupt:
        errors.append(KeyboardInterrupt())
        stop.set()
        go.set()
        for finished in finished_workers:
            finished.wait()
        raise
    if errors:
        raise next((error for error in errors if isinstance(error, KeyboardInterrupt)), errors[0])


def off_cpu(sample):
    """Whether SAMPLE's runs spent more time off the CPU than process startup explains."""
    return sample["wall_ns"] - sample["cpu_ns"] > max(OFF_CPU_FRACTION * sample["cpu_ns"], OFF_CPU_SLACK_NS)


def plan_round(units, rng):
    """One round: every (key, labels) unit once, in random unit order and random image order."""
    planned = [(key, tuple(rng.sample(labels, len(labels)))) for key, labels in units]
    rng.shuffle(planned)
    return planned


def stack_padding(seed):
    """Shuffle distinct aligned byte counts without changing the timing order or code layouts."""
    lengths = list(range(0, STACK_POSITIONS * STACK_ALIGNMENT, STACK_ALIGNMENT))
    random.Random(f"{seed}:stack").shuffle(lengths)
    return lengths


def launch_environment(args, position, padding=None):
    if padding is None:
        lengths = getattr(args, "stack_padding", (0,))
        padding = lengths[position % len(lengths)]
    inherited = getattr(args, "environment", os.environ)
    return {**inherited, STACK_PADDING_ENV: "x" * padding}, padding


def measure_units(units, images, rounds, rng, measure, machine, args, checksums=None, sample_ms=None, kept=None,
                  jobs=1, pace=None, run_unit=None):
    """Measure UNITS for ROUNDS rounds; IMAGES maps a label to its image of each layout.

    Up to JOBS units run at once, each in one worker that measures its images back to back, and a round
    ends before the next begins. A sampler thread reads the host CPU ticks every args.load_window_ms. It
    judges each pair by the host load from its last reading before the pair began to its first reading
    begun after the pair ended, and an excluded pair goes back to the end of its round, so that every round
    ends with one valid pair of each unit. After each reading, PACE (shared by the measurements of a gate
    run) takes the number of units the host had room for, adding back the units that ran on average
    since the previous reading; with no room, no unit starts until the readings of a stretch of
    pace.quiet_seconds without units find some. Returns the pairs of every unit key, excluded ones too. CHECKSUMS maps a case to its expected checksum and takes the first checksum of
    a case that it does not hold yet. Each pair is also appended to KEPT as soon as it is measured, so the
    report of an interrupted run keeps it. RUN_UNIT(number, key, order), when given, measures a unit in place
    of running images and returns its pair with the reasons that exclude it."""
    checksums = {} if checksums is None else checksums
    sample_ms = sample_ms or {}
    pace = pace or Pace(jobs, None, REMEASURE_SECONDS)
    results = defaultdict(list)
    cond = threading.Condition()
    state = {"active": 0, "peak": 0, "unit_time": 0, "changed": 0, "error": None}
    # Reading N holds when it began and ended, the host CPU ticks it read in between, and the most and the
    # average number of units of the gate that ran since reading N - 1. Its ticks may be from any moment
    # between its two times.
    begun = [pace.clock()]
    ticks_of = [machine.cpu()]
    times, peaks, units_of = [pace.clock()], [0], [0]
    state["changed"] = times[0]

    def account(now):
        """Add the time since the last change of the number of running units, weighted by that number.
        Read NOW while holding cond so it follows every prior update."""
        state["unit_time"] += state["active"] * (now - state["changed"])
        state["changed"] = now

    queue, pending = deque(), []
    sampling = threading.Event()

    def judge(ticks):
        """Judge the pending pairs that the latest reading, TICKS, ends, and take the room the host has."""
        last = len(times) - 1
        waiting = []
        for pair, start, end in pending:
            if end > begun[last]:
                waiting.append((pair, start, end))
                continue
            idle = cpu_availability(ticks_of[bisect.bisect_right(times, start) - 1], ticks)["idle"]
            pair["window_idle"] = idle
            if idle is None:
                pair["excluded"].append("too few CPU ticks")
            elif idle < LIMITS["min_idle"]:
                pair["excluded"].append("CPU availability")
            if pair["excluded"]:
                queue.append((tuple(pair["unit"]), tuple(pair["order"])))
                pace.start_deadline()
                pace.disturbed = True
        pending[:] = waiting
        if pace.allowed:
            idle = cpu_availability(ticks_of[last - 1], ticks)["idle"]
            if idle is not None:
                pace.allowed = pace.room(idle, units_of[last])
                pace.disturbed |= pace.allowed < pace.quiet_jobs
                if not pace.allowed:
                    pace.log(f"the host is busy; waiting for {pace.quiet_seconds:g} seconds with room for a unit")
        else:
            for first in range(last - 1, -1, -1):
                if peaks[first + 1]:
                    break
                if times[last] - times[first] >= pace.quiet_seconds:
                    idle = cpu_availability(ticks_of[first], ticks)["idle"]
                    pace.allowed = 0 if idle is None else pace.room(idle, 0)
                    if pace.allowed:
                        pace.log(f"the host has room again; measuring {pace.allowed} "
                                 f"unit{'s' if pace.allowed > 1 else ''} at once")
                    break
        if not pace.allowed:
            pace.start_deadline()
            pace.disturbed = True

    def sample():
        try:
            while not sampling.wait(max(args.load_window_ms, 1) / 1000):
                before = pace.clock()
                ticks = machine.cpu()
                with cond:
                    now = pace.clock()
                    account(now)
                    span = now - times[-1]
                    begun.append(before)
                    times.append(now)
                    ticks_of.append(ticks)
                    peaks.append(state["peak"])
                    units_of.append(state["unit_time"] / span if span > 0 else state["peak"])
                    state["peak"] = state["active"]
                    state["unit_time"] = 0
                    judge(ticks)
                    cond.notify_all()
        except BaseException as error:
            with cond:
                state["error"] = error
                cond.notify_all()

    def measure_unit(number, key, order):
        _, case, layout = key
        previous_padding = getattr(args, "repeat_padding", {}).get(key)
        env, padding = launch_environment(args, number * LAYOUTS + layout, previous_padding)
        case_args = SimpleNamespace(**{**vars(args), "min_sample_ms": sample_ms.get(case, args.min_sample_ms),
                                       "env": env})
        first = machine.memory()
        samples = {}
        for label in order:
            image = images[label][layout]
            try:
                sample = measure([str(image), case, SIZES[case], "--thread-cpu"], machine, case_args, METRICS)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                raise GateFailure(f"{case} on {label} layout {layout} failed: {error}") from error
            with cond:
                expected = checksums.setdefault(case, sample["checksum"])
            if any(run["checksum"] != expected for run in sample["runs"]):
                raise GateFailure(f"checksum mismatch in {case} on {label} layout {layout}: "
                                  f"{sample['checksum']} instead of {expected}")
            samples[label] = {key: sample[key] for key in (*METRICS, "idle")}
        last = machine.memory()
        reasons = memory_reasons(samples, first, last, LIMITS)
        if any(sample["thread_cpu_ns"] <= 0 for sample in samples.values()):
            reasons.append("nonpositive benchmark CPU time")
        if any(off_cpu(sample) for sample in samples.values()):
            reasons.append("time off the CPU")
        return {"unit": list(key), "round": number, "order": list(order), "samples": samples,
                "excluded": reasons, "stack_padding_bytes": padding}

    measure_unit = run_unit or measure_unit

    def take(stop):
        """The next unit of the round once the host has room for it, or None when the round is over."""
        while True:
            if state["error"] is not None:
                stop.set()
                raise state["error"]
            if stop.is_set():
                return None
            if pace.deadline is not None and pace.clock() >= pace.deadline:
                stop.set()
                pairs = [pair for unit in results.values() for pair in unit]
                raise HostBusy(f"host busy: the pairs were not all measured within {pace.seconds / 60:g} minutes "
                               f"of the first excluded pair or wait for room ({exclusions(pairs)} pairs excluded)")
            if queue and state["active"] < pace.allowed:
                account(pace.clock())
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
                return queue.popleft()
            if not (queue or state["active"] or pending):
                return None
            cond.wait(POLL_SECONDS)

    def work(number, stop):
        while True:
            with cond:
                item = take(stop)
            if item is None:
                return
            start = pace.clock()
            try:
                pair = measure_unit(number, *item)
            except BaseException:
                with cond:
                    account(pace.clock())
                    state["active"] -= 1
                    stop.set()
                    cond.notify_all()
                raise
            with cond:
                end = pace.clock()
                account(end)
                state["active"] -= 1
                results[item[0]].append(pair)
                if kept is not None:
                    kept.append(pair)
                pending.append((pair, start, end))
                cond.notify_all()

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    try:
        for number in range(rounds):
            queue.extend(plan_round(units, rng))
            stop = threading.Event()
            run_jobs(range(jobs), jobs, lambda _: work(number, stop), stop)
    finally:
        sampling.set()
        sampler.join()
    return results


def ratios(pairs, numerator, denominator):
    return [math.log(pair["samples"][numerator]["thread_cpu_ns"] / pair["samples"][denominator]["thread_cpu_ns"])
            for pair in pairs if not pair["excluded"]]


def judge(results, kind, case, numerator, denominator, shifts):
    """Judge NUMERATOR against DENOMINATOR in one case, with the per-layout data for the record."""
    pairs = [results.get((kind, case, layout), []) for layout in range(LAYOUTS)]
    verdict = judge_case([ratios(layout, numerator, denominator) for layout in pairs])
    default = ratios(pairs[0], numerator, denominator)
    verdict["default_layout_percent"] = percent(trimmed_mean(default)) if default else None
    verdict["layouts"] = [{"shift": shift, "excluded": sum(bool(pair["excluded"]) for pair in layout),
                           "pairs": [[pair["samples"][denominator]["thread_cpu_ns"],
                                      pair["samples"][numerator]["thread_cpu_ns"]]
                                     for pair in layout if not pair["excluded"]]}
                          for shift, layout in zip(shifts, pairs)]
    return verdict


def base_kernel_ns(results, case):
    times = [pair["samples"]["base"]["thread_cpu_ns"] for layout in range(LAYOUTS)
             for pair in results.get(("main", case, layout), [])
             if not pair["excluded"] and "base" in pair["samples"]]
    return median(times) if times else None


def identical_case():
    return {"status": "neutral", "reason": "identical images", "effect_percent": None,
            "low_percent": None, "high_percent": None, "valid_layouts": 0, "layouts": [],
            "layout_sensitive": False}


def file_sha256(path):
    path = Path(path)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def files_digest(paths):
    digest = hashlib.sha256()
    for path in paths:
        digest.update(str(path.relative_to(ROOT)).encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


def tool_info():
    """Digests of the gate tools and of the workload sources the benchmarks take from this tree."""
    workloads = {path for path in (ROOT / "benchmarks").rglob("*") if path.is_file()}
    for manifest in (ROOT / "benchmarks").glob("*.build"):
        for line in manifest.read_text().splitlines():
            fields = line.rstrip().split(maxsplit=2)
            if len(fields) == 3 and fields[0] in MODULE_DIRECTIVES and fields[2].startswith("tests/"):
                workloads.add(ROOT / fields[2])
    workloads = sorted(workloads)
    return {"sha256": files_digest([ROOT / name for name in TOOL_FILES]), "workloads": files_digest(workloads)}


def host_info():
    model = None
    try:
        if platform.system() == "Darwin":
            model = subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.model"], text=True).strip()
        else:
            cpus = Path("/proc/cpuinfo").read_text()
            found = next((line.split(":", 1)[1].strip() for line in cpus.splitlines()
                          if line.startswith(("model name", "Model", "uarch"))), None)
            model = found
    except (OSError, subprocess.CalledProcessError):
        pass
    return {"platform": platform.platform(), "machine": platform.machine(), "model": model}


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def new_run(cache):
    cache.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for number in range(1000):
        run = cache / f"run-{stamp}-{number:03d}"
        try:
            run.mkdir()
        except FileExistsError:
            continue
        sync_directory(cache)
        return run
    raise OSError(f"no free run directory in {cache}")


def write_report(path, report):
    # A run owns this directory. Readers only open report.json, which is replaced after the write.
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(report, indent=1) + "\n")
    with temporary.open("r+b") as stream:
        os.fsync(stream.fileno())
    temporary.replace(path)
    sync_directory(path.parent)


def earlier_attempts(cache, run, base_tree, candidate_tree):
    """Earlier runs in CACHE that measured the same base and candidate trees as RUN, oldest first."""
    attempts = []
    for path in sorted(Path(cache).glob("run-*/report.json")):
        if path.parent.name >= run.name:
            continue
        try:
            report = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(report, dict) or (report.get("base") or {}).get("tree") != base_tree or \
                (report.get("candidate") or {}).get("tree") != candidate_tree:
            continue
        attempts.append({"run": path.parent.name, "arguments": report.get("arguments"),
                         "verdict": report.get("verdict"), "interrupted": report.get("interrupted", False),
                         "record": report.get("record")})
    return attempts


def build_images(workspace, sides, seed, directory, log):
    """Build the layouts of each side (label -> (compiler, root)) with SEED."""
    images, info = {}, {}
    for label, (compiler, root) in sides.items():
        log(f"building {LAYOUTS} layouts of {label}")
        built = workspace.layouts(compiler, root, seed, directory / label.replace(" ", "-"))
        images[label] = [entry["image"] for entry in built]
        info[label] = built
    return images, info


def control_images(base, directory):
    directory.mkdir(parents=True, exist_ok=True)
    copies = []
    for layout, image in enumerate(base):
        copy = directory / f"control-layout-{layout}"
        shutil.copy2(image, copy)
        copies.append(copy)
    return copies


def launch_images(images, directory):
    """Hard-link each layout under an executable path of the same byte length."""
    width = max(len(os.fsencode(image.name)) for layouts in images.values() for image in layouts)
    launch = {}
    index = 0
    for label, layouts in images.items():
        launch[label] = []
        for image in layouts:
            padding = "x" * (width - len(os.fsencode(image.name)))
            path = directory / f"{index:06d}{padding}" / image.name
            path.parent.mkdir(parents=True)
            os.link(image, path)
            launch[label].append(path)
            index += 1
    return launch


def measure_compile(workspace, compilers, frozen_root, directory, rng, log, machine, args, pace, levels=LEVELS,
                    kept=None, jobs=1):
    """Interleaved cold builds of the frozen compiler source: process CPU of each compiler and level.

    Each round builds every compiler back to back in one worker, in a random order, and its times share
    one index. The rounds are units of measure_units with MACHINE, ARGS and PACE: up to JOBS run at once, each
    worker building in directories of its own, and a round built on a busy host, partly off the CPU or under
    memory pressure is built again. Its pairs are appended to KEPT."""
    times = {level: {tree: [None] * COMPILE_ROUNDS for tree in compilers} for level in levels}
    side_directory = {tree: f"compiler-{index:04d}" for index, tree in enumerate(sorted(compilers))}
    slots = queue.SimpleQueue()
    for slot in range(jobs):
        slots.put(slot)

    def build_round(number, key, order):
        _, level, index = key
        env, padding = launch_environment(args, index)
        slot = slots.get()
        try:
            first = machine.memory()
            samples = {}
            for tree in order:
                compiler, root = compilers[tree]
                output = directory / f"job-{slot}" / side_directory[tree]
                timeout = TIMEOUT_SECONDS
                if pace.deadline is not None:
                    timeout = min(timeout, pace.deadline - pace.clock())
                if timeout <= 0:
                    raise HostBusy("host busy: the deadline expired during a frozen compiler round")
                try:
                    samples[tree] = workspace.compile_sample(compiler, root, frozen_root, level, output,
                                                             machine, timeout, env)
                except subprocess.TimeoutExpired as error:
                    if pace.deadline is not None and pace.clock() >= pace.deadline:
                        raise HostBusy("host busy: the deadline expired during a frozen compiler build") from error
                    raise BuildError(f"-{level} frozen compiler build timed out after {timeout:g}s, "
                                     f"see {output / 'compile.log'}") from error
            last = machine.memory()
        finally:
            slots.put(slot)
        reasons = memory_reasons(samples, first, last, LIMITS)
        if any(sample["cpu_ns"] <= 0 for sample in samples.values()):
            reasons.append("nonpositive compiler CPU time")
        if any(off_cpu(sample) for sample in samples.values()):
            reasons.append("time off the CPU")
        return {"unit": list(key), "round": number, "order": list(order), "samples": samples,
                "excluded": reasons, "stack_padding_bytes": padding}

    for level in levels:
        log(f"timing -{level} builds of the frozen compiler")
        units = [(("compile", level, index), tuple(sorted(compilers))) for index in range(COMPILE_ROUNDS)]
        results = measure_units(units, None, 1, rng, None, machine, args, kept=kept, jobs=jobs, pace=pace,
                                run_unit=build_round)
        for (_, _, index), pairs in results.items():
            valid = next(pair for pair in reversed(pairs) if not pair["excluded"])
            for tree in compilers:
                times[level][tree][index] = valid["samples"][tree]["cpu_ns"]
    return times


def compile_verdicts(times, base_tree, candidate_tree, frozen_tree, product_faster):
    verdicts = []
    for level in times:
        candidate = times[level][candidate_tree]
        single = [math.log(c / b) for c, b in zip(candidate, times[level][base_tree])]
        cumulative = [math.log(c / f) for c, f in zip(candidate, times[level][frozen_tree])]
        verdict = judge_compile(level, product_faster, single, cumulative)
        verdict["cpu_ns"] = {"base": times[level][base_tree], "candidate": candidate,
                             "frozen": times[level][frozen_tree]}
        verdicts.append(verdict)
    return verdicts


def exclusions(pairs):
    """How many of PAIRS were excluded, with the number of pairs each reason excluded."""
    reasons = Counter(reason for pair in pairs for reason in dict.fromkeys(pair["excluded"]))
    detail = ", ".join(f"{reason} {count}" for reason, count in reasons.most_common())
    return f"{sum(bool(pair['excluded']) for pair in pairs)} of {len(pairs)}" + (f" ({detail})" if detail else "")


def busy_advice(processes):
    """What to do on a busy host, naming PROCESSES, the busiest other ones; the gate stops none of them."""
    busiest = ", ".join(f"{name} {share:.0f}%" for name, share in processes)
    return ((f"Busiest other processes: {busiest}." if busiest else
             f"No other process uses {BUSY_PROCESS_PERCENT}% of the CPU now.") +
            " The gate leaves other programs running; rerun once the host is quiet.")


def summary(report):
    lines = [f"{'case':<20} {'status':<11} {'effect':>8} {'interval':>19}  reason"]
    for case in report["cases"]:
        effect = "" if case["effect_percent"] is None else f"{case['effect_percent']:+.2f}%"
        bounds = "" if case["low_percent"] is None else f"[{case['low_percent']:+.2f}%, {case['high_percent']:+.2f}%]"
        lines.append(f"{case['name']:<20} {case['status']:<11} {effect:>8} {bounds:>19}  "
                     f"{case.get('reason') or ''}".rstrip())
    for comparison in report["history"]["comparisons"]:
        for case in comparison["cases"]:
            if case["status"] != "neutral":
                reason = f" ({case['reason']})" if case.get("reason") else ""
                lines.append(f"history {comparison['revision'][:12]} {case['name']}: {case['status']}{reason}")
    for level in report["compile"]:
        reason = f", {level['reason']}" if level.get("reason") else ""
        lines.append(f"compile -{level['level']}: {level['status']}{reason} "
                     f"(single {level['single']['effect_percent']:+.2f}%, "
                     f"cumulative {level['cumulative']['effect_percent']:+.2f}%)")
    size = report["size"]
    if size:
        lines.append(f"compiler text: {size['base_bytes']} -> {size['candidate_bytes']} bytes")
    remeasured = [(f"history {case['name']}" if kind == "history" else case["name"], case)
                  for kind, items in (("case", report["cases"]),
                                      ("history", [case for comparison in report["history"]["comparisons"]
                                                   for case in comparison["cases"]]))
                  for case in items if case.get("reason") != SAME_IMAGES_AS_BASE]
    remeasured += [(f"compile -{level['level']}", level) for level in report["compile"]]
    remeasured.append(("control", report["control"]))
    again = [f"{label} {len(verdict['voided'])}" for label, verdict in remeasured if verdict.get("voided")]
    if again:
        lines.append(f"measured again in full: {', '.join(again)}")
    timed = [pair for part in ("main", "remeasure", "rerun", "confirm") for pair in report["samples"].get(part, [])]
    if timed:
        lines.append(f"excluded pairs: {exclusions(timed)}")
    if report["samples"].get("compile"):
        lines.append(f"excluded compile rounds: {exclusions(report['samples']['compile'])}")
    control = report["control"]
    reruns = f", measured every case again {len(control['voided_runs'])} times" if control.get("voided_runs") else ""
    lines.append(f"control: {control['status']}" + (f" ({control['reason']})" if control.get("reason") else "") + reruns)
    if report.get("advice"):
        lines.append(report["advice"])
    lines.append(f"verdict: {report['verdict']} (exit {report['exit_code']})")
    return "\n".join(lines)


def gate(args, workspace, measure, run, report, log):
    names = args.case or [name for name, _ in GATE_CASES]
    cases = [(name, SIZES[name]) for name in names]
    candidate = args.candidate or workspace.content()
    candidate_tree = workspace.measured(candidate)
    base = args.base
    if base is None:
        base = "HEAD"
        if workspace.measured("HEAD") == candidate_tree:
            base = "HEAD^"
    base_tree = workspace.measured(base)
    report["base"] = {"revision": base, "commit": None, "tree": base_tree}
    report["candidate"] = {"revision": args.candidate or "working tree", "tree": candidate_tree}
    # Keep a recoverable report before looking up frozen inputs or starting any builds.
    write_report(run / "report.json", report | {"interrupted": True})

    frozen_tree = workspace.measured(FROZEN_REVISION)
    skip_history = args.skip_history or args.candidate is not None
    report.update(
        branch=workspace.branch(),
        frozen={"commit": FROZEN_REVISION, "tree": frozen_tree},
        history={"skipped": skip_history, "comparisons": []},
    )
    report["base"]["commit"] = workspace.revision(base)
    report["attempts"] = earlier_attempts(workspace.cache, run, base_tree, candidate_tree)
    kept = report["samples"] = {"compile": [], "warmup": [], "main": [], "remeasure": [], "rerun": [], "confirm": []}

    try:
        patch = (workspace.root / build.FROZEN_PATCH).read_bytes()
    except OSError as error:
        raise BuildError(f"cannot read {build.FROZEN_PATCH}: {error}. Update {build.FROZEN_PATCH}") from error
    digest = hashlib.sha256(patch).hexdigest()
    report["frozen"]["patch_sha256"] = digest
    frozen_root = workspace.migrated_frozen_source(frozen_tree, patch, digest)

    history_groups = defaultdict(list)
    if not skip_history:
        for name, rev in workspace.history(names).items():
            if workspace.measured(rev) != base_tree:
                history_groups[rev].append(name)
    history_of = {name: rev for rev, group in history_groups.items() for name in group}

    log("building compilers")
    sides = {"base": workspace.compiler(base), "candidate": workspace.compiler(candidate)}
    frozen = workspace.compiler(FROZEN_REVISION)
    input_compilers = {**sides, "frozen": frozen}
    report["digests"] = {"compilers": {label: file_sha256(compiler) for label, (compiler, _) in
                                       input_compilers.items()}}

    log("checking migrated frozen source")
    size = {"status": None}
    for label, compiler in input_compilers.items():
        for level in LEVELS:
            directory = run / "preflight" / label / level
            try:
                if label in sides and level == "O1":
                    size[f"{label}_bytes"] = workspace.text_bytes(*compiler, frozen_root, directory)
                else:
                    workspace.preflight(*compiler, frozen_root, level, directory)
            except (BuildError, OSError) as error:
                raise BuildError(f"{label} -{level}: migrated frozen source failed: {error}. "
                                 f"Update {build.FROZEN_PATCH}") from error
    report["size"] = size
    base_bytes, candidate_bytes = size["base_bytes"], size["candidate_bytes"]
    history_sides = {rev: workspace.compiler(rev) for rev in history_groups}

    rng = random.Random(workspace.new_seed())
    compilers = {base_tree: sides["base"], candidate_tree: sides["candidate"], frozen_tree: frozen}
    jobs = args.jobs or workspace.jobs
    pace = Pace(jobs, workspace.cpus, workspace.remeasure_seconds, workspace.quiet_seconds, log)
    machine = workspace.machine()
    seed = workspace.new_seed()
    padding = stack_padding(seed)
    measure_args = SimpleNamespace(min_sample_ms=workspace.min_sample_ms, load_window_ms=workspace.load_window_ms,
                                   repetitions=1, thread_cpu=True, timeout=TIMEOUT_SECONDS,
                                   environment=dict(os.environ), stack_padding=padding)
    advice = lambda: busy_advice(workspace.busy_processes())

    def timed_compile(levels):
        try:
            return measure_compile(workspace, compilers, frozen_root, run / "compile", rng, log, machine, measure_args,
                                   pace, levels, kept["compile"], jobs)
        except HostBusy as error:
            raise HostBusy(f"{error}. {advice()}") from error

    report["settings"] = {"layouts": LAYOUTS, "rounds": ROUNDS, "seed": seed, "compile_rounds": COMPILE_ROUNDS,
                          "stack_padding_bytes": padding,
                          "jobs": jobs, "cpus": pace.cpus, "remeasure_jobs": pace.quiet_jobs,
                          "remeasure_seconds": pace.seconds,
                          "quiet_seconds": pace.quiet_seconds,
                          "remeasure_quiet_seconds": workspace.remeasure_quiet_seconds,
                          "remeasure_attempts": REMEASURE_ATTEMPTS, "control_reruns": CONTROL_RERUNS,
                          "target": workspace.target, "min_sample_ms": workspace.min_sample_ms,
                          "load_window_ms": workspace.load_window_ms,
                          "min_kernel_ns": MIN_KERNEL_NS, "timeout_seconds": TIMEOUT_SECONDS}
    times = timed_compile(LEVELS)
    labels = {f"history {rev}": history_sides[rev] for rev in history_groups}
    images, info = build_images(workspace, {**sides, **labels}, seed, run / "layouts", log)
    shifts = [entry["shift"] for entry in info["base"]]
    report["digests"]["images"] = {label: [entry["sha256"] for entry in built] for label, built in info.items()}
    report["layouts"] = {label: [{key: value for key, value in entry.items() if key != "image"} for entry in built]
                         for label, built in info.items()}

    def same_images(layouts, left, right):
        return not args.measure_identical and (
            [entry["sha256"] for entry in layouts[left]] == [entry["sha256"] for entry in layouts[right]])

    identical = same_images(info, "base", "candidate")
    report["settings"]["identical_images"] = identical
    identical_history, history_same_as_base, timed_history = set(), set(), set()
    timed = [] if identical else names
    if identical:
        log("base and candidate images are identical, skipping all runtime measurements")
    else:
        # Reuse the base verdict when the historical reference has the same images.
        identical_history = {rev for rev in history_groups if same_images(info, "candidate", f"history {rev}")}
        history_same_as_base = {rev for rev in history_groups.keys() - identical_history
                                if same_images(info, "base", f"history {rev}")}
        timed_history = {name for name, rev in history_of.items()
                         if rev not in identical_history and rev not in history_same_as_base}
        for rev in history_groups:
            if rev in identical_history:
                log(f"candidate and history {rev[:12]} images are identical; skipping their runtime measurements")
            elif rev in history_same_as_base:
                log(f"history {rev[:12]}: {SAME_IMAGES_AS_BASE}; using the final base verdicts")

    checksums = {}
    runtime_padding = padding

    def timed_units(units, images, rounds, sample_ms, kept, repeat_padding=None):
        settings = SimpleNamespace(**{**vars(measure_args), "stack_padding": runtime_padding,
                                       "repeat_padding": repeat_padding or {}})
        try:
            return measure_units(units, images, rounds, rng, measure, machine, settings, checksums, sample_ms,
                                 kept, jobs, pace)
        except HostBusy as error:
            raise HostBusy(f"{error}. {advice()}") from error

    sample_ms = {}
    if timed:
        images["control"] = control_images(images["base"], run / "layouts" / "control")
        images["reference"] = [workspace.reference(*sides["base"], run / "reference")]
        images = launch_images(images, run / "launch")
        log("warming up")
        warmup = timed_units([(("warmup", name, 0), ("base", "candidate")) for name in timed],
                             images, 1, None, kept["warmup"])
        for name in timed:
            valid = next(pair for pair in warmup[("warmup", name, 0)] if not pair["excluded"])
            kernel = valid["samples"]["base"]["thread_cpu_ns"]
            sample_ms[name] = workspace.short_sample_ms if kernel < SHORT_KERNEL_NS else workspace.min_sample_ms
    report["settings"]["sample_ms"] = sample_ms

    control_key = ("control", CONTROL_CASE[0])
    main_keys = [("main", name) for name in timed]
    main_keys += [("history", name) for name in timed if name in timed_history]
    if timed:
        main_keys.append(control_key)

    def comparison_pair(key):
        kind, name = key
        if key == control_key:
            return "control", "control", "base"
        return "main", "candidate", f"history {history_of[name]}" if kind == "history" else "base"

    def units_for(keys, with_reference=False):
        labels = {}
        for key in keys:
            kind, numerator, denominator = comparison_pair(key)
            labels.setdefault((kind, key[1]), set()).update((numerator, denominator))
        units = []
        for (kind, name), sides in labels.items():
            for layout in range(LAYOUTS):
                reference = {"reference"} if with_reference and kind == "main" and layout == 0 else set()
                units.append(((kind, name, layout), tuple(sorted(sides | reference))))
        return units

    def verdicts(results, shifts, keys):
        found = {}
        for key in keys:
            kind, name = key
            unit, numerator, denominator = comparison_pair(key)
            verdict = judge(results, unit, name, numerator, denominator, shifts)
            if kind != "control":
                # A history-only retry relies on the main pass's minimum duration check
                # when the pair has no baseline image.
                kernel = base_kernel_ns(results, name)
                if kind == "main":
                    verdict["base_kernel_ns"] = kernel
                if kernel is not None and kernel < MIN_KERNEL_NS:
                    verdict |= {"status": "unreliable", "reason": "kernel below 1 ms"}
            found[key] = verdict
        return found

    def remeasured(results, units, images, shifts, keys, samples):
        """Replace a lone outlier pair in a noisy comparison, up to OUTLIER_PASSES times."""
        judged = verdicts(results, shifts, keys)
        labels = dict(units)
        for _ in range(OUTLIER_PASSES):
            again, padding = {}, {}
            for key, verdict in judged.items():
                if verdict["reason"] != "too noisy":
                    continue
                kind, numerator, denominator = comparison_pair(key)
                case = key[1]
                valid = [[pair for pair in results.get((kind, case, layout), []) if not pair["excluded"]]
                         for layout in range(LAYOUTS)]
                found = lone_outlier([ratios(pairs, numerator, denominator) for pairs in valid])
                if found and (kind, case, found[0]) not in again:
                    layout, index = found
                    pair = valid[layout][index]
                    pair["excluded"].append("outlier")
                    unit = (kind, case, layout)
                    again[unit] = labels[unit]
                    padding[unit] = pair["stack_padding_bytes"]
            if not again:
                break
            log(f"measuring {len(again)} outlier pair{'s' if len(again) > 1 else ''} again")
            for key, pairs in timed_units(list(again.items()), images, 1, sample_ms, samples, padding).items():
                results[key].extend(pairs)
            judged = verdicts(results, shifts, keys)
        return judged

    flagged = lambda verdict: verdict["status"] in ("slower", "faster")
    noisy_case = lambda verdict: verdict["status"] == "unreliable" and verdict.get("reason") in HOST_REASONS

    def describe(key):
        if isinstance(key, str):
            return f"compile -{key}"
        kind, name = key
        return {"main": name, "history": f"history {name}", "control": "the control"}[kind]

    def quiet():
        pace.wait_for_quiet(machine, workspace.remeasure_quiet_seconds, workspace.load_window_ms, advice)

    def settle(found, noisy, remeasure):
        """Replace an inconclusive comparison only after two agreeing, undisturbed retries."""
        waiting = {key: [] for key, verdict in found.items() if noisy(verdict)}
        counted = Counter()
        last = {}
        while waiting:
            keys = list(waiting)
            quiet()
            log(f"measuring {', '.join(describe(key) for key in keys)} again in full")
            fresh = remeasure(keys)
            if pace.disturbed:
                log("a busy host disturbed the remeasure, so it does not count")
                for key in keys:
                    waiting[key].append(fresh[key] | {"discarded": "host load"})
                continue
            for key in keys:
                current = fresh[key]
                prior = last.get(key)
                counted[key] += 1
                inconclusive = noisy(current)
                if not inconclusive and prior == current["status"]:
                    found[key] = current | {"voided": [found[key], *waiting.pop(key)]}
                elif counted[key] == REMEASURE_ATTEMPTS:
                    final = current.copy()
                    if not inconclusive:
                        final.update(status="unreliable", reason="not reproduced")
                        if "ok" in final:
                            final["ok"] = False
                    found[key] = final | {"voided": [found[key], *waiting.pop(key)]}
                else:
                    waiting[key].append(current)
                    last[key] = None if inconclusive else current["status"]
        return found

    def comparison_retries(images, shifts, part):
        def remeasure(keys):
            units = units_for(keys)
            fresh = timed_units(units, images, ROUNDS, sample_ms, kept[part])
            return remeasured(fresh, units, images, shifts, keys, kept[part])
        return remeasure

    results, found = {}, {}
    control = {"status": "neutral", "reason": "nothing timed"}
    if timed:
        main_units = units_for(main_keys, with_reference=True)
        log(f"measuring {len(timed)} cases in {LAYOUTS} layouts for {ROUNDS} rounds")
        part = "main"
        results = timed_units(main_units, images, ROUNDS, sample_ms, kept[part])
        remeasure = comparison_retries(images, shifts, "remeasure")
        voided_runs = []
        reruns = 0
        while True:
            found = remeasured(results, main_units, images, shifts, main_keys, kept[part])
            control = settle({control_key: found.pop(control_key)}, noisy_case, remeasure)[control_key]
            if not flagged(control) or reruns == CONTROL_RERUNS:
                break
            voided_runs.append(control)
            part = "rerun"
            while True:
                quiet()
                log(f"the environment control is {control['status']}; measuring every case again in full")
                results = timed_units(main_units, images, ROUNDS, sample_ms, kept[part])
                if not pace.disturbed:
                    break
                voided_runs.append({"discarded": "host load"})
                log("a busy host disturbed the full rerun, so it does not count")
            reruns += 1
        if voided_runs:
            control["voided_runs"] = voided_runs
        if control["status"] == "neutral":
            found = settle(found, noisy_case, remeasure)

    case_verdicts, history_verdicts = {}, {}
    for name in names:
        if identical:
            verdict = identical_case() | {"base_kernel_ns": None}
            reference = []
        else:
            verdict = found[("main", name)]
            reference = ratios(results.get(("main", name, 0), []), "candidate", "reference")
        verdict["reference_percent"] = percent(trimmed_mean(reference)) if reference else None
        case_verdicts[name] = verdict
        if identical and name in history_of:
            history_verdicts[name] = identical_case() | {"reason": "candidate images match base (no timing)"}
        elif name in timed_history:
            history_verdicts[name] = found[("history", name)]
        elif history_of.get(name) in identical_history:
            history_verdicts[name] = identical_case()

    retest = [key for key in found if flagged(found[key])] if control["status"] == "neutral" else []
    if retest:
        second_seed = workspace.new_seed()
        report["settings"]["confirmation_seed"] = second_seed
        runtime_padding = stack_padding(second_seed)
        report["settings"]["confirmation_stack_padding_bytes"] = runtime_padding
        log(f"retesting {len({name for _, name in retest})} cases on new layouts")
        second_labels = {f"history {history_of[name]}": history_sides[history_of[name]]
                         for kind, name in retest if kind == "history"}
        second_images, second_info = build_images(workspace, {**sides, **second_labels}, second_seed,
                                                  run / "confirm", log)
        second_shifts = [entry["shift"] for entry in second_info["base"]]
        checked = {key: identical_case() for key in retest if same_images(second_info, *comparison_pair(key)[1:])}
        differing = [key for key in retest if key not in checked]
        if differing:
            second_images = launch_images(second_images, run / "confirm-launch")
            second_units = units_for(differing)
            second = timed_units(second_units, second_images, ROUNDS, sample_ms, kept["confirm"])
            measured = remeasured(second, second_units, second_images, second_shifts, differing, kept["confirm"])
            checked.update(settle(measured, noisy_case, comparison_retries(second_images, second_shifts, "confirm")))
        for kind, name in retest:
            verdicts_of_kind = case_verdicts if kind == "main" else history_verdicts
            first = verdicts_of_kind[name]
            second_verdict = checked[(kind, name)]
            confirmed = confirm(first, second_verdict)
            if second_verdict.get("reason") == "identical images":
                confirmed["reason"] = second_verdict["reason"]
            if kind == "main":
                confirmed["reference_percent"] = first["reference_percent"]
            verdicts_of_kind[name] = confirmed

    for name, rev in history_of.items():
        if rev in history_same_as_base:
            history_verdicts[name] = case_verdicts[name] | {"reason": SAME_IMAGES_AS_BASE}

    report["cases"] = [{"name": name, "size": size, **case_verdicts[name]} for name, size in cases]
    report["control"] = control
    report["history"]["comparisons"] = [
        {"revision": workspace.revision(rev), "tree": workspace.measured(rev),
         "cases": [{"name": name, **history_verdicts[name]} for name in group]}
        for rev, group in history_groups.items()]
    product_faster = any(case["status"] == "faster" for case in report["cases"])

    def remeasure_compile(levels):
        fresh = timed_compile([level for level in LEVELS if level in levels])
        return {level["level"]: level for level in
                compile_verdicts(fresh, base_tree, candidate_tree, frozen_tree, product_faster)}

    noisy_level = lambda verdict: verdict["status"] == "unreliable"
    levels = {level["level"]: level for level in
              compile_verdicts(times, base_tree, candidate_tree, frozen_tree, product_faster)}
    levels = settle(levels, noisy_level, remeasure_compile)
    flagged_levels = [level for level, verdict in levels.items() if flagged(verdict)]
    if flagged_levels:
        log(f"retesting the compile time of {', '.join('-' + level for level in flagged_levels)}")
        retested = settle(remeasure_compile(flagged_levels), noisy_level, remeasure_compile)
        levels = {level: confirm_compile(verdict, retested[level]) if level in retested else verdict
                  for level, verdict in levels.items()}
    report["compile"] = list(levels.values())
    report["size"]["status"] = size_status(base_bytes, candidate_bytes, all(level["ok"] for level in report["compile"]))
    history_items = [case for comparison in report["history"]["comparisons"] for case in comparison["cases"]]
    if (control["status"] != "neutral" or any(level["status"] == "unreliable" for level in report["compile"]) or
            any(item.get("reason") in HOST_REASONS for item in [*report["cases"], *history_items])):
        report["advice"] = busy_advice(workspace.busy_processes())
    return overall(report["cases"], history_items, control, report["compile"], report["size"]["status"])


def positive_integer(text):
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return value


def main(argv=None, measure=measurement, workspace=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="base revision (HEAD, or HEAD^ when the working tree matches HEAD)")
    parser.add_argument("--candidate", help="candidate revision (the working tree by default)")
    parser.add_argument("--case", action="append", choices=list(SIZES), help="measure only this case")
    parser.add_argument("--measure-identical", action="store_true",
                        help="time comparisons separately even when candidate, base or history images match")
    parser.add_argument("--jobs", type=positive_integer,
                        help="units measured at once (half the performance cores, at most 4, by default)")
    parser.add_argument("--skip-history", action="store_true",
                        help="skip the comparison with the latest recorded gain of each case on origin/main")
    args = parser.parse_args(argv)
    workspace = workspace or Workspace()
    run = new_run(workspace.cache)
    log = lambda message: print(f"performance: {message}", file=sys.stderr, flush=True)
    report = {"schema": records.SCHEMA, "verdict": None, "exit_code": None, "branch": None,
              "started": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "time": None,
              "host": host_info(), "tool": tool_info(), "settings": {}, "cases": [], "control": {},
              "history": {"skipped": True, "comparisons": []}, "compile": [], "size": {}, "digests": {},
              "layouts": {}, "attempts": [], "arguments": list(argv if argv is not None else sys.argv[1:]),
              "samples": {}, "interrupted": False, "error": None, "advice": None, "record": None}
    report_path = run / "report.json"
    log(f"report: {report_path}")
    try:
        verdict = gate(args, workspace, measure, run, report, log)
    except KeyboardInterrupt:
        report["interrupted"] = True
        write_report(report_path, report)
        log("interrupted; no record was written")
        return 130
    except (BuildError, GateFailure, HostBusy, subprocess.CalledProcessError, OSError, ValueError) as error:
        verdict = "failed" if isinstance(error, GateFailure) else "unreliable"
        report |= {"verdict": verdict, "exit_code": EXIT_CODES[verdict], "error": str(error)}
        write_report(report_path, report)
        log(f"{verdict}: {error}")
        return EXIT_CODES[verdict]
    report |= {"verdict": verdict, "exit_code": EXIT_CODES[verdict],
               "time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if args.candidate is None and not args.case:
        record = {key: report[key] for key in RECORD_KEYS}
        problems = records.validate_record(record)
        if problems:
            report["error"] = "record not written: " + "; ".join(problems)
        else:
            path = records.write_record(record, workspace.root)
            report["record"] = str(path.relative_to(workspace.root))
    write_report(report_path, report)
    print(summary(report))
    if report["record"]:
        print(f"record: {report['record']}")
    elif report["error"]:
        print(report["error"])
    return report["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
