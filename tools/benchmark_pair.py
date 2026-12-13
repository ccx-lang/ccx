#!/usr/bin/env python3
"""Run two native benchmark programs with alternating order and matched inputs."""

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import re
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


def run_workload(image, case):
    start = perf_counter_ns()
    process = subprocess.Popen([image, *case], stdout=subprocess.PIPE)
    with process.stdout as output:
        raw_checksum = output.read()
    _, status, usage = os.wait4(process.pid, 0)
    wall = perf_counter_ns() - start
    process.returncode = os.waitstatus_to_exitcode(status)
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, process.args, raw_checksum)
    return {
        "checksum": int(raw_checksum),
        "cpu_ns": round((usage.ru_utime + usage.ru_stime) * 1e9),
        "wall_ns": wall,
        "max_rss": usage.ru_maxrss,
    }


def cpu_availability(before, after):
    ticks = [(end - start) & 0xffffffff for start, end in zip(before, after)]
    return {"idle": ticks[CPU_IDLE] / sum(ticks) if sum(ticks) else None, "cpu_ticks": ticks}


def measurement(image, case, machine, repetitions):
    cpu_before = machine.cpu()
    runs = [run_workload(image, case) for _ in range(repetitions)]
    cpu_after = machine.cpu()
    return {
        "checksum": runs[0]["checksum"],
        "cpu_ns": round(sum(run["cpu_ns"] for run in runs) / repetitions),
        "wall_ns": round(sum(run["wall_ns"] for run in runs) / repetitions),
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
    if (first["pressure"] != 1 or last["pressure"] != 1 or
        any(last[key] != first[key] for key in ("Pageouts", "Swapouts")) or
        last["Swapins"] - first["Swapins"] > limits["max_swapins"]):
        reasons.append("memory pressure")
    return reasons


def benchmark(args):
    paths = {key: getattr(args, key).resolve(strict=True) for key in ("before", "after")}
    limits = {key: getattr(args, key) for key in ("min_idle", "max_idle_delta", "max_swapins")}
    report = {
        "host": platform.platform(),
        "images": {key: file_info(path) for key, path in paths.items()},
        "inputs": [file_info(path.resolve(strict=True)) for path in args.input],
        "limits": limits,
        "repetitions": args.repetitions,
        "cases": [],
    }
    machine = HostLoad()
    args.output.mkdir(parents=True)
    report_path = args.output / "report.json"
    labels = tuple(paths)
    for name, size in args.case:
        result = {"name": name, "size": size, "checksum": None, "pairs": []}
        report["cases"].append(result)
        for number in range(args.runs + 1):
            order = labels if number % 2 == 0 else labels[::-1]
            first = machine.memory()
            samples = {key: measurement(paths[key], (name, size), machine, args.repetitions) for key in order}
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
        print(f"{name} {size}: {len(accepted)}/{args.runs} pairs, checksum {expected}", flush=True)
        if accepted:
            for key in ("cpu_ns", "wall_ns"):
                first, last = (median(row[label][key] for row in accepted) for label in labels)
                differences = [row["after"][key] - row["before"][key] for row in accepted]
                print(f"  median {key}: {first:g} -> {last:g} (paired delta {median(differences):+g})", flush=True)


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
    parser.add_argument("--runs", type=int, default=9, help="pairs per case after one warmup pair")
    parser.add_argument("--repetitions", type=int, default=1, help="executions per side in each pair")
    parser.add_argument("--min-idle", type=float, default=.30)
    parser.add_argument("--max-idle-delta", type=float, default=.15)
    parser.add_argument("--max-swapins", type=int, default=128)
    args = parser.parse_args()
    if platform.system() != "Darwin":
        parser.error("host pressure collection requires macOS")
    if not (args.runs > 0 and args.repetitions > 0 and 0 <= args.min_idle <= 1 and 0 <= args.max_idle_delta <= 1 and args.max_swapins >= 0):
        parser.error("invalid pair count or pressure limit")
    try:
        benchmark(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
