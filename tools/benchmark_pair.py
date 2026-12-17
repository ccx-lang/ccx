#!/usr/bin/env python3
"""Run two native benchmark programs with alternating order and matched inputs."""

import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
from statistics import median
import subprocess
from time import perf_counter_ns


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


def run_workload(command, machine, thread_cpu):
    start = perf_counter_ns()
    process = subprocess.Popen(command, stdout=subprocess.PIPE)
    with process.stdout as output:
        raw_checksum = output.read()
    windows = isinstance(machine, WindowsLoad)
    if windows:
        process.wait()
    else:
        _, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
    wall = perf_counter_ns() - start
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, process.args, raw_checksum)
    if windows:
        cpu, max_rss = machine.process_usage(process)
    else:
        cpu = round((usage.ru_utime + usage.ru_stime) * 1e9)
        max_rss = usage.ru_maxrss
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
        runs.append(run_workload(command, machine, args.thread_cpu))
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


def measure_pairs(paths, args, metadata):
    runner = resolve_runner(args.runner)
    limits = {key: getattr(args, key) for key in ("min_idle", "max_idle_delta", "max_swapins")}
    system = platform.system()
    if system == "Windows":
        limits["max_memory_load_percent"] = 90
    metrics = ("thread_cpu_ns", "cpu_ns", "wall_ns") if args.thread_cpu else ("cpu_ns", "wall_ns")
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
    machine = {"Darwin": HostLoad, "Linux": LinuxLoad, "Windows": WindowsLoad}[system]()
    report_path = args.output / "report.json"
    prefix = [runner] if runner else []
    timing_option = ["--thread-cpu"] if args.thread_cpu else []
    labels = tuple(paths)
    for name, size in args.case:
        result = {"name": name, "size": size, "checksum": None, "pairs": []}
        report["cases"].append(result)
        for number in range(args.runs + 1):
            order = labels if number % 2 == 0 else labels[::-1]
            first = machine.memory()
            samples = {key: measurement([*prefix, paths[key], name, size, *timing_option], machine, args, metrics)
                       for key in order}
            last = machine.memory()
            reasons = excluded(samples, first, last, limits)
            if number == 0:
                reasons.append("warmup")
                result["checksum"] = samples["before"]["checksum"]
            expected = result["checksum"]
            if any(run["checksum"] != expected for sample in samples.values() for run in sample["runs"]):
                reasons.append("checksum mismatch")
            result["pairs"].append({
                "order": order, "samples": samples, "excluded": reasons,
                "memory_before": first, "memory_after": last,
            })
            report_path.write_text(json.dumps(report, indent=2) + "\n")
            if "checksum mismatch" in reasons:
                raise ValueError(f"{name} {size}: inconsistent checksum, see {report_path}")
        accepted = [row["samples"] for row in result["pairs"] if not row["excluded"]]
        result["accepted_pairs"] = len(accepted)
        result["summary"] = {}
        print(f"{name} {size}: {len(accepted)}/{args.runs} pairs, checksum {expected}", flush=True)
        if accepted:
            for key in metrics:
                first, last = (median(row[label][key] for row in accepted) for label in labels)
                delta = median(row["after"][key] - row["before"][key] for row in accepted)
                result["summary"][key] = {"before": first, "after": last, "paired_delta": delta}
                print(f"  median {key}: {first:g} -> {last:g} (paired delta {delta:+g})", flush=True)
        report_path.write_text(json.dumps(report, indent=2) + "\n")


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
    args = parser.parse_args()
    if platform.system() not in {"Darwin", "Linux", "Windows"}:
        parser.error("host pressure collection requires macOS, Linux or Windows")
    if not (args.runs > 0 and args.repetitions > 0 and args.min_sample_ms >= 0 and
            0 <= args.min_idle <= 1 and 0 <= args.max_idle_delta <= 1 and args.max_swapins >= 0):
        parser.error("invalid pair count or pressure limit")
    try:
        paths = {key: getattr(args, key).resolve(strict=True) for key in ("before", "after")}
        metadata = {"inputs": [file_info(path.resolve(strict=True)) for path in args.input]}
        args.output.mkdir(parents=True)
        measure_pairs(paths, args, metadata)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
