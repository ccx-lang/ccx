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


def source_inputs():
    manifest = Path("bootstrap-macos.ccx")
    yield manifest
    for line in manifest.read_text().splitlines():
        fields = line.split()
        if fields and fields[0] == "module":
            yield Path(fields[2])
        if fields and fields[0] == "target":
            target = Path(fields[1])
            yield target
            for rule in target.read_text().splitlines():
                tokens = rule.split()
                if tokens and tokens[0] == "rules.from":
                    yield target.with_name(tokens[1].rstrip(";") + ".target")


def verify(seed, output):
    os.chdir(ROOT)
    output.mkdir(parents=True)
    compiler = seed
    with (output / "bootstrap.log").open("w") as log:
        log.write(f"{platform.platform()}\n")
        log.write(f"seed {hashlib.sha256(seed.read_bytes()).hexdigest()} {seed}\n")
        for path in source_inputs():
            log.write(f"input {hashlib.sha256(path.read_bytes()).hexdigest()} {path}\n")
        for stage in range(1, 4):
            target = output / f"ccx-stage{stage}"
            under_process_trace([str(compiler), "build", "bootstrap-macos.ccx", "-o", str(target)], log)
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
                            ["sh", "tests/check.sh", candidate], ["sh", "tests/macho.sh", candidate]):
                log.write(f"$ {shlex.join(map(str, command))}\n")
                log.flush()
                subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True)
                log.write("exit status 0\n")
    print(f"macOS bootstrap passed. Report at {output / 'bootstrap.log'}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seed", type=lambda path: Path(path).resolve(strict=True))
    parser.add_argument("output", type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        parser.error("the bootstrap runner requires native macOS ARM64")
    verify(args.seed, args.output)


if __name__ == "__main__":
    main()
