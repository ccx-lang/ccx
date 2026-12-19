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
# The linker places functions by module name, so this module comes before every benchmark.
PAD_MODULE = "aaa.layout_pad"
WORKLOAD_PREFIXES = ("benchmarks/", "tests/")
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


def run_logged(command, cwd, log, step, label, env=None):
    with open(log, "a") as stream:
        stream.write(f"$ {' '.join(map(str, command))}\n")
        stream.flush()
        result = subprocess.run([str(part) for part in command], cwd=cwd, env=env, stdout=stream,
                                stderr=subprocess.STDOUT)
    if result.returncode:
        raise BuildError(f"{label}: {step} failed, see {log}")


def export_tree(treeish, cache):
    """Export TREEISH into cache/trees/<tree> once and return that directory."""
    tree = git("rev-parse", f"{treeish}^{{tree}}")
    target = Path(cache) / "trees" / tree
    if target.is_dir():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{tree}.", dir=target.parent))
    archive = subprocess.Popen(["git", "archive", tree], cwd=ROOT, stdout=subprocess.PIPE)
    extracted = subprocess.run(["tar", "-x", "-C", str(staging)], stdin=archive.stdout)
    archive.stdout.close()
    if archive.wait() or extracted.returncode:
        shutil.rmtree(staging, ignore_errors=True)
        raise BuildError(f"{treeish}: export failed")
    staging.rename(target)
    return target


def host_view_revisions(makefile):
    text = makefile.read_text() if makefile.is_file() else ""
    match = re.search(r"^HOST_VIEW_REVISIONS\s*=\s*((?:.*\\\n)*.*)$", text, re.MULTILINE)
    return match.group(1).replace("\\\n", " ").split() if match else []


def build_compiler(treeish, cache, target):
    """Build the compiler of TREEISH for TARGET, reusing cache/compilers/<tree>/ccx-self."""
    cache = Path(cache)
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
            run_logged([*make, "build/host-view-seed"], source, log, "host view seed", treeish, env)
            seed.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / "build" / "host-view-seed", seed)
        make.append(f"HOST_VIEW_CCX={seed}")
    run_logged([*make, "ccx"], source, log, "make ccx", treeish, env)
    staged = directory / "ccx-self.partial"
    run_logged(["./ccx", "build", TARGETS[target]["bootstrap"], f"--target-file=targets/{target}.target", "-O1",
                "-o", staged], source, log, "self build", treeish)
    staged.rename(compiler)
    return compiler


def pad_constants(seed, layout):
    """Constants of the padding function for LAYOUT; layout 0 has no padding."""
    if layout == 0:
        return []
    generator = random.Random(f"{seed}:{layout}")
    count = generator.randint(1, 512)
    # Small constants take one move instruction and large ones two, so the length varies by single
    # instructions.
    return [generator.choice((generator.randrange(1, 1 << 16), generator.randrange(1 << 16, 1 << 31)))
            for _ in range(count)]


def pad_source(constants):
    body = "".join(f"    layout_pad_sink = {constant}u;\n" for constant in constants)
    return (f"module {PAD_MODULE};\n\nstatic volatile unsigned int layout_pad_sink;\n\n"
            f"export extern \"C\" void benchmark_layout_pad(void)\n{{\n{body}}}\n")


def rewrite_manifest(source, target_file, root_for):
    lines = []
    for line in Path(source).read_text().splitlines():
        fields = line.split()
        if fields and fields[0] == "target":
            line = f"target {target_file}"
        elif len(fields) == 3 and fields[0] == "module":
            root = root_for(fields[2])
            path = root / fields[2]
            if not path.is_file():
                raise FileNotFoundError(f"{fields[2]} is missing from {root}")
            line = f"module {fields[1]} {path}"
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
    """Build COUNT layouts of the integer benchmark; layout 0 has no padding."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    log = directory / "build.log"
    source = Path(tool_root) / TARGETS[target]["bench"]
    images = []
    for layout in range(count):
        pad = None
        if layout:
            pad = directory / f"pad-{layout}.ccx"
            pad.write_text(pad_source(pad_constants(seed, layout)))
        manifest = directory / f"layout-{layout}.build"
        manifest.write_text(bench_manifest(source, tool_root, compiler_root, target, pad))
        image = directory / f"layout-{layout}"
        run_logged([compiler, "build", manifest, "-O1", "-o", image], compiler_root, log, f"layout {layout} build",
                   str(compiler))
        data = image.read_bytes()
        images.append({"layout": layout, "image": image, "entry": entry_offset(data),
                       "sha256": hashlib.sha256(data).hexdigest()})
    if len({image["entry"] for image in images}) != len(images):
        raise BuildError("layout padding did not move the program")
    for image in images:
        image["shift"] = image["entry"] - images[0]["entry"]
    return images


def program_text_bytes(compiler, compiler_root, source_root, target, directory):
    """Text size of the compiler program of SOURCE_ROOT built by COMPILER at -O1."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    manifest = directory / "program.build"
    manifest.write_text(program_manifest(Path(source_root) / TARGETS[target]["bootstrap"], source_root,
                                         compiler_root, target))
    image = directory / "program"
    run_logged([compiler, "build", manifest, "-O1", "-o", image], compiler_root, directory / "build.log",
               "program build", str(compiler))
    return text_size(image.read_bytes())
