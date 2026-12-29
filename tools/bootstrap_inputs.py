"""Inputs and checkout state that the bootstrap verification tools record, and their shared checks."""

import shlex
import signal
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def source_inputs(manifest, target):
    """Yield the manifest, its sources, the target description and the files the target reads.

    Paths are relative to the repository root, the working directory of both tools.
    """
    yield manifest
    for line in manifest.read_text().splitlines():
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
    # ELF targets read their relocation rules from TARGET.reloc next to the description.
    relocations = target.with_name(target.name + ".reloc")
    if relocations.exists():
        yield relocations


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


def check_nesting_stack(compiler, log):
    """Require Stage 3 to compile the deepest fixture with a 6 MiB stack."""
    limit_kib = 6 * 1024
    command = [
        # A Linux compiler launched via QEMU binfmt has a separate guest stack.
        "env", f"QEMU_STACK_SIZE={limit_kib * 1024}",
        "sh", "-c", 'ulimit -c 0; ulimit -S -s "$1" || exit 125; shift; exec "$@"',
        "stack-limit", str(limit_kib), "sh", ROOT / "tests/max_nesting.sh", compiler,
    ]
    log.write(f"$ {shlex.join(map(str, command))}\n")
    log.flush()
    result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=False)
    if result.returncode == 125:
        raise RuntimeError(f"cannot set the {limit_kib} KiB stack limit; see {log.name}")
    if result.returncode:
        stack_faults = {status for fault in (signal.SIGSEGV, signal.SIGBUS)
                        for status in (-fault, 128 + fault)}
        reason = "insufficient stack headroom: " if result.returncode in stack_faults else ""
        raise RuntimeError(f"{reason}maximum parser nesting failed with a "
                           f"{limit_kib} KiB stack (exit {result.returncode}); see {log.name}")
    log.write(f"maximum parser nesting passed with a {limit_kib} KiB stack\n")
    print(f"maximum parser nesting passed with a {limit_kib} KiB stack", flush=True)


def example_checks(compiler, work, profile, target_file, log):
    """Build and run single-module, IR and manifest examples in WORK, and check that rejected inputs fail."""
    work.mkdir()
    programs = {kind: work / kind for kind in ("single", "ir", "modules")}
    example = work / "example.ir"
    for command in ([compiler, f"--target={profile}", "--emit=exe", "tests/language/compile.ccx", "-o", programs["single"]],
                    [compiler, f"--target={profile}", "--emit=ir", "tests/language/compile.ccx", "-o", example],
                    [compiler, "--emit=exe", example, "-o", programs["ir"]],
                    [compiler, "build", "tests/modules/build.ccx", f"--target-file={target_file}",
                     "-o", programs["modules"]]):
        expect_status(command, 0, log)
    for program in programs.values():
        expect_status([program], 42, log)
    expect_status([sys.executable, ROOT / "tests/file_diagnostics.py", compiler], 0, log)
    rejected = work / "rejected"
    # Each rejected input names its source position and the reason.
    invalid = {"ccx": ("module invalid;\nint main(void) { return absent(); }\n", "2:25: unknown C identifier: absent"),
               "ir": (f"ir 1\ntarget {profile}\nfunc @main() -> i32 {{\nentry:\n  br nonexistent\n}}\n",
                      "5:3: unknown branch destination: nonexistent"),
               "build": ("unknown-directive absent\n", "1:1: unknown manifest directive: unknown-directive")}
    for kind, (text, diagnostic) in invalid.items():
        source = work / f"invalid.{kind}"
        source.write_text(text)
        command = {"ccx": [compiler, f"--target={profile}", "--emit=exe", source],
                   "ir": [compiler, "--emit=exe", source],
                   "build": [compiler, "build", source]}[kind]
        expect_status([*command, "-o", rejected], 1, log, f"{source}:{diagnostic}")
        if rejected.exists():
            raise RuntimeError(f"a rejected {kind} input left {rejected}")
