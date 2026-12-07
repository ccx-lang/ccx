#!/usr/bin/env python3
"""Rebuild the static Linux compiler in three generations and check both rebuilt generations.

Run it on a Linux host that executes the target's ELF files, natively or through binfmt_misc.
"""

import argparse
import hashlib
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess

from bootstrap_inputs import ROOT, git_state, source_inputs


MANIFEST = Path("bootstrap.ccx")
# ELF e_machine values for the static Linux targets.
TARGET_MACHINES = {"riscv64-linux-lp64": 243, "aarch64-linux-lp64": 183, "x86-64-linux-lp64": 62}
PT_DYNAMIC, PT_INTERP = 2, 3


def elf_problem(data, profile):
    """Return why DATA is not a static 64-bit little-endian ELF for PROFILE, or None."""
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return "not a 64-bit little-endian ELF"
    if int.from_bytes(data[18:20], "little") != TARGET_MACHINES[profile]:
        return f"not a {profile} ELF"
    offset = int.from_bytes(data[32:40], "little")
    size = int.from_bytes(data[54:56], "little")
    count = int.from_bytes(data[56:58], "little")
    if size != 56 or offset + count * size > len(data):
        return "malformed program header table"
    for index in range(count):
        kind = int.from_bytes(data[offset + index * size:offset + index * size + 4], "little")
        if kind in (PT_DYNAMIC, PT_INTERP):
            return "not a static executable"
    return None


def check_elf(path, profile):
    problem = elf_problem(path.read_bytes(), profile)
    if problem:
        raise RuntimeError(f"{path}: {problem}")


def executed_programs(trace):
    """List the program of each execve or execveat call in strace output."""
    programs = []
    for line in trace.splitlines():
        # strace -f -o starts each call with its process ID. The "<... execve resumed>" line that
        # completes an interrupted call does not match and repeats no arguments.
        if not re.match(r"\d+\s+execve(at)?\(", line):
            continue
        # The program is the first quoted argument: execveat's directory descriptor is a number.
        name = re.search(r'"((?:[^"\\]|\\.)*)"', line)
        programs.append(name.group(1) if name else line)
    return programs


def trace_problem(trace, compiler):
    """Return why TRACE shows programs other than COMPILER, or None.

    Rosetta under Docker Desktop executes an x86-64 image a second time in the same process,
    so COMPILER may appear more than once.
    """
    programs = executed_programs(trace)
    if compiler not in programs:
        return f"no execution of {compiler}"
    others = sorted(set(programs) - {compiler})
    if others:
        return f"executed other programs: {others}"
    return None


def traced(command, trace, log):
    """Run COMMAND with an empty PATH and require that it executes no other program."""
    environment = {key: value for key, value in os.environ.items() if not key.startswith("LD_")}
    environment["PATH"] = ""
    log.write(f"$ env PATH= {shlex.join(map(str, command))}\n")
    log.flush()
    if trace is None:
        subprocess.run(command, env=environment, stdout=log, stderr=subprocess.STDOUT, check=True)
        return
    record = trace[1]
    subprocess.run([trace[0], "-f", "-qq", "-e", "trace=execve,execveat", "-o", record, "--", *command],
                   env=environment, stdout=log, stderr=subprocess.STDOUT, check=True)
    problem = trace_problem(record.read_text(), str(command[0]))
    if problem:
        raise RuntimeError(f"{record}: {problem}")
    log.write(f"process trace {record}: only {command[0]} was executed\n")


def expect_status(command, status, log, diagnostic=None):
    """Run COMMAND and require STATUS and, when given, DIAGNOSTIC in its standard error."""
    log.write(f"$ {shlex.join(map(str, command))}\n")
    log.flush()
    result = subprocess.run(command, stdout=log, stderr=subprocess.PIPE, text=True, check=False)
    log.write(result.stderr)
    log.write(f"exit status {result.returncode}\n")
    if result.returncode != status:
        raise RuntimeError(f"expected exit status {status}, got {result.returncode}: {shlex.join(map(str, command))}")
    if diagnostic is not None and diagnostic not in result.stderr:
        raise RuntimeError(f"expected {diagnostic!r} from {shlex.join(map(str, command))}")


def semantic_checks(compiler, output, generation, profile, target_file, log):
    """Build and run C, IR and module examples, and check rejected inputs and freestanding outputs."""
    work = output / f"checks-{generation}"
    work.mkdir()
    programs = {kind: work / kind for kind in ("c", "ir", "modules")}
    example = work / "example.ir"
    for command in ([compiler, f"--target={profile}", "--emit=exe", "tests/compile.c", "-o", programs["c"]],
                    [compiler, f"--target={profile}", "--emit=ir", "tests/compile.c", "-o", example],
                    [compiler, "--emit=exe", example, "-o", programs["ir"]],
                    [compiler, "build", "tests/modules/build.ccx", f"--target-file={target_file}",
                     "-o", programs["modules"]]):
        expect_status(command, 0, log)
    for program in programs.values():
        expect_status([program], 42, log)
    rejected = work / "rejected"
    # Each rejected input names its source position and the reason.
    invalid = {"c": ("int main(void) { return absent(); }\n", "1:25: unknown C identifier: absent"),
               "ir": (f"ir 1\ntarget {profile}\nfunc @main() -> i32 {{\nentry:\n  br nonexistent\n}}\n",
                      "5:3: unknown branch destination: nonexistent"),
               "build": ("unknown-directive absent\n", "1:1: unknown manifest directive: unknown-directive")}
    for kind, (text, diagnostic) in invalid.items():
        source = work / f"invalid.{kind}"
        source.write_text(text)
        command = {"c": [compiler, f"--target={profile}", "--emit=exe", source],
                   "ir": [compiler, "--emit=exe", source],
                   "build": [compiler, "build", source]}[kind]
        expect_status([*command, "-o", rejected], 1, log, f"{source}:{diagnostic}")
        if rejected.exists():
            raise RuntimeError(f"a rejected {kind} input left {rejected}")
    for command in (["sh", "tests/bare_elf.sh", compiler],
                    ["sh", "tests/wasm.sh", compiler, "--compile-only", work / "wasm"],
                    [compiler, "build", "tests/virt/boot.build", "-o", work / "virt.elf"]):
        expect_status(command, 0, log)


def verify(seed, output, profile, optimization, trace_tool, reference):
    os.chdir(ROOT)
    target_file = Path("targets") / f"{profile}.target"
    output.mkdir(parents=True)
    check_elf(seed, profile)
    options = [f"-O{optimization}"] if optimization is not None else []
    with (output / "bootstrap.log").open("w") as log:
        log.write(f"{platform.platform()} {platform.machine()}\n")
        log.write(f"seed {hashlib.sha256(seed.read_bytes()).hexdigest()} {seed}\n")
        log.write(f"target {profile}\n")
        log.write(f"options {shlex.join(options) or '-O0 (default)'}\n")
        log.write(f"process trace {trace_tool or 'disabled'}\n")
        state = git_state()
        if state is None:
            log.write("commit unavailable: not a git checkout\n")
        else:
            commit, changes = state
            log.write(f"commit {commit}{' with local changes' if changes else ''}\n")
            for change in changes:
                log.write(f"local change {change}\n")
        for path in source_inputs(MANIFEST, target_file):
            log.write(f"input {hashlib.sha256(path.read_bytes()).hexdigest()} {path}\n")
        compiler = seed
        for stage in range(1, 4):
            target = output / f"ccx-stage{stage}"
            trace = (trace_tool, output / f"process-{stage}.trace") if trace_tool else None
            traced([compiler, "build", MANIFEST, f"--target-file={target_file}", *options, "-o", target],
                   trace, log)
            check_elf(target, profile)
            log.write(f"stage {stage} {hashlib.sha256(target.read_bytes()).hexdigest()}\n")
            log.flush()
            compiler = target
        subprocess.run(["cmp", output / "ccx-stage2", output / "ccx-stage3"], check=True)
        log.write("Stage 2 and Stage 3 are byte-identical\n")
        if reference:
            subprocess.run(["cmp", reference, output / "ccx-stage2"], check=True)
            log.write(f"Stage 2 matches {reference}\n")
        for generation in (2, 3):
            semantic_checks(output / f"ccx-stage{generation}", output, generation, profile, target_file, log)
        for name in ("virt.elf", "wasm/memory.wasm"):
            subprocess.run(["cmp", output / "checks-2" / name, output / "checks-3" / name], check=True)
        log.write("Stage 2 and Stage 3 produce identical checked outputs\n")
    print(f"{profile} bootstrap passed. Report at {output / 'bootstrap.log'}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seed", type=lambda path: Path(path).resolve(strict=True))
    parser.add_argument("output", type=lambda path: Path(path).resolve())
    parser.add_argument("--target", choices=TARGET_MACHINES, default="riscv64-linux-lp64")
    parser.add_argument("-O", choices=("0", "1"), help="optimization level for each rebuild")
    parser.add_argument("--compare-with", type=lambda path: Path(path).resolve(strict=True),
                        help="compiler that Stage 2 must equal, such as the host build's cross output")
    parser.add_argument("--no-trace", action="store_true",
                        help="skip the strace check that the builds execute no other program")
    args = parser.parse_args()
    if platform.system() != "Linux":
        parser.error("the Linux bootstrap runner requires Linux")
    trace_tool = None
    if not args.no_trace:
        trace_tool = shutil.which("strace")
        if not trace_tool:
            parser.error("strace is required for the process trace; pass --no-trace to skip it")
    verify(args.seed, args.output, args.target, args.O, trace_tool, args.compare_with)


if __name__ == "__main__":
    main()
