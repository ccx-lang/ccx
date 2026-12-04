#!/usr/bin/env python3
"""Measure cold CCX builds at -O0 and -O1 with the same compiler."""

import argparse
import csv
import hashlib
from pathlib import Path
import platform
import statistics
import struct
import subprocess
import tempfile
import time


ROOT = Path(__file__).resolve().parent.parent
TARGETS = (
    "riscv64-linux-lp64", "aarch64-linux-lp64", "x86-64-linux-lp64",
    "aarch64-macos-lp64", "x86-64-macos-lp64",
)
STRATEGIES = ("-O0", "-O1")
TIMINGS = ("scan_ns", "analyze_ns", "objects_ns", "link_ns")


def text_size(image):
    """Read the text section size from a CCX ELF64 or Mach-O executable."""
    if image.startswith(b"\x7fELF\x02\x01\x01"):
        (offset,) = struct.unpack_from("<Q", image, 40)
        entsize, count, names = struct.unpack_from("<HHH", image, 58)
        (strings,) = struct.unpack_from("<Q", image, offset + names * entsize + 24)
        for index in range(count):
            header = offset + index * entsize
            (name,) = struct.unpack_from("<I", image, header)
            if image.startswith(b".text\0", strings + name):
                return struct.unpack_from("<Q", image, header + 32)[0]
    elif image.startswith(b"\xcf\xfa\xed\xfe"):
        (count,) = struct.unpack_from("<I", image, 16)
        offset = 32
        for _ in range(count):
            command, size = struct.unpack_from("<II", image, offset)
            if command == 0x19:
                (sections,) = struct.unpack_from("<I", image, offset + 64)
                for index in range(sections):
                    section = offset + 72 + index * 80
                    if image.startswith(b"__text\0", section):
                        return struct.unpack_from("<Q", image, section + 40)[0]
            offset += size
    raise ValueError("cannot find the executable text section")


def measure(args):
    source = args.source_root.resolve(strict=True)
    compiler = args.compiler.resolve(strict=True)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    manifest = "bootstrap-macos.ccx" if "-macos-" in args.target else "bootstrap.ccx"
    target = f"targets/{args.target}.target"
    command = [*args.runner, str(compiler), "build", manifest, f"--target-file={target}"]
    hashes = {}
    rows = []

    with tempfile.TemporaryDirectory(dir=output) as temporary:
        binary = Path(temporary) / "ccx"
        stats = Path(temporary) / "stats"
        for round_number in range(args.runs + 1):
            order = STRATEGIES if round_number % 2 == 1 else reversed(STRATEGIES)
            for strategy in order:
                start = time.perf_counter_ns()
                subprocess.run([*command, strategy, f"--stats={stats}", "-o", binary],
                               cwd=source, check=True)
                wall = time.perf_counter_ns() - start
                image = binary.read_bytes()
                digest = hashlib.sha256(image).hexdigest()
                if digest != hashes.setdefault(strategy, digest):
                    raise ValueError(f"output changed across {strategy} rebuilds")
                if round_number == 0:
                    continue
                fields = dict(line.split(" ", 1) for line in stats.read_text().splitlines()
                              if line.partition(" ")[0] in TIMINGS)
                rows.append({
                    "round": round_number, "strategy": strategy, "wall_ns": wall,
                    "image_bytes": len(image), "text_bytes": text_size(image),
                    "sha256": digest, **{key: int(fields[key]) for key in TIMINGS},
                })

    with (output / "samples.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    lines = [
        f"Host: {platform.platform()}",
        f"Source: {source}",
        f"Compiler SHA-256: {hashlib.sha256(compiler.read_bytes()).hexdigest()}",
        f"Build: {' '.join(command)}",
        f"{args.runs} cold builds per strategy, after warmup, alternating order.",
    ]
    for strategy in STRATEGIES:
        subset = [row for row in rows if row["strategy"] == strategy]
        seconds = statistics.median(row["wall_ns"] for row in subset) / 1e9
        lines.append(f'{strategy}: {seconds:.3f} s median wall time, {subset[0]["text_bytes"]} text bytes')
    summary = "\n".join(lines) + "\n"
    (output / "results.txt").write_text(summary)
    print(summary, end="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--target", required=True, choices=TARGETS)
    parser.add_argument("--source-root", type=Path, default=ROOT)
    parser.add_argument("--runner", action="append", default=[], metavar="ARG",
                        help="prepend one argument to the compiler command, for example qemu-riscv64")
    parser.add_argument("--runs", type=int, default=6)
    args = parser.parse_args()
    if args.runs < 2:
        parser.error("--runs must be at least 2")
    measure(args)


if __name__ == "__main__":
    main()
