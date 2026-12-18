#!/usr/bin/env python3
"""Compare native benchmark programs with interleaved timing and matched inputs."""

import argparse
from contextlib import nullcontext
import ctypes
from ctypes import wintypes
import hashlib
import json
from math import comb, isfinite
import os
from pathlib import Path
import platform
import re
import shutil
from statistics import median
import subprocess
from tempfile import TemporaryFile
from time import monotonic, perf_counter_ns, sleep


MEMORY_KEYS = ("Pageouts", "Swapins", "Swapouts")
HOST_CPU_LOAD_INFO = 3
CPU_IDLE = 2


class HostLoad:
    def __init__(self):
        self.lib = ctypes.CDLL(None)
        self.lib.mach_host_self.restype = ctypes.c_uint
        self.lib.host_statistics.argtypes = (
            ctypes.c_uint, ctypes.c_int, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_uint)
        )
        self.host = self.lib.mach_host_self()

    def cpu(self):
        ticks = (ctypes.c_int * 4)()
        count = ctypes.c_uint(len(ticks))
        if self.lib.host_statistics(self.host, HOST_CPU_LOAD_INFO, ticks, ctypes.byref(count)) or count.value != 4:
            raise OSError("host_statistics did not return the four CPU tick counters")
        return list(ticks)

    def memory(self):
        pages = subprocess.check_output(["/usr/bin/vm_stat"], text=True)
        pressure = subprocess.check_output(
            ["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"], text=True
        )
        return {key: int(re.search(rf"^{key}:\s+(\d+)\.", pages, re.M)[1])
                for key in MEMORY_KEYS} | {"pressure": int(pressure)}


class LinuxLoad:
    def cpu(self):
        _, user, nice, system, idle, wait, irq, softirq, steal, *_ = Path("/proc/stat").read_text().splitlines()[0].split()
        return [int(user) + int(nice), int(system) + int(irq) + int(softirq), int(idle), int(wait) + int(steal)]

    def memory(self):
        pages = dict(line.split() for line in Path("/proc/vmstat").read_text().splitlines())
        snapshot = {"Swapins": int(pages["pswpin"]), "Swapouts": int(pages["pswpout"])}
        psi = Path("/proc/pressure/memory")
        if psi.is_file():
            full_stall = re.search(r"^full .*\btotal=(\d+)$", psi.read_text(), re.M)
            if full_stall:
                snapshot["memory_full_us"] = int(full_stall[1])
        return snapshot


class WindowsMemoryStatus(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("memory_load", wintypes.DWORD),
                ("total_phys", ctypes.c_uint64), ("avail_phys", ctypes.c_uint64),
                ("total_pagefile", ctypes.c_uint64), ("avail_pagefile", ctypes.c_uint64),
                ("total_virtual", ctypes.c_uint64), ("avail_virtual", ctypes.c_uint64),
                ("avail_extended_virtual", ctypes.c_uint64)]


class WindowsProcessMemory(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("page_fault_count", wintypes.DWORD),
                ("peak_working_set", ctypes.c_size_t), ("working_set", ctypes.c_size_t),
                ("peak_paged_pool", ctypes.c_size_t), ("paged_pool", ctypes.c_size_t),
                ("peak_nonpaged_pool", ctypes.c_size_t), ("nonpaged_pool", ctypes.c_size_t),
                ("pagefile_use", ctypes.c_size_t), ("peak_pagefile_use", ctypes.c_size_t)]


class WindowsLoad:
    def __init__(self):
        self.lib = ctypes.WinDLL("kernel32", use_last_error=True)
        filetime = ctypes.POINTER(wintypes.FILETIME)
        self.lib.GetSystemTimes.argtypes = (filetime, filetime, filetime)
        self.lib.GetProcessTimes.argtypes = (wintypes.HANDLE, filetime, filetime, filetime, filetime)
        self.lib.GlobalMemoryStatusEx.argtypes = (ctypes.POINTER(WindowsMemoryStatus),)
        self.lib.K32GetProcessMemoryInfo.argtypes = (
            wintypes.HANDLE, ctypes.POINTER(WindowsProcessMemory), wintypes.DWORD
        )

    @staticmethod
    def ticks(value):
        return (value.dwHighDateTime << 32) | value.dwLowDateTime

    def cpu(self):
        idle, kernel, user = (wintypes.FILETIME() for _ in range(3))
        if not self.lib.GetSystemTimes(idle, kernel, user):
            raise ctypes.WinError(ctypes.get_last_error())
        return [self.ticks(user), self.ticks(kernel) - self.ticks(idle), self.ticks(idle), 0]

    def memory(self):
        status = WindowsMemoryStatus()
        status.length = ctypes.sizeof(status)
        if not self.lib.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise ctypes.WinError(ctypes.get_last_error())
        return {"memory_load_percent": status.memory_load, "available_physical_bytes": status.avail_phys}

    def process_usage(self, process):
        # CPython's Windows Popen retains the process handle after wait().
        handle = int(process._handle)
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not self.lib.GetProcessTimes(handle, created, exited, kernel, user):
            raise ctypes.WinError(ctypes.get_last_error())
        memory = WindowsProcessMemory()
        memory.size = ctypes.sizeof(memory)
        if not self.lib.K32GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.size):
            raise ctypes.WinError(ctypes.get_last_error())
        return (self.ticks(kernel) + self.ticks(user)) * 100, memory.peak_working_set


def wait_workload(process, machine, timeout):
    if isinstance(machine, WindowsLoad):
        process.wait(timeout=timeout)
        return machine.process_usage(process)
    if timeout is None:
        _, status, usage = os.wait4(process.pid, 0)
    else:
        deadline = monotonic() + timeout
        while True:
            pid, status, usage = os.wait4(process.pid, os.WNOHANG)
            if pid:
                break
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, timeout)
            sleep(min(remaining, .001))
    process.returncode = os.waitstatus_to_exitcode(status)
    return round((usage.ru_utime + usage.ru_stime) * 1e9), usage.ru_maxrss


def run_workload(command, machine, thread_cpu, timeout=None):
    start = perf_counter_ns()
    # With a deadline, collect stdout without blocking before the child is reaped.
    with (TemporaryFile() if timeout is not None else nullcontext()) as capture:
        with subprocess.Popen(command, stdout=capture if capture is not None else subprocess.PIPE) as process:
            if capture is None:
                raw_checksum = process.stdout.read()
            try:
                cpu, max_rss = wait_workload(process, machine, timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
            wall = perf_counter_ns() - start
            if capture is not None:
                capture.seek(0)
                raw_checksum = capture.read()
            if process.returncode:
                raise subprocess.CalledProcessError(process.returncode, process.args, raw_checksum)
    fields = raw_checksum.split()
    if len(fields) != (2 if thread_cpu else 1):
        raise ValueError(f"unexpected benchmark output from {command}")
    result = {
        "checksum": int(fields[0]),
        "cpu_ns": cpu,
        "wall_ns": wall,
        "max_rss": max_rss,
    }
    if thread_cpu:
        result["thread_cpu_ns"] = int(fields[1])
        if result["thread_cpu_ns"] < 0:
            raise ValueError(f"negative thread CPU duration from {command}")
    return result


def cpu_availability(before, after):
    ticks = [(end - start) & 0xffffffff for start, end in zip(before, after)]
    return {"idle": ticks[CPU_IDLE] / sum(ticks) if sum(ticks) else None, "cpu_ticks": ticks}


def measurement(command, machine, args, metrics):
    cpu_before = machine.cpu()
    until = perf_counter_ns() + args.min_sample_ms * 1_000_000
    runs = []
    while len(runs) < args.repetitions or perf_counter_ns() < until:
        runs.append(run_workload(command, machine, args.thread_cpu, getattr(args, "timeout", None)))
    cpu_after = machine.cpu()
    return {
        "checksum": runs[0]["checksum"],
        **{key: round(sum(run[key] for run in runs) / len(runs)) for key in metrics},
        "max_rss": max(run["max_rss"] for run in runs),
        **cpu_availability(cpu_before, cpu_after),
        "runs": runs,
    }


def file_info(path):
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def excluded(samples, first, last, limits):
    reasons = []
    idle = [sample["idle"] for sample in samples.values()]
    if None in idle:
        reasons.append("too few CPU ticks")
    elif min(idle) < limits["min_idle"] or max(idle) - min(idle) > limits["max_idle_delta"]:
        reasons.append("CPU availability")
    if "memory_load_percent" in first:
        if max(first["memory_load_percent"], last["memory_load_percent"]) >= limits["max_memory_load_percent"]:
            reasons.append("memory pressure")
        if any(not sample.get("thread_cpu_ns", sample["cpu_ns"]) for sample in samples.values()):
            reasons.append("too few benchmark CPU ticks")
    elif (first.get("pressure", 1) != 1 or last.get("pressure", 1) != 1 or
          any(last.get(key) != first.get(key) for key in ("Pageouts", "Swapouts", "memory_full_us")) or
          last["Swapins"] - first["Swapins"] > limits["max_swapins"]):
        reasons.append("memory pressure")
    return reasons


def resolve_runner(name):
    if not name:
        return None
    executable = shutil.which(name)
    if not executable:
        raise ValueError(f"benchmark runner not found: {name}")
    return Path(executable).resolve(strict=True)


def add_regression_options(parser):
    parser.add_argument("--max-slowdown-percent", type=float, metavar="PERCENT",
                        help="enable the per-case regression gate using this slowdown budget")
    parser.add_argument("--min-pairs", type=int, default=7, help="minimum valid CPU-time pairs for the gate")
    parser.add_argument("--timeout", type=float, metavar="SECONDS",
                        help="limit each workload execution (60 seconds for the gate by default)")


def validate_regression_options(args, parser):
    budget = args.max_slowdown_percent
    if budget is not None and (not isfinite(budget) or budget < 0 or not 5 <= args.min_pairs <= args.runs):
        parser.error("the gate requires a finite nonnegative budget and 5 <= --min-pairs <= --runs")
    if args.timeout is not None and (not isfinite(args.timeout) or args.timeout <= 0):
        parser.error("--timeout must be finite and positive")
    if args.timeout is None and budget is not None:
        args.timeout = 60


def sign_probability(count, total):
    """One-sided exact binomial probability for consistent timed differences."""
    return sum(comb(total, i) for i in range(count, total + 1)) / (1 << total)


def assess_regression(samples, metric, budget, min_pairs):
    ratios = [row["after"][metric] / row["before"][metric] for row in samples
              if all(sample[metric] > 0 for sample in row.values())]
    limit = 1 + budget / 100
    slower = sum(ratio > limit for ratio in ratios)
    faster = sum(ratio < limit for ratio in ratios)
    result = {"status": "inconclusive", "valid_pairs": len(ratios), "budget_percent": budget,
              "above_budget": slower, "below_budget": faster,
              "median_change_percent": (median(ratios) - 1) * 100 if ratios else None}
    if len(ratios) >= min_pairs:
        if sign_probability(slower, len(ratios)) <= .05:
            result["status"] = "regression"
        elif sign_probability(faster, len(ratios)) <= .05:
            result["status"] = "within_budget"
    return result


def gate_exit(cases):
    outcomes = {case["gate"]["status"] for case in cases}
    if "regression" in outcomes:
        return 1
    return 2 if "inconclusive" in outcomes else 0


def sample_order(labels, number):
    if len(labels) == 2:
        return labels if number % 2 == 0 else labels[::-1]
    group, offset = divmod(number, len(labels))
    order = labels if group % 2 == 0 else labels[::-1]
    return order[offset:] + order[:offset]


def measure_pairs(paths, args, metadata):
    runner = resolve_runner(args.runner)
    limits = {key: getattr(args, key) for key in ("min_idle", "max_idle_delta", "max_swapins")}
    system = platform.system()
    if system == "Windows":
        limits["max_memory_load_percent"] = 90
    metrics = ("thread_cpu_ns", "cpu_ns", "wall_ns") if args.thread_cpu else ("cpu_ns", "wall_ns")
    gate_metric = metrics[0]
    budget = getattr(args, "max_slowdown_percent", None)
    timeout = getattr(args, "timeout", None)
    report = metadata | {
        "host": platform.platform(),
        "images": {key: file_info(path) for key, path in paths.items()},
        "runner": file_info(runner) if runner else None,
        "max_rss_unit": "KiB" if system == "Linux" else "bytes",
        "clock": "thread_cpu" if args.thread_cpu else "process_cpu",
        "limits": limits,
        "runs": args.runs,
        "repetitions": args.repetitions,
        "min_sample_ms": args.min_sample_ms,
        "cases": [],
    }
    if budget is not None:
        report["gate"] = {"metric": gate_metric, "budget_percent": budget, "min_pairs": args.min_pairs}
    if timeout is not None:
        report["timeout_seconds"] = timeout
    machine = {"Darwin": HostLoad, "Linux": LinuxLoad, "Windows": WindowsLoad}[system]()
    report_path = args.output / "report.json"
    prefix = [runner] if runner else []
    timing_option = ["--thread-cpu"] if args.thread_cpu else []
    labels = tuple(paths)
    for name, size in args.case:
        result = {"name": name, "size": size, "checksum": None, "pairs": []}
        report["cases"].append(result)
        for number in range(args.runs + 1):
            order = sample_order(labels, number)
            first = machine.memory()
            samples = {}
            pair = {"order": order, "samples": samples, "memory_before": first}
            result["pairs"].append(pair)
            for key in order:
                try:
                    samples[key] = measurement([*prefix, paths[key], name, size, *timing_option], machine, args, metrics)
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    pair["failure"] = {"variant": key, "message": str(error)}
                    pair["excluded"] = ["workload execution failed"]
                    if budget is not None:
                        report["gate"]["exit_code"] = 1
                    report_path.write_text(json.dumps(report, indent=2) + "\n")
                    raise
            last = machine.memory()
            reasons = excluded(samples, first, last, limits)
            if budget is not None and any(sample[gate_metric] <= 0 for sample in samples.values()):
                reasons.append("nonpositive benchmark CPU time")
            if number == 0:
                reasons.append("warmup")
                result["checksum"] = samples["before"]["checksum"]
            expected = result["checksum"]
            if any(run["checksum"] != expected for sample in samples.values() for run in sample["runs"]):
                reasons.append("checksum mismatch")
            pair.update(excluded=reasons, memory_after=last)
            if "checksum mismatch" in reasons and budget is not None:
                report["gate"]["exit_code"] = 1
            report_path.write_text(json.dumps(report, indent=2) + "\n")
            if "checksum mismatch" in reasons:
                raise ValueError(f"{name} {size}: inconsistent checksum, see {report_path}")
        accepted = [row["samples"] for row in result["pairs"] if not row["excluded"]]
        result["accepted_pairs"] = len(accepted)
        result["summary"] = {}
        print(f"{name} {size}: {len(accepted)}/{args.runs} pairs, checksum {expected}", flush=True)
        if accepted:
            for key in metrics:
                first, last = (median(row[label][key] for row in accepted) for label in ("before", "after"))
                delta = median(row["after"][key] - row["before"][key] for row in accepted)
                summary = {"before": first, "after": last, "paired_delta": delta}
                result["summary"][key] = summary
                print(f"  median {key}: {first:g} -> {last:g} (paired delta {delta:+g})", flush=True)
                if "reference" in paths:
                    summary["reference"] = median(row["reference"][key] for row in accepted)
                    c_pairs = [row for row in accepted if row["reference"][key] > 0]
                    if c_pairs:
                        summary["before_over_c"] = median(row["before"][key] / row["reference"][key] for row in c_pairs)
                        summary["after_over_c"] = median(row["after"][key] / row["reference"][key] for row in c_pairs)
                        print(f"  {key} relative to C: {summary['before_over_c']:.3f}x -> "
                              f"{summary['after_over_c']:.3f}x", flush=True)
        if budget is not None:
            result["gate"] = decision = assess_regression(accepted, gate_metric, budget, args.min_pairs)
            delta = decision["median_change_percent"]
            change = "unavailable" if delta is None else f"{delta:+.2f}%"
            print(f"  {decision['status']}: {gate_metric} {change}, {decision['valid_pairs']} valid pairs", flush=True)
        report_path.write_text(json.dumps(report, indent=2) + "\n")
    if budget is not None:
        result = gate_exit(report["cases"])
        report["gate"]["exit_code"] = result
        report_path.write_text(json.dumps(report, indent=2) + "\n")
        return result
    return 0


def case_arg(arg):
    name, _, size = arg.partition("=")
    if not name or not size.isascii() or not size.isdecimal():
        raise argparse.ArgumentTypeError("use NAME=SIZE with a nonnegative decimal size")
    return name, size


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("output", type=Path, help="new directory for the JSON report")
    parser.add_argument("--reference", type=Path, help="optional C executable that accepts the same inputs")
    parser.add_argument("--case", action="append", type=case_arg, required=True, metavar="NAME=SIZE")
    parser.add_argument("--input", action="append", type=Path, default=[], help="hash a build input or compiler")
    parser.add_argument("--runner", help="executable to run the benchmark image, for example qemu-riscv64")
    parser.add_argument("--thread-cpu", action="store_true", help="read thread CPU nanoseconds from the benchmark")
    parser.add_argument("--runs", type=int, default=9, help="pairs per case after one warmup pair")
    parser.add_argument("--repetitions", type=int, default=1, help="executions per side in each pair")
    parser.add_argument("--min-sample-ms", type=int, default=0, help="minimum batch duration per side in each pair")
    parser.add_argument("--min-idle", type=float, default=.30)
    parser.add_argument("--max-idle-delta", type=float, default=.15)
    parser.add_argument("--max-swapins", type=int, default=128)
    add_regression_options(parser)
    args = parser.parse_args()
    validate_regression_options(args, parser)
    if platform.system() not in {"Darwin", "Linux", "Windows"}:
        parser.error("host pressure collection requires macOS, Linux or Windows")
    if not (args.runs > 0 and args.repetitions > 0 and args.min_sample_ms >= 0 and
            0 <= args.min_idle <= 1 and 0 <= args.max_idle_delta <= 1 and args.max_swapins >= 0):
        parser.error("invalid pair count or pressure limit")
    try:
        paths = {key: getattr(args, key).resolve(strict=True) for key in ("before", "after")}
        if args.reference:
            paths["reference"] = args.reference.resolve(strict=True)
        metadata = {"inputs": [file_info(path.resolve(strict=True)) for path in args.input]}
        args.output.mkdir(parents=True)
        return measure_pairs(paths, args, metadata)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
