#!/usr/bin/env python3
"""Compare scalar and managed loops or pair the standalone integer workloads."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import shutil
from statistics import median
import subprocess
from time import perf_counter_ns

from benchmark_bootstrap import text_size
from benchmark_pair import (HostLoad, add_regression_options, case_arg, cpu_availability, excluded, file_info,
                            measure_pairs, resolve_runner, validate_regression_options)
from performance_build import bench_manifest


ROOT = Path(__file__).resolve().parent.parent
TARGET = "aarch64-macos-lp64"
RAW = ("pointer", "serial", "call")
MANAGED = ("heap_index", "span_index", "heap_foreach")
INTEGER_TARGETS = {
    "aarch64-macos-lp64": ("Darwin", "arm64", None),
    "x86-64-macos-lp64": ("Darwin", "x86_64", None),
    "aarch64-linux-lp64": ("Linux", "aarch64", "qemu-aarch64"),
    "riscv64-linux-lp64": ("Linux", "riscv64", "qemu-riscv64"),
    "x86-64-linux-lp64": ("Linux", "x86_64", "qemu-x86_64"),
}
INTEGER_CASES = (
    ("fib", "34"), ("sieve", "1000000"), ("matmul", "192"), ("collatz", "250000"),
    ("sort", "200000"), ("hashmap", "80000"), ("mandelbrot", "320"), ("particles", "500"), ("vm", "2000000"),
    ("sieve_heap", "1000000"), ("matmul_heap", "1024"),
)
EXTENDED_CASES = (
    ("preheader_const", "20000"), ("preheader_var", "20000"), ("preheader_flat", "20000"),
    ("rare_inner", "10000"), ("local_mm", "6000"),
    ("logged", "20000"), ("stored", "20000"),
)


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


def manifest_sources(manifest):
    return [Path(fields[2]) for line in (ROOT / manifest).read_text().splitlines()
            if (fields := line.split()) and fields[0] == "module"]


def build_reference(compiler, tool_root, compiler_root, target, output, clang="clang"):
    """Build the C reference of the integer workloads: COMPILER projects the workloads of TOOL_ROOT to
    host C with the runtime and target package of COMPILER_ROOT, and Clang compiles them at -O2."""
    tool_root, output = Path(tool_root), Path(output)
    output.mkdir(parents=True, exist_ok=True)
    target_file = Path(compiler_root) / "targets" / f"{target}.target"
    reference_manifest = output / "integer-c.build"
    reference_source = output / "integer-c.c"
    managed_manifest = output / "integer-managed-host.build"
    managed_source = output / "integer-managed-c.c"
    reference_runtime = tool_root / "benchmarks/integer_posix.c"
    reference_manifest.write_text(f"target {target_file}\nmodule benchmarks.integer {tool_root}/benchmarks/integer.ccx\n"
                                  "entry benchmarks.integer\n")
    managed_manifest.write_text(bench_manifest(tool_root / "benchmarks/integer_managed_host.build", tool_root,
                                               compiler_root, target, None))
    project = [str(compiler), "build", str(reference_manifest), "--emit=host-c", "-o", str(reference_source)]
    subprocess.run(project, cwd=compiler_root, check=True)
    project_managed = [str(compiler), "build", str(managed_manifest), "--emit=host-c", "-o", str(managed_source)]
    subprocess.run(project_managed, cwd=compiler_root, check=True)
    found = shutil.which(clang)
    if not found:
        raise ValueError(f"C compiler not found: {clang}")
    found = Path(found).resolve(strict=True)
    image = output / "reference-c"
    command = [str(found), "-std=c11", "-O2", str(reference_source), str(managed_source), str(reference_runtime),
               "-o", str(image)]
    subprocess.run(command, cwd=compiler_root, check=True)
    inputs = [file_info(path) for path in (reference_manifest, reference_source, managed_manifest, managed_source,
                                           reference_runtime)]
    sources = [line.split()[2] for line in managed_manifest.read_text().splitlines() if line.startswith("module ")]
    inputs.extend(file_info(Path(path)) for path in sources)
    compiler_info = file_info(found) | {"projection": project, "managed_projection": project_managed, "build": command,
                                         "version": capture(found, "--version")}
    return {"image": image, "inputs": inputs, "compiler": compiler_info}


def benchmark_integer(args, parser):
    system, machine, emulator = INTEGER_TARGETS[args.integer_target]
    if platform.system() != system:
        parser.error(f"{args.integer_target} requires a {system} host")
    if system == "Darwin" and platform.machine() != machine:
        parser.error(f"{args.integer_target} requires a native {machine} Mac")
    if args.rustc or (args.compare_compiler is None and args.compare_level is None):
        parser.error("integer comparison requires --compare-compiler or --compare-level")
    workload_cases = INTEGER_CASES + EXTENDED_CASES
    args.case = args.case or (workload_cases if args.performance_gate else INTEGER_CASES)
    if any(case not in dict(workload_cases) for case, _ in args.case):
        parser.error("unknown integer workload")
    args.runner = args.runner or (emulator if machine != platform.machine() else None)
    resolve_runner(args.runner)
    if args.min_sample_ms is None:
        # Darwin may return the same host CPU snapshot throughout a shorter batch.
        args.min_sample_ms = 1200 if system == "Darwin" else 250
    args.thread_cpu = True
    args.output = args.output.resolve()
    args.output.mkdir(parents=True)

    os_name = "linux" if system == "Linux" else "macos"
    manifest = Path("benchmarks") / f"integer_{os_name}.build"
    target_file = Path("targets") / f"{args.integer_target}.target"
    inputs = [manifest, *manifest_sources(manifest), Path("tools/benchmark_loops.py"), Path("tools/benchmark_pair.py")]
    inputs += sorted((ROOT / "targets").glob("*"))
    metadata = {"target": args.integer_target, "inputs": [file_info(ROOT / path) for path in inputs if (ROOT / path).is_file()],
                "compilers": {}}
    paths = {}
    level = args.level or "O1"
    for label, compiler, opt in (("before", args.compiler, level),
                                 ("after", args.compare_compiler or args.compiler, args.compare_level or level)):
        compiler = compiler.resolve(strict=True)
        paths[label] = args.output / label
        command = [str(compiler), "build", str(manifest), "--target-file=" + str(target_file), "-" + opt,
                   "-o", str(paths[label])]
        begin = perf_counter_ns()
        subprocess.run(command, cwd=ROOT, check=True)
        metadata["compilers"][label] = file_info(compiler) | {
            "build": command, "opt": opt, "elapsed_ns": perf_counter_ns() - begin,
        }
    if args.performance_gate:
        reference = build_reference(args.compiler.resolve(strict=True), ROOT, ROOT, args.integer_target,
                                    args.output, args.clang)
        paths["reference"] = reference["image"]
        inputs = metadata["inputs"]
        recorded = {entry["path"] for entry in inputs}
        inputs.extend(entry for entry in reference["inputs"] if entry["path"] not in recorded)
        metadata["compilers"]["reference"] = reference["compiler"]
    return measure_pairs(paths, args, metadata)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("output", type=Path, help="new directory for binaries, disassembly, and report.json")
    parser.add_argument("--elements", type=int, default=1_000_000)
    parser.add_argument("--runs", type=int, help="timed rounds per case (9 by default, 12 for the performance gate)")
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--compare-compiler", type=Path, help="pair each CCX level with this compiler")
    comparison.add_argument("--rustc", help="include a Rust comparison using this rustc executable")
    parser.add_argument("--integer-target", choices=INTEGER_TARGETS, help="pair native integer workloads")
    parser.add_argument("--level", choices=("O0", "O1"), help="optimization level for the baseline integer build")
    parser.add_argument("--compare-level", choices=("O0", "O1"), help="optimization level for the second integer build")
    parser.add_argument("--case", action="append", type=case_arg, metavar="NAME=SIZE", help="select an integer workload and size")
    parser.add_argument("--runner", help="override the integer benchmark runner")
    parser.add_argument("--min-sample-ms", type=int, help="minimum integer batch duration per side (1200 ms on macOS, 250 on Linux)")
    parser.add_argument("--repetitions", type=int, default=1, help="runs per side of a compiler comparison pair")
    parser.add_argument("--min-idle", type=float, default=.30, help="minimum idle CPU fraction in a pair")
    parser.add_argument("--max-idle-delta", type=float, default=.15, help="maximum difference in idle fractions")
    parser.add_argument("--max-swapins", type=int, default=128, help="maximum swap-ins per pair")
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--performance-gate", action="store_true",
                        help="compare both CCX builds against C and enforce a budget on the native target")
    add_regression_options(parser)
    args = parser.parse_args()
    if args.runs is None:
        args.runs = 12 if args.performance_gate else 9
    if args.performance_gate:
        native = next((target for target, config in INTEGER_TARGETS.items() if config[:2] == (
            platform.system(), platform.machine())), None)
        if not native or args.runner or (args.integer_target and args.integer_target != native):
            parser.error("the performance gate requires native execution on a supported integer target")
        args.integer_target = native
        if args.max_slowdown_percent is None:
            args.max_slowdown_percent = 5
    validate_regression_options(args, parser)
    if not 0 <= args.elements <= (2**64 - 1) // 8:
        parser.error("--elements must fit a 64-bit byte size at eight bytes per element")
    if args.runs < 1 or args.repetitions < 1 or (args.min_sample_ms is not None and args.min_sample_ms < 0):
        parser.error("--runs and --repetitions must be positive and --min-sample-ms must be nonnegative")
    if not (0 <= args.min_idle <= 1 and 0 <= args.max_idle_delta <= 1 and args.max_swapins >= 0):
        parser.error("invalid pressure limit")
    if args.integer_target:
        try:
            return benchmark_integer(args, parser)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            parser.exit(1, f"{parser.prog}: {error}\n")
    if (any((args.level, args.compare_level, args.case, args.runner)) or args.min_sample_ms is not None
            or args.max_slowdown_percent is not None or args.timeout is not None):
        parser.error("integer benchmark options require --integer-target or --performance-gate")
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        parser.error("the loop benchmark requires macOS ARM64")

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
    raise SystemExit(main())
