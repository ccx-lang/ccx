#!/usr/bin/env python3
"""Builds for the performance gate: compilers from git revisions, benchmark layouts and sizes.

Every compiler is built from an exported tree: the host compiler with `make ccx`, then the compiler
that it compiles from the tree's bootstrap manifest at -O1. The gate times that second compiler and
uses it for every build. Benchmark manifests take the workloads from the tree that runs the gate and
the runtime and target package from the compiler's own tree, so both sides run the same workloads.
"""

import hashlib
import os
from pathlib import Path
import platform
import random
import re
import shutil
import struct
import subprocess
import tempfile

from benchmark_bootstrap import text_size

ROOT = Path(__file__).resolve().parent.parent
FROZEN_REVISION = "9f8c9803877533fd013aabd77eb343c3cbdf3a70"
FROZEN_PATCH = "benchmarks/frozen-source.patch"
# The linker places functions by module name, so this module comes before every benchmark.
PAD_MODULE = "aaa.layout_pad"
# Functions link in name order within an object; uppercase sorts before __ccx_m_ and ccx.module names.
MODULE_PAD = "AAA_pad_"
PAD_ATTEMPTS = 16
WORKLOAD_PREFIXES = ("benchmarks/", "tests/")
MODULE_DIRECTIVES = ("module", "module-part")
TARGETS = {
    "aarch64-macos-lp64": {"system": "Darwin", "machine": "arm64", "bootstrap": "bootstrap-macos.ccx",
                           "bench": "benchmarks/integer_macos.build"},
    "x86-64-macos-lp64": {"system": "Darwin", "machine": "x86_64", "bootstrap": "bootstrap-macos.ccx",
                          "bench": "benchmarks/integer_macos.build"},
    "aarch64-linux-lp64": {"system": "Linux", "machine": "aarch64", "bootstrap": "bootstrap.ccx",
                           "bench": "benchmarks/integer_linux.build"},
    "riscv64-linux-lp64": {"system": "Linux", "machine": "riscv64", "bootstrap": "bootstrap.ccx",
                           "bench": "benchmarks/integer_linux.build"},
    "x86-64-linux-lp64": {"system": "Linux", "machine": "x86_64", "bootstrap": "bootstrap.ccx",
                          "bench": "benchmarks/integer_linux.build"},
}


class BuildError(Exception):
    pass


def git(*args, cwd=ROOT):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def native_target():
    host = (platform.system(), platform.machine())
    for name, config in TARGETS.items():
        if (config["system"], config["machine"]) == host:
            return name
    raise ValueError(f"the performance gate does not support {host[0]} {host[1]}")


def run_logged(command, cwd, log, step, label, env=None, *, timeout=None):
    with open(log, "a") as stream:
        stream.write(f"$ {' '.join(map(str, command))}\n")
        stream.flush()
        try:
            result = subprocess.run([str(part) for part in command], cwd=cwd, env=env, stdout=stream,
                                    stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise BuildError(f"{label}: {step} timed out, see {log}") from error
    if result.returncode:
        raise BuildError(f"{label}: {step} failed, see {log}")


def archive_tree(tree, destination):
    with subprocess.Popen(["git", "archive", tree], cwd=ROOT, stdout=subprocess.PIPE) as archive:
        extracted = subprocess.run(["tar", "-x", "-C", destination], stdin=archive.stdout)
        archive.stdout.close()
        if archive.wait() or extracted.returncode:
            raise BuildError(f"{tree}: export failed")


def export_tree(treeish, cache):
    """Export TREEISH into cache/trees/<tree> once and return that directory."""
    tree = git("rev-parse", f"{treeish}^{{tree}}", cwd=ROOT)
    target = Path(cache) / "trees" / tree
    if target.is_dir():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{tree}.", dir=target.parent))
    try:
        archive_tree(tree, staging)
        staging.rename(target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return target


def migrated_frozen_source(tree, patch, digest, cache):
    """Apply PATCH to a fresh archive and publish only the complete migrated source tree."""
    target = Path(cache) / "frozen-sources" / tree / digest
    if target.is_dir():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".patch-", dir=target.parent) as temporary:
        staging = Path(temporary) / "source"
        staging.mkdir()
        archive_tree(tree, staging)
        # Git apply in a subdirectory of a checkout can silently skip paths outside that
        # subdirectory. Point it at a nonexistent Git directory to disable discovery.
        env = {**os.environ, "GIT_DIR": str(Path(temporary) / ".git")}
        result = subprocess.run(["git", "apply", "--no-index", "--whitespace=nowarn", "-"],
                                cwd=staging, env=env, input=patch, capture_output=True)
        if result.returncode:
            detail = result.stderr.decode(errors="replace").strip()
            raise BuildError(f"cannot apply {FROZEN_PATCH} to {FROZEN_REVISION}: {detail}. Update {FROZEN_PATCH}")
        try:
            staging.rename(target)
        except OSError:
            if not target.is_dir():
                raise
    return target


def host_view_revisions(makefile):
    text = makefile.read_text() if makefile.is_file() else ""
    match = re.search(r"^HOST_VIEW_REVISIONS\s*=\s*((?:.*\\\n)*.*)$", text, re.MULTILINE)
    return match.group(1).replace("\\\n", " ").split() if match else []


def build_compiler(treeish, cache, target, label=None):
    """Build the compiler of TREEISH for TARGET, reusing cache/compilers/<tree>/ccx-self. Errors name
    LABEL, by default TREEISH."""
    cache = Path(cache)
    label = label or treeish
    tree = git("rev-parse", f"{treeish}^{{tree}}")
    directory = cache / "compilers" / tree
    compiler = directory / "ccx-self"
    if compiler.is_file():
        return compiler
    source = export_tree(tree, cache)
    directory.mkdir(parents=True, exist_ok=True)
    log = directory / "build.log"
    log.write_text("")
    env = {**os.environ, "GIT_DIR": str((ROOT / git("rev-parse", "--git-common-dir")).resolve())}
    make = ["make", "CC=" + os.environ.get("CC", "cc")]
    revisions = host_view_revisions(source / "Makefile")
    if revisions:
        # The host view seed depends only on its pinned revisions, so trees share one build of it.
        key = hashlib.sha256(" ".join(revisions).encode()).hexdigest()[:16]
        seed = cache / "seeds" / key / "host-view-seed"
        if not seed.is_file():
            run_logged([*make, "build/host-view-seed"], source, log, "host view seed", label, env)
            seed.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / "build" / "host-view-seed", seed)
        make.append(f"HOST_VIEW_CCX={seed}")
    run_logged([*make, "ccx"], source, log, "make ccx", label, env)
    staged = directory / "ccx-self.partial"
    run_logged(["./ccx", "build", TARGETS[target]["bootstrap"], f"--target-file=targets/{target}.target", "-O1",
                "-o", staged], source, log, "self build", label)
    staged.rename(compiler)
    return compiler


def pad_constants(seed, layout, attempt=0, limit=512):
    """Constants of a padding function for LAYOUT; layout 0 has no padding. ATTEMPT draws another
    pad for a layout whose first one landed where an earlier layout did."""
    if layout == 0:
        return []
    generator = random.Random(f"{seed}:{layout}" + (f":{attempt}" if attempt else ""))
    count = generator.randint(1, limit)
    # Small constants take one move instruction and large ones two, so the length varies by single
    # instructions.
    return [generator.choice((generator.randrange(1, 1 << 16), generator.randrange(1 << 16, 1 << 31)))
            for _ in range(count)]


def pad_source(constants):
    body = "".join(f"    layout_pad_sink = {constant}u;\n" for constant in constants)
    return (f"module {PAD_MODULE};\n\nstatic volatile unsigned int layout_pad_sink;\n\n"
            f"export extern \"C\" void benchmark_layout_pad(void)\n{{\n{body}}}\n")


def module_pad_source(constants, index):
    """A padding function to lead a workload module, named to link before the module's own functions."""
    body = "".join(f"    ccx_layout_pad_sink = {constant}u;\n" for constant in constants)
    return (f"static volatile unsigned int ccx_layout_pad_sink;\n\n"
            f"export extern \"C\" void {MODULE_PAD}{index}(void)\n{{\n{body}}}\n\n")


def pad_workload(text, block):
    """Insert BLOCK after the module line and the imports that follow it."""
    lines = text.splitlines(keepends=True)
    if not lines or not lines[0].startswith("module "):
        raise BuildError("a workload module does not start with its module line")
    at = 1
    while at < len(lines) and (lines[at].startswith("import ") or not lines[at].strip()):
        at += 1
    return "".join(lines[:at]) + "\n" + block + "".join(lines[at:])


def workload_tree(source, tool_root, directory, constants):
    """Copy the workload sources of manifest SOURCE from TOOL_ROOT into DIRECTORY.
    Add a padding function with CONSTANTS to each primary module and return those paths."""
    paths = []
    for line in Path(source).read_text().splitlines():
        fields = line.rstrip().split(maxsplit=2)
        if len(fields) == 3 and fields[0] in MODULE_DIRECTIVES and fields[2].startswith(WORKLOAD_PREFIXES):
            original = Path(tool_root) / fields[2]
            copy = Path(directory) / fields[2]
            copy.parent.mkdir(parents=True, exist_ok=True)
            if fields[0] == "module-part":
                shutil.copyfile(original, copy)
            else:
                copy.write_text(pad_workload(original.read_text(), module_pad_source(constants, len(paths))))
                paths.append(fields[2])
    return paths


def mapped_functions(sidecar, image):
    """The functions of each object in the meta map of IMAGE: path -> (object start, [(start, name)])."""
    lines = Path(sidecar).read_text().splitlines()
    if len(lines) < 6 or not lines[0].startswith("ccx-meta-map ") or \
            lines[1] != f"sha256 {hashlib.sha256(image).hexdigest()}":
        raise BuildError(f"{sidecar} does not describe the image it was built with")
    objects, functions = {}, None
    for row in lines[6:]:
        fields = row.split()
        if fields[0] == "object":
            start, functions = int(fields[1]), {}
            objects[bytes.fromhex(fields[2]).decode()] = (start, functions)
            continue
        name, address = bytes.fromhex(fields[3]).decode(), start + int(fields[0])
        functions[name] = min(functions.get(name, address), address)
    return {path: (start, sorted((address, name) for name, address in found.items()))
            for path, (start, found) in objects.items()}


def module_shifts(sidecar, image, workloads, paths):
    """How far each padded workload module's own code starts past its object start."""
    objects = mapped_functions(sidecar, image)
    shifts = {}
    for path in paths:
        start, functions = objects.get(str(Path(workloads) / path), (0, []))
        if len(functions) < 2 or not re.search(rf"{MODULE_PAD}\d+$", functions[0][1]):
            raise BuildError(f"layout padding did not precede the functions of {path}")
        shifts[path] = functions[1][0] - start
    return shifts


def rewrite_manifest(source, target_file, root_for):
    lines = []
    for line in Path(source).read_text().splitlines():
        fields = line.rstrip().split(maxsplit=2)
        if fields and fields[0] == "target":
            line = f"target {target_file}"
        elif len(fields) == 3 and fields[0] in MODULE_DIRECTIVES:
            root = root_for(fields[2])
            path = root / fields[2]
            if not path.is_file():
                raise FileNotFoundError(f"{fields[2]} is missing from {root}")
            line = f"{fields[0]} {fields[1]} {path}"
        lines.append(line)
    if not Path(target_file).is_file():
        raise FileNotFoundError(f"{target_file} is missing")
    return lines


def bench_manifest(source, tool_root, compiler_root, target, pad):
    """Rewrite a benchmark manifest: workloads from TOOL_ROOT, the rest from COMPILER_ROOT."""
    target_file = Path(compiler_root) / "targets" / f"{target}.target"
    root_for = lambda path: Path(tool_root) if path.startswith(WORKLOAD_PREFIXES) else Path(compiler_root)
    lines = rewrite_manifest(source, target_file, root_for)
    if pad is not None:
        index = next(i for i, line in enumerate(lines) if line.startswith("target ")) + 1
        lines[index:index] = [f"module {PAD_MODULE} {pad}"]
        lines.append(f"link {PAD_MODULE}")
    return "\n".join(lines) + "\n"


def program_manifest(source, source_root, compiler_root, target):
    """Rewrite a program manifest: every module from SOURCE_ROOT, the target from COMPILER_ROOT."""
    target_file = Path(compiler_root) / "targets" / f"{target}.target"
    return "\n".join(rewrite_manifest(source, target_file, lambda path: Path(source_root))) + "\n"


def entry_offset(image):
    """Entry point of a Mach-O (LC_MAIN entryoff) or ELF64 (e_entry) executable."""
    if image.startswith(b"\xcf\xfa\xed\xfe"):
        (count,) = struct.unpack_from("<I", image, 16)
        offset = 32
        for _ in range(count):
            command, size = struct.unpack_from("<II", image, offset)
            if command == 0x80000028:
                return struct.unpack_from("<Q", image, offset + 8)[0]
            offset += size
        raise ValueError("Mach-O image without LC_MAIN")
    if image.startswith(b"\x7fELF\x02\x01"):
        return struct.unpack_from("<Q", image, 24)[0]
    raise ValueError("not a 64-bit little-endian Mach-O or ELF image")


def build_layouts(compiler, compiler_root, tool_root, target, seed, count, directory):
    """Build COUNT layouts of the integer benchmark; layout 0 has no padding.

    Objects with aligned loops keep their offset within a cache line, so a pad module ahead of the
    program moves the rest in whole lines. Each workload module is also led by its own pad, which moves the functions
    up to its first aligned one by single instructions. A layout whose entry lands where an earlier
    one did is rebuilt with another program pad."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    log = directory / "build.log"
    source = Path(tool_root) / TARGETS[target]["bench"]
    images, entries = [], set()
    for layout in range(count):
        workloads, paths = Path(tool_root), []
        if layout:
            workloads = directory / f"workloads-{layout}"
            paths = workload_tree(source, tool_root, workloads, pad_constants(f"{seed}:module", layout, limit=16))
        for attempt in range(PAD_ATTEMPTS if layout else 1):
            pad = None
            if layout:
                pad = directory / f"pad-{layout}.ccx"
                pad.write_text(pad_source(pad_constants(seed, layout, attempt)))
            manifest = directory / f"layout-{layout}.build"
            manifest.write_text(bench_manifest(source, workloads, compiler_root, target, pad))
            image, sidecar = directory / f"layout-{layout}", directory / f"layout-{layout}.map"
            run_logged([compiler, "build", manifest, "-O1", f"--meta-map={sidecar}", "-o", image], compiler_root,
                       log, f"layout {layout} build", str(compiler))
            data = image.read_bytes()
            entry = entry_offset(data)
            if entry not in entries:
                break
        else:
            raise BuildError("layout padding did not move the program")
        entries.add(entry)
        shifts = module_shifts(sidecar, data, workloads, paths)
        images.append({"layout": layout, "image": image, "entry": entry, "attempt": attempt,
                       "module_shift": shifts, "sha256": hashlib.sha256(data).hexdigest()})
    for image in images:
        image["shift"] = image["entry"] - images[0]["entry"]
        image["module_shift"] = image["module_shift"] or dict.fromkeys(images[-1]["module_shift"], 0)
    return images


def build_program(compiler, compiler_root, source_root, target, level, directory, *, timeout=None):
    """Build the compiler program of SOURCE_ROOT with COMPILER at LEVEL."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    manifest = directory / "program.build"
    manifest.write_text(program_manifest(Path(source_root) / TARGETS[target]["bootstrap"], source_root,
                                         compiler_root, target))
    image = directory / "program"
    run_logged([compiler, "build", manifest, f"-{level}", "-o", image], compiler_root, directory / "build.log",
               "program build", str(compiler), timeout=timeout)
    return image


def program_text_bytes(compiler, compiler_root, source_root, target, directory, *, timeout=None):
    """Text size of the compiler program of SOURCE_ROOT built by COMPILER at -O1."""
    image = build_program(compiler, compiler_root, source_root, target, "O1", directory, timeout=timeout)
    return text_size(image.read_bytes())
