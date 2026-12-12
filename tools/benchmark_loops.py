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


ROOT = Path(__file__).resolve().parent.parent
TARGET = "aarch64-macos-lp64"
RAW = ("pointer", "serial", "call")
MANAGED = ("heap_index", "span_index", "heap_foreach")


def capture(*command):
    return subprocess.check_output(command, cwd=ROOT, text=True).strip()


def build(args, compiler, output, report):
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
    compile_command(ccx, "build", kernel, "--emit=host-c", "-o", c_source)
    variants = [
        make_variant("ccx-" + level[1:], [ccx, "build", kernel, "--emit=obj", level], level)
        for level in ("-O0", "-O1")
    ]
    variants.append(make_variant("clang-vector", [*clang, "-O2", "-c", c_source]))
    variants.append(make_variant("clang-scalar", [
        *clang, "-O2", "-fno-vectorize", "-fno-slp-vectorize", "-c", c_source,
    ]))
    if args.rustc:
        variants.append(make_variant("rust", [args.rustc, "--target", "aarch64-apple-darwin", "--crate-type=lib",
                                              "--emit=obj", "-O", "-Cpanic=abort", "benchmarks/loop_kernels.rs"]))
    return variants


def measure(variants, elements, runs):
    measurements = {image.name: {case: [] for case in cases} for image, cases in variants}
    checksums = {}
    for run in range(runs):
        first = run % len(variants)
        for image, cases in variants[first:] + variants[:first]:
            rows = [line.split("\t") for line in capture(image, str(elements)).splitlines()]
            if tuple(row[0] for row in rows) != cases:
                raise ValueError(f"{image.name}: unexpected benchmark output")
            for case, checksum, elapsed in rows:
                checksum = int(checksum)
                if checksums.setdefault(case, checksum) != checksum:
                    raise ValueError(f"{image.name}: checksum changed for {case}")
                measurements[image.name][case].append(int(elapsed))
    return checksums, measurements


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("output", type=Path, help="new directory for binaries, disassembly, and report.json")
    parser.add_argument("--elements", type=int, default=1_000_000)
    parser.add_argument("--runs", type=int, default=9)
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--rustc", help="include a Rust comparison using this rustc executable")
    args = parser.parse_args()
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        parser.error("the loop benchmark requires macOS ARM64")
    if not 0 <= args.elements <= (2**64 - 1) // 8:
        parser.error("--elements must fit a 64-bit byte size at eight bytes per element")
    if args.runs < 1:
        parser.error("--runs must be positive")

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
