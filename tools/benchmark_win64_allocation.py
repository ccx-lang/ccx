#!/usr/bin/env python3
"""Run three prebuilt Win64 allocation profiles on a native Windows x64 runner."""

import argparse
import ctypes
from ctypes import wintypes
from pathlib import Path
import platform
import subprocess
import sys


PROFILES = ("default", "preserved", "move")
TARGET = "x86-64-windows-llp64"
CASES = ("fib=35", "sieve=16000000", "matmul=480", "collatz=1500000", "sort=400000",
         "hashmap=500000", "mandelbrot=1024", "particles=3000", "vm=12000000")
IMAGE_FILE_MACHINE_AMD64 = 0x8664


def native_x64():
    if platform.system() != "Windows":
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    u16_pointer = ctypes.POINTER(wintypes.WORD)
    kernel.IsWow64Process2.argtypes = (wintypes.HANDLE, u16_pointer, u16_pointer)
    process, native = wintypes.WORD(), wintypes.WORD()
    if not kernel.IsWow64Process2(kernel.GetCurrentProcess(), process, native):
        raise ctypes.WinError(ctypes.get_last_error())
    return process.value == 0 and native.value == IMAGE_FILE_MACHINE_AMD64


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profiles", type=lambda value: Path(value).resolve(strict=True))
    args = parser.parse_args()
    if not native_x64():
        parser.error("measurements require native Windows x64")

    source = Path(__file__).resolve().parents[1]
    profiles = args.profiles
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    if (profiles / "commit").read_text().strip() != commit:
        parser.error("profile build and measurement checkout differ")
    tree = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=source, text=True).strip()
    if (profiles / "source.tree").read_text().strip() != tree:
        parser.error("profile input tree differs from the measurement checkout")
    for profile in PROFILES:
        directory = profiles / profile
        programs = ["probe.exe"]
        if profile != "default":
            programs.extend(("mixed-from-default.exe", "mixed-to-default.exe"))
        for name in programs:
            program = directory / name
            status = subprocess.run([program], timeout=15).returncode
            if status != 42:
                parser.exit(1, f"{program} returned {status}, expected 42\n")
            print(f"{profile}/{name} passed", flush=True)
        benchmark = directory / "bench.exe"
        checksum = subprocess.check_output([benchmark, "fib", "12"], timeout=15).strip()
        if checksum != b"144":
            parser.exit(1, f"{benchmark} returned unexpected fib checksum {checksum!r}\n")
    baseline = profiles / "default" / "bench-O0.exe"
    for case in CASES:
        name, size = case.split("=")
        expected = subprocess.check_output([baseline, name, size], timeout=60)
        if any(subprocess.check_output([profiles / profile / "bench.exe", name, size], timeout=60) != expected
               for profile in PROFILES):
            parser.exit(1, f"{case} differs from the unoptimized checksum {expected.strip()!r}\n")

    pair_tool = source / "tools" / "benchmark_pair.py"
    for before, after in (("default", "preserved"), ("preserved", "move"), ("default", "move")):
        command = [sys.executable, pair_tool, profiles / before / "bench.exe", profiles / after / "bench.exe",
                   profiles / f"timing-{before}-{after}", "--thread-cpu", "--runs", "7", "--min-sample-ms", "250",
                   "--input", profiles / "commit", "--input", profiles / "source.tree",
                   "--input", profiles / "compiler.sha256",
                   "--input", profiles / "benchmark-host.obj"]
        for profile in (before, after):
            command.extend(("--input", profiles / profile / "targets" / f"{TARGET}.target"))
        for case in CASES:
            command.extend(("--case", case))
        subprocess.run(command, check=True)


if __name__ == "__main__":
    main()
