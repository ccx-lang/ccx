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


ROOT = Path(__file__).resolve().parent.parent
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


def source_inputs(target):
    yield MANIFEST
    for line in MANIFEST.read_text().splitlines():
        fields = line.split()
        if fields and fields[0] == "module":
            yield Path(fields[2])
        elif fields and fields[0] == "import-library":
            yield Path(line.split(maxsplit=1)[1].strip())
    yield target
    for rule in target.read_text().splitlines():
        tokens = rule.split()
        if tokens and tokens[0] == "rules.from":
            yield target.with_name(tokens[1].rstrip(";") + ".target")
        elif tokens and tokens[0] == "imports.from":
            yield target.with_name(tokens[1].rstrip(";"))


def git_state():
    """Describe the checked-out commit and any local changes, or None outside git."""
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
                                         stderr=subprocess.DEVNULL).strip()
        changes = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all"],
                                          cwd=ROOT, text=True, stderr=subprocess.DEVNULL).splitlines()
    except (OSError, subprocess.CalledProcessError):
        return None
    return commit, changes


def check_cpu(path, profile):
    with path.open("rb") as binary:
        header = binary.read(8)
    if header[:4] != b"\xcf\xfa\xed\xfe" or int.from_bytes(header[4:], "little") != TARGET_CPUS[profile]:
        raise RuntimeError(f"expected a {profile} Mach-O binary at {path}")


def verify(seed, output, profile, optimization):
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
        for path in source_inputs(target_file):
            log.write(f"input {hashlib.sha256(path.read_bytes()).hexdigest()} {path}\n")
        for stage in range(1, 4):
            target = output / f"ccx-stage{stage}"
            under_process_trace([str(compiler), "build", str(MANIFEST),
                                 f"--target-file={target_file}", *options, "-o", str(target)], log)
            check_cpu(target, profile)
            log.write(f"stage {stage} {hashlib.sha256(target.read_bytes()).hexdigest()}\n")
            log.flush()
            compiler = target
        subprocess.run(["cmp", output / "ccx-stage2", output / "ccx-stage3"], check=True)
        log.write("Stage 2 and Stage 3 are byte-identical\n")
        for stage in (2, 3):
            candidate = output / f"ccx-stage{stage}"
            libraries = subprocess.check_output(["otool", "-L", candidate], text=True)
            dependencies = [line.split()[0] for line in libraries.splitlines()[1:] if line.strip()]
            if dependencies != ["/usr/lib/libSystem.B.dylib"]:
                raise RuntimeError(f"unexpected dependencies in {candidate}: {dependencies}")
            for command in (["otool", "-hvL", candidate], ["codesign", "--verify", "--strict", candidate],
                            ["sh", "tests/check.sh", candidate],
                            ["sh", "tests/macho.sh", candidate, profile],
                            ["sh", "tests/elf_interop.sh", candidate], ["sh", "tests/coff.sh", candidate],
                            ["sh", "tests/pe.sh", candidate],
                            ["sh", "tests/optimize.sh", candidate],
                            ["sh", "tests/native_test.sh", candidate]):
                log.write(f"$ {shlex.join(map(str, command))}\n")
                log.flush()
                subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True)
                log.write("exit status 0\n")
    print(f"macOS bootstrap passed. Report at {output / 'bootstrap.log'}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seed", type=lambda path: Path(path).resolve(strict=True))
    parser.add_argument("output", type=lambda path: Path(path).resolve())
    parser.add_argument("--target", choices=TARGET_CPUS, default="aarch64-macos-lp64")
    parser.add_argument("-O", choices=("0", "1"), help="optimization level for each rebuild")
    args = parser.parse_args()
    if platform.system() != "Darwin":
        parser.error("the bootstrap runner requires macOS")
    verify(args.seed, args.output, args.target, args.O)


if __name__ == "__main__":
    main()
