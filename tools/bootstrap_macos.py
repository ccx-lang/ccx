#!/usr/bin/env python3
"""Rebuild the macOS compiler in three generations with process tracing."""

import argparse
from contextlib import closing
import ctypes
import hashlib
import os
from pathlib import Path
import platform
import select
import shlex
import signal
import subprocess
import sys
import time

from bootstrap_inputs import ROOT, check_nesting_stack, example_checks, git_state, source_inputs


# Darwin's posix_spawn installs the image while keeping its first thread suspended.
POSIX_SPAWN_START_SUSPENDED = 0x0080


def checked(code):
    if code:
        raise OSError(code, os.strerror(code))


def under_process_trace(command, trace):
    libc = ctypes.CDLL(None)
    attr = ctypes.c_void_p()
    pid = ctypes.c_int()
    args = (ctypes.c_char_p * (len(command) + 1))(*map(os.fsencode, command))
    environment = {k: v for k, v in os.environ.items() if not k.startswith("DYLD_")}
    environment["PATH"] = ""
    env = (ctypes.c_char_p * (len(environment) + 1))(
        *(os.fsencode(f"{key}={value}") for key, value in environment.items())
    )
    checked(libc.posix_spawnattr_init(ctypes.byref(attr)))
    try:
        checked(libc.posix_spawnattr_setflags(ctypes.byref(attr), ctypes.c_short(POSIX_SPAWN_START_SUSPENDED)))
        checked(libc.posix_spawn(ctypes.byref(pid), args[0], None, ctypes.byref(attr), args, env))
    finally:
        libc.posix_spawnattr_destroy(ctypes.byref(attr))

    changes = select.KQ_NOTE_FORK | select.KQ_NOTE_EXEC
    event = select.kevent(pid.value, filter=select.KQ_FILTER_PROC,
                          flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                          fflags=changes | select.KQ_NOTE_EXIT)
    status = None
    try:
        trace.write(f"$ {shlex.join(command)}\n")
        trace.write(f"started pid={pid.value} with PATH=''\n")
        with closing(select.kqueue()) as queue:
            queue.control([event], 0)
            os.kill(pid.value, signal.SIGCONT)
            while status is None:
                for result in queue.control(None, 1, 30):
                    trace.write(f"EVFILT_PROC pid={result.ident} flags={result.fflags:#x}\n")
                    if result.fflags & changes:
                        raise RuntimeError(f"compiler created or executed another process: {command[0]}")
                    if result.fflags & select.KQ_NOTE_EXIT:
                        _, status = os.waitpid(pid.value, 0)
    finally:
        if status is None:
            try:
                os.kill(pid.value, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(pid.value, 0)
    exit_code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else -os.WTERMSIG(status)
    trace.write(f"exit status {exit_code}\n")
    if exit_code:
        raise subprocess.CalledProcessError(exit_code, command)


TARGET_CPUS = {"aarch64-macos-lp64": 0x0100000C, "x86-64-macos-lp64": 0x01000007}
MANIFEST = Path("bootstrap-macos.ccx")


def check_cpu(path, profile):
    with path.open("rb") as binary:
        header = binary.read(8)
    if header[:4] != b"\xcf\xfa\xed\xfe" or int.from_bytes(header[4:], "little") != TARGET_CPUS[profile]:
        raise RuntimeError(f"expected a {profile} Mach-O binary at {path}")


def run_logged(command, log):
    """Run COMMAND with its output in LOG, and report it and its duration on standard output."""
    text = shlex.join(map(str, command))
    print(f"$ {text}", flush=True)
    log.write(f"$ {text}\n")
    log.flush()
    start = time.monotonic()
    subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True)
    log.write("exit status 0\n")
    print(f"passed in {time.monotonic() - start:.0f} s", flush=True)


def verify(seed, output, profile, optimization, examples_only):
    os.chdir(ROOT)
    target_file = Path("targets") / f"{profile}.target"
    output.mkdir(parents=True)
    check_cpu(seed, profile)
    compiler = seed
    options = [f"-O{optimization}"] if optimization is not None else []
    with (output / "bootstrap.log").open("w") as log:
        log.write(f"{platform.platform()}\n")
        log.write(f"seed {hashlib.sha256(seed.read_bytes()).hexdigest()} {seed}\n")
        log.write(f"target {profile}\n")
        log.write(f"options {shlex.join(options) or '-O0 (default)'}\n")
        log.write(f"invocation {shlex.join([sys.executable, *sys.argv])}\n")
        state = git_state()
        if state is None:
            log.write("commit unavailable: not a git checkout\n")
        else:
            commit, changes = state
            log.write(f"commit {commit}{' with local changes' if changes else ''}\n")
            for change in changes:
                log.write(f"local change {change}\n")
        if profile == "x86-64-macos-lp64" and platform.machine() == "arm64":
            translated = subprocess.check_output(
                ["/usr/bin/arch", "-x86_64", "/usr/sbin/sysctl", "-in", "sysctl.proc_translated"], text=True
            ).strip()
            if translated != "1":
                raise RuntimeError("x86-64 bootstrap on ARM64 requires Rosetta")
            log.write("Rosetta translation verified\n")
        for path in source_inputs(MANIFEST, target_file):
            log.write(f"input {hashlib.sha256(path.read_bytes()).hexdigest()} {path}\n")
        for stage in range(1, 4):
            target = output / f"ccx-stage{stage}"
            under_process_trace([str(compiler), "build", str(MANIFEST),
                                 f"--target-file={target_file}", *options, "-o", str(target)], log)
            check_cpu(target, profile)
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            log.write(f"stage {stage} {digest}\n")
            log.flush()
            print(f"stage {stage} {digest}", flush=True)
            compiler = target
        subprocess.run(["cmp", output / "ccx-stage2", output / "ccx-stage3"], check=True)
        log.write("Stage 2 and Stage 3 are byte-identical\n")
        check_nesting_stack(output / "ccx-stage3", log)
        for generation in (2, 3):
            candidate = output / f"ccx-stage{generation}"
            libraries = subprocess.check_output(["otool", "-L", candidate], text=True)
            dependencies = [line.split()[0] for line in libraries.splitlines()[1:] if line.strip()]
            if dependencies != ["/usr/lib/libSystem.B.dylib"]:
                raise RuntimeError(f"unexpected dependencies in {candidate}: {dependencies}")
            for command in (["otool", "-hvL", candidate], ["codesign", "--verify", "--strict", candidate]):
                run_logged(command, log)
            example_checks(candidate, output / f"checks-{generation}", profile, target_file, log)
            print(f"Stage {generation} examples passed", flush=True)
        if not examples_only:
            # The generations are byte-identical, so the regression suites run once, with Stage 3.
            compiler = output / "ccx-stage3"
            for command in (["sh", "tests/check.sh", compiler],
                            ["sh", "tests/macho.sh", compiler, profile],
                            ["sh", "tests/elf_interop.sh", compiler], ["sh", "tests/coff.sh", compiler],
                            ["sh", "tests/pe.sh", compiler],
                            ["sh", "tests/optimize.sh", compiler],
                            ["sh", "tests/native_test.sh", compiler]):
                run_logged(command, log)
    print(f"macOS bootstrap passed. Report at {output / 'bootstrap.log'}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seed", type=lambda path: Path(path).resolve(strict=True))
    parser.add_argument("output", type=lambda path: Path(path).resolve())
    parser.add_argument("--target", choices=TARGET_CPUS, default="aarch64-macos-lp64")
    parser.add_argument("-O", choices=("0", "1"), help="optimization level for each rebuild")
    parser.add_argument("--examples-only", action="store_true",
                        help="verify the rebuild and examples without running the Stage 3 regression suites")
    args = parser.parse_args()
    if platform.system() != "Darwin":
        parser.error("the bootstrap runner requires macOS")
    verify(args.seed, args.output, args.target, args.O, args.examples_only)


if __name__ == "__main__":
    main()
