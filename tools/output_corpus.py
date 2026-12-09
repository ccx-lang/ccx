#!/usr/bin/env python3
"""Compiles a fixed corpus with one compiler and records a digest of every output and diagnostic.

Every compiler binary built from the same source writes the same manifest, whichever host it runs
on: the host build of each platform and every bootstrap stage. Each entry names its output relative
to the corpus directory, and every command reads its inputs relative to the repository root, so
manifests of different hosts compare byte for byte.

  output_corpus.py generate COMPILER DIRECTORY        writes DIRECTORY/corpus.txt and the outputs
  output_corpus.py compare FIRST SECOND                compares two corpus directories
  output_corpus.py job HOST STAGE3 TARGET DIRECTORY    compares the corpora of the host build and
                                                       Stage 3 and writes DIRECTORY/upload
  output_corpus.py aggregate DIRECTORY ID...           compares the uploads of bootstrap jobs
"""

import argparse
import concurrent.futures
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = "corpus.txt"
STAGE = "stage.txt"
# Compile the single-module fixtures for every target. Text IR names its own target.
TARGETS = ("riscv64-linux-lp64", "aarch64-linux-lp64", "x86-64-linux-lp64", "aarch64-macos-lp64",
           "x86-64-macos-lp64", "x86-64-windows-llp64", "riscv64-none-lp64", "wasm32-none")
HOSTED = frozenset(TARGETS[:6])
# These module fixtures supply C-linkage definitions to separately compiled callers.
MODULE_OBJECT_FIXTURES = frozenset(("tests/interop/coff/coff_abi.ccx", "tests/interop/macho/macho_abi.ccx"))
# The compiler of each bootstrap target, built as the bootstrap tools build every stage.
COMPILERS = (("riscv64-linux-lp64", "bootstrap.ccx"), ("aarch64-linux-lp64", "bootstrap.ccx"),
             ("x86-64-linux-lp64", "bootstrap.ccx"), ("aarch64-macos-lp64", "bootstrap-macos.ccx"),
             ("x86-64-macos-lp64", "bootstrap-macos.ccx"))
# Executables of the freestanding targets, which need exports or a board manifest, as tests/wasm.sh,
# tests/virt/rv64_virt.py and tools/bootstrap_linux.py build them, and the C projection of a module.
CORE_EXPORTS = [f"--wasm-export={name}={name}" for name in
                ("sum", "wide", "truncate_pointer", "widen_pointer", "offsets")]
FREESTANDING = (
    ("wasm32-none/tests/wasm/core.ccx.wasm",
     ["--target=wasm32-none", "--emit=exe", *CORE_EXPORTS, "tests/wasm/core.ccx"]),
    ("wasm32-none/tests/wasm/core.ccx.O1.wasm",
     ["--target=wasm32-none", "--emit=exe", "-O1", *CORE_EXPORTS, "tests/wasm/core.ccx"]),
    ("wasm32-none/tests/wasm/layout.ccx.ir", ["--target=wasm32-none", "--emit=ir", "tests/wasm/layout.ccx"]),
    ("wasm32-none/tests/wasm/flow.ir.wasm",
     ["--emit=exe", "--wasm-export=exchange=exchange", "--wasm-export=wide_condition=wide_condition",
      "--wasm-export=trap=trap", "tests/wasm/flow.ir"]),
    ("wasm32-none/tests/wasm/encoding.ir.wasm",
     ["--emit=exe", "--wasm-export=compute=app.math::compute", "--wasm-export=alias=app.math::compute",
      "tests/wasm/encoding.ir"]),
    ("wasm32-none/tests/wasm/memory_encoding.ir.wasm",
     ["--emit=exe", "--wasm-export=read=read", "--wasm-export=memory=@memory", "tests/wasm/memory_encoding.ir"]),
    ("wasm32-none/tests/wasm/stack.ir.wasm", ["--emit=exe", "--wasm-export=recurse=recurse", "tests/wasm/stack.ir"]),
    ("wasm32-none/tests/wasm/module.build.wasm", ["build", "tests/wasm/module.build"]),
    ("wasm32-none/tests/wasm/memory.build.wasm", ["build", "tests/wasm/memory.build"]),
    ("wasm32-none/tests/wasm/memory.build.O1.wasm", ["build", "tests/wasm/memory.build", "-O1"]),
    ("riscv64-none-lp64/tests/virt/boot.build.elf", ["build", "tests/virt/boot.build"]),
    ("riscv64-none-lp64/tests/virt/returned.build.elf", ["build", "tests/virt/returned.build"]),
    ("host-c/tests/modules/bytes_host.ccx.c", ["build", "tests/modules/bytes_host.ccx", "--emit=host-c"]),
)
TIMEOUT = 1800
# A corpus command ends with status 0, or with 1 after a diagnostic. A signal, another status or a
# timeout means that the compiler failed, even when every compiler fails alike.
NORMAL_STATUSES = frozenset(("0", "1"))


def compiler_entry(target):
    return f"compiler/{target}"


def single_modules(root):
    """Yield standalone fixtures and object providers whose module name matches their file stem."""
    for pattern in ("tests/language/*.ccx", "tests/interop/*/*.ccx", "tests/coverage/*.ccx"):
        for path in root.glob(pattern):
            with path.open() as source:
                if source.readline().strip() == f"module tests.{path.stem};":
                    yield path


def entries(root=ROOT):
    """Return (name, arguments) for every corpus entry. The output path follows the arguments."""
    result = []
    for path in sorted(single_modules(root)):
        source = path.relative_to(root).as_posix()
        for target in TARGETS:
            name = f"{target}/{source}"
            selection = [f"--target={target}"]
            if target == "wasm32-none" and source not in MODULE_OBJECT_FIXTURES:
                # Wasm has no implicit program entry, even when a module is emitted as IR or an object.
                selection.append(f"--wasm-export=main=tests.{path.stem}::main")
            result.append((f"{name}.ir", [*selection, "--emit=ir", "-O1", source]))
            result.append((f"{name}.o", [*selection, "--emit=obj", source]))
            kind = "exe" if target in HOSTED else "obj"
            result.append((f"{name}.O1.{kind}", [*selection, f"--emit={kind}", "-O1", source]))
    ir_sources = sorted(path.relative_to(root).as_posix()
                        for pattern in ("tests/ir/*.ir", "tests/interop/*/*.ir")
                        for path in root.glob(pattern))
    for source in ir_sources:
        result.append((f"ir/{source}.o", ["--emit=obj", source]))
        result.append((f"ir/{source}.O1.exe", ["--emit=exe", "-O1", source]))
    for target in TARGETS:
        result.append((f"{target}/tests/modules/build.ccx.o",
                       ["build", "tests/modules/build.ccx", f"--target-file=targets/{target}.target",
                        "--emit=obj"]))
    result.extend(FREESTANDING)
    for target, manifest in COMPILERS:
        result.append((compiler_entry(target), ["build", manifest, f"--target-file=targets/{target}.target"]))
    return result


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run_entry(compiler, directory, name, arguments):
    """Compile one entry and return its manifest line: output digest, diagnostic digest, status."""
    output = directory / "out" / name
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = subprocess.run([str(compiler), *arguments, "-o", str(output)], cwd=ROOT,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT)
        status = result.returncode if result.returncode >= 0 else f"signal-{-result.returncode}"
        diagnostic = result.stdout + result.stderr
    except subprocess.TimeoutExpired:
        status = "timeout"
        diagnostic = b""
    # Diagnostics that mention the output name it relative to the corpus directory.
    diagnostic = diagnostic.replace(os.fsencode(directory), b"$CORPUS")
    produced = digest(output.read_bytes()) if output.is_file() else "-"
    (directory / "out" / f"{name}.stderr").write_bytes(diagnostic)
    return f"{produced} {digest(diagnostic) if diagnostic else '-'} {status} {name}\n"


def generate(compiler, directory, jobs=None, out=sys.stdout):
    """Write the corpus of COMPILER to DIRECTORY. Return whether every command ended normally."""
    directory = Path(directory).resolve()
    if directory.exists():
        raise SystemExit(f"output_corpus.py: {directory} already exists")
    (directory / "out").mkdir(parents=True)
    compiler = Path(compiler).resolve()
    listed = entries()
    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs or os.cpu_count() or 1) as pool:
        lines = pool.map(lambda entry: run_entry(compiler, directory, *entry), listed)
        (directory / MANIFEST).write_text("".join(lines))
    print(f"{compiler}: {len(listed)} corpus entries in {time.monotonic() - start:.0f} s", file=out, flush=True)
    failed = failures(read_manifest(directory / MANIFEST))
    for line in failed:
        print(f"{compiler} failed: {line}", file=out)
    return not failed


def read_manifest(path):
    """Map each entry name to its manifest line."""
    result = {}
    for line in Path(path).read_text().splitlines():
        result[line.split(" ", 3)[3]] = line
    return result


def failures(manifest):
    """Return the manifest lines of the commands that did not end with a normal status."""
    return [line for line in manifest.values() if line.split(" ", 3)[2] not in NORMAL_STATUSES]


def differences(first, second):
    """Describe the entries in which two manifests differ, in the order of the first one."""
    names = [*first, *(name for name in second if name not in first)]
    return [f"{first.get(name, f'(missing) {name}')}\n  {second.get(name, f'(missing) {name}')}"
            for name in names if first.get(name) != second.get(name)]


def compare(first, second, out=sys.stdout):
    """Compare the manifests of two corpus directories and show the diagnostics that differ.

    Entries whose command did not end normally fail the comparison even when they are equal."""
    manifests = [read_manifest(Path(directory) / MANIFEST) for directory in (first, second)]
    failed = [f"{directory}: {line}" for directory, manifest in zip((first, second), manifests)
              for line in failures(manifest)]
    for line in failed:
        print(f"abnormal end: {line}", file=out)
    found = differences(*manifests)
    for difference in found:
        print(difference, file=out)
        name = difference.split("\n", 1)[0].split(" ", 3)[-1]
        for directory in (first, second):
            diagnostic = Path(directory) / "out" / f"{name}.stderr"
            if diagnostic.is_file() and diagnostic.stat().st_size:
                print(f"  {directory}: {diagnostic.read_text(errors='replace').strip()}", file=out)
    if found:
        print(f"{len(found)} corpus entries differ between {first} and {second}", file=out)
    return not found and not failed


def job(host, stage, target, directory, out=sys.stdout):
    """Compare the corpora of the host build and Stage 3, and collect what the job uploads."""
    directory = Path(directory)
    host_normal = generate(host, directory / "host", out=out)
    stage_normal = generate(stage, directory / "stage3", out=out)
    if not (host_normal and stage_normal) or not compare(directory / "host", directory / "stage3", out):
        return False
    upload = directory / "upload"
    upload.mkdir()
    shutil.copyfile(directory / "stage3" / MANIFEST, upload / MANIFEST)
    (upload / STAGE).write_text(f"{target} {digest(Path(stage).read_bytes())}\n")
    return True


def aggregate(directory, ids, out=sys.stdout):
    """Check that every expected job uploaded the same corpus and a Stage 3 equal to its entry.

    DIRECTORY holds one subdirectory per job, named by its ID, with the job's corpus.txt and its
    stage.txt, which names the bootstrap target and the SHA-256 of Stage 3."""
    directory = Path(directory)
    problems = []
    manifests = {}
    for job in ids:
        try:
            manifests[job] = read_manifest(directory / job / MANIFEST)
            target, stage = (directory / job / STAGE).read_text().split()
        except (OSError, ValueError, IndexError) as error:
            problems.append(f"{job}: no corpus or stage digest ({error})")
            continue
        for line in failures(manifests[job]):
            problems.append(f"{job}: abnormal end: {line}")
        line = manifests[job].get(compiler_entry(target), "")
        if line.split(" ", 1)[0] != stage:
            problems.append(f"{job}: Stage 3 {stage} differs from the corpus compiler for {target}: {line}")
    for job in ids[1:]:
        if ids[0] in manifests and job in manifests:
            for difference in differences(manifests[ids[0]], manifests[job]):
                problems.append(f"{ids[0]} and {job} differ:\n  {difference}")
    for job in directory.iterdir() if directory.is_dir() else ():
        if job.name not in ids:
            problems.append(f"{job.name}: unexpected corpus")
    for problem in problems:
        print(problem, file=out)
    if not problems:
        names = len(next(iter(manifests.values()), {}))
        print(f"{len(ids)} jobs produced the same {names} corpus entries", file=out)
    return not problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("generate")
    command.add_argument("compiler")
    command.add_argument("directory")
    command.add_argument("--jobs", type=int)
    command = commands.add_parser("compare")
    command.add_argument("first")
    command.add_argument("second")
    command = commands.add_parser("job")
    command.add_argument("host")
    command.add_argument("stage")
    command.add_argument("target", choices=[target for target, _ in COMPILERS])
    command.add_argument("directory")
    command = commands.add_parser("aggregate")
    command.add_argument("directory")
    command.add_argument("ids", nargs="+")
    args = parser.parse_args(argv)
    if args.command == "generate":
        return 0 if generate(args.compiler, args.directory, args.jobs) else 1
    if args.command == "compare":
        return 0 if compare(args.first, args.second) else 1
    if args.command == "job":
        return 0 if job(args.host, args.stage, args.target, args.directory) else 1
    return 0 if aggregate(args.directory, args.ids) else 1


if __name__ == "__main__":
    sys.exit(main())
