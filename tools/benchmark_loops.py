#!/usr/bin/env python3
"""Compare scalar, managed, and reference loops on macOS ARM64."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
from time import perf_counter_ns

from benchmark_bootstrap import text_size
from benchmark_pair import HostLoad, cpu_availability, excluded, file_info


ROOT = Path(__file__).resolve().parent.parent
TARGET = "aarch64-macos-lp64"
RAW = ("pointer", "serial", "call")
MANAGED = ("heap_index", "span_index", "heap_foreach")


def capture(*command):
    return subprocess.check_output(command, cwd=ROOT, text=True).strip()


def build(args, compiler, output, report, references=True):
    ccx = str(compiler)
    clang = [args.clang, "-arch", "arm64", "-mmacosx-version-min=11.0"]
    kernel = "benchmarks/loop_kernels_macos.build"
    managed = "benchmarks/loop_managed_macos.build"

    def compile_command(*command):
        argv = [str(arg) for arg in command]
        start = perf_counter_ns()
        subprocess.run(argv, cwd=ROOT, check=True)
        report["builds"].append({"command": argv, "elapsed_ns": perf_counter_ns() - start})

    def make_variant(name, command, strategy=None):
        obj = output / (name + ".o")
        image = output / name
        compile_command(*command, "-o", obj)
        objects = [obj]
        flags = []
        if strategy is not None:
            runtime = output / (name + "-managed.o")
            compile_command(ccx, "build", managed, "--emit=obj", strategy, "-o", runtime)
            objects.append(runtime)
            flags.append("-DBENCHMARK_MANAGED")
        compile_command(*clang, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", *flags,
                        "benchmarks/loop_driver.c", *objects, "-o", image)
        sections = {}
        for path in objects:
            sections[path.name] = text_size(path.read_bytes())
            path.with_suffix(".s").write_text(capture("otool", "-tvV", path) + "\n")
        report["text_bytes"][name] = sections
        return image, RAW + MANAGED if strategy is not None else RAW

    c_source = output / "loop_kernels.c"
    if references:
        compile_command(ccx, "build", kernel, "--emit=host-c", "-o", c_source)
    variants = [
        make_variant("ccx-" + level[1:], [ccx, "build", kernel, "--emit=obj", level], level)
        for level in ("-O0", "-O1")
    ]
    if not references:
        return variants
    variants.append(make_variant("clang-vector", [*clang, "-O2", "-c", c_source]))
    variants.append(make_variant("clang-scalar", [
        *clang, "-O2", "-fno-vectorize", "-fno-slp-vectorize", "-c", c_source,
    ]))
    if args.rustc:
        variants.append(make_variant("rust", [args.rustc, "--target", "aarch64-apple-darwin", "--crate-type=lib",
                                              "--emit=obj", "-O", "-Cpanic=abort", "benchmarks/loop_kernels.rs"]))
    return variants


def run_variant(image, cases, elements, flags=()):
    rows = [line.split("\t") for line in capture(image, str(elements), *flags).splitlines()]
    if tuple(row[0] for row in rows) != cases:
        raise ValueError(f"{image.name}: unexpected benchmark output")
    return {case: (int(checksum), int(elapsed)) for case, checksum, elapsed in rows}


def measure(variants, elements, runs):
    measurements = {image.name: {case: [] for case in cases} for image, cases in variants}
    checksums = {}
    for run in range(runs):
        first = run % len(variants)
        for image, cases in variants[first:] + variants[:first]:
            for case, (checksum, elapsed) in run_variant(image, cases, elements).items():
                if checksums.setdefault(case, checksum) != checksum:
                    raise ValueError(f"{image.name}: checksum changed for {case}")
                measurements[image.name][case].append(elapsed)
    return checksums, measurements


def measure_comparison(args, compiler, output, report):
    candidate = args.compare_compiler.resolve(strict=True)
    limits = {key: getattr(args, key) for key in ("min_idle", "max_idle_delta", "max_swapins")}
    paths = {"before": compiler, "after": candidate}
    comparison = {
        "compilers": {side: file_info(path) for side, path in paths.items()},
        "clock": "thread_cpu",
        "limits": limits,
        "repetitions": args.repetitions,
        "inputs": [file_info(ROOT / "benchmarks" / name) for name in
                   ("loop_driver.c", "loop_kernels.ccx", "loop_managed.ccx",
                    "loop_kernels_macos.build", "loop_managed_macos.build")],
        "variants": {},
    }
    report["comparison"] = comparison
    variants = {}
    for side, path in paths.items():
        directory = output / side
        directory.mkdir()
        build_report = {"builds": [], "text_bytes": {}}
        comparison["compilers"][side].update(build_report)
        built = build(args, path, directory, build_report, references=False)
        variants[side] = {image.name: (image, cases) for image, cases in built}

    machine = HostLoad()
    labels = tuple(paths)
    report_path = output / "report.json"
    for name, (_, cases) in variants["before"].items():
        pairs = []
        comparison["variants"][name] = pairs
        expected = None
        for number in range(args.runs + 1):
            order = labels if number % 2 == 0 else labels[::-1]
            first = machine.memory()
            samples = {}
            for side in order:
                before = machine.cpu()
                image, work = variants[side][name]
                runs = [run_variant(image, work, args.elements, ("--thread-cpu",))
                        for _ in range(args.repetitions)]
                after = machine.cpu()
                samples[side] = {"checksums": [{case: run[case][0] for case in work} for run in runs],
                                 "samples_ns": {case: [run[case][1] for run in runs] for case in work},
                                 **cpu_availability(before, after)}
            last = machine.memory()
            reasons = excluded(samples, first, last, limits)
            if number == 0:
                expected = samples["before"]["checksums"][0]
                reasons.append("warmup")
            if any(checksums != expected for sample in samples.values() for checksums in sample["checksums"]):
                reasons.append("checksum mismatch")
            pairs.append({"order": order, "samples": samples, "excluded": reasons,
                          "memory_before": first, "memory_after": last})
            report_path.write_text(json.dumps(report, indent=2) + "\n")
            if "checksum mismatch" in reasons:
                raise ValueError(f"{name}: paired checksums differ, see {report_path}")
        accepted = [pair["samples"] for pair in pairs if not pair["excluded"]]
        print(f"{name}: {len(accepted)}/{args.runs} pairs")
        if not accepted:
            continue
        for case in cases:
            values = [[median(pair[side]["samples_ns"][case]) for pair in accepted] for side in labels]
            first, last = map(median, values)
            delta = median(after - before for before, after in zip(*values))
            print(f"  {case}: {first:g} -> {last:g} ns, paired delta {delta:+g}, checksum {expected[case]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("output", type=Path, help="new directory for binaries, disassembly, and report.json")
    parser.add_argument("--elements", type=int, default=1_000_000)
    parser.add_argument("--runs", type=int, default=9)
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--compare-compiler", type=Path, help="pair each CCX level with this compiler")
    comparison.add_argument("--rustc", help="include a Rust comparison using this rustc executable")
    parser.add_argument("--repetitions", type=int, default=1, help="runs per side of a compiler comparison pair")
    parser.add_argument("--min-idle", type=float, default=.30, help="minimum idle CPU fraction in a pair")
    parser.add_argument("--max-idle-delta", type=float, default=.15, help="maximum difference in idle fractions")
    parser.add_argument("--max-swapins", type=int, default=128, help="maximum swap-ins per pair")
    parser.add_argument("--clang", default="clang")
    args = parser.parse_args()
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        parser.error("the loop benchmark requires macOS ARM64")
    if not 0 <= args.elements <= (2**64 - 1) // 8:
        parser.error("--elements must fit a 64-bit byte size at eight bytes per element")
    if args.runs < 1 or args.repetitions < 1:
        parser.error("--runs and --repetitions must be positive")
    if not (0 <= args.min_idle <= 1 and 0 <= args.max_idle_delta <= 1 and args.max_swapins >= 0):
        parser.error("invalid pressure limit")

    compiler = args.compiler.resolve(strict=True)
    output = args.output.resolve()
    report = {
        "host": platform.platform(),
        "target": TARGET,
        "source_commit": capture("git", "rev-parse", "HEAD"),
        "source_changes": capture("git", "status", "--porcelain"),
        "compiler_version": capture(compiler, "--version"),
        "compiler_sha256": hashlib.sha256(compiler.read_bytes()).hexdigest(),
        "clang_version": capture(args.clang, "--version"),
        "elements": args.elements,
        "runs": args.runs,
        "builds": [],
        "text_bytes": {},
    }
    if args.rustc:
        report["rustc_version"] = capture(args.rustc, "--version")
    output.mkdir(parents=True)
    if args.compare_compiler:
        measure_comparison(args, compiler, output, report)
        return

    variants = build(args, compiler, output, report)
    report["checksums"], report["samples_ns"] = measure(variants, args.elements, args.runs)
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")

    print("variant\tcase\tmedian_ns\tmin_ns\tmax_ns\tchecksum")
    for name, cases in report["samples_ns"].items():
        for case, samples in cases.items():
            checksum = report["checksums"][case]
            print(f"{name}\t{case}\t{median(samples)}\t{min(samples)}\t{max(samples)}\t{checksum}")


if __name__ == "__main__":
    main()
