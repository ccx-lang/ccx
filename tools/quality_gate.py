#!/usr/bin/env python3
"""Build and run the hosted compiler's development gates."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile

import c_view


ROOT = Path(__file__).resolve().parent.parent
CORE = tuple(ROOT / "src" / f"{name}.ccx" for name in
             ("parse", "digest", "ir_write", "target", "ir", "ir_attributes", "optimize", "mutate",
              "code", "wasm", "elf", "macho", "coff", "pe", "pdb", "object", "c", "build")) + (
    ROOT / "runtime/text_builder.ccx",
    ROOT / "runtime/name_table.ccx",
)
HOST_OS = "darwin" if platform.system() == "Darwin" else "linux"
MACOS_CHECK_RUNNERS = ("macos-arm64", "macos-x86_64", "clang")
HOST_STREAMS = ROOT / "runtime/host_platform.ccx"
BYTE_MODULE = ROOT / "runtime/bytes.ccx"
HOST_RUNTIME = (ROOT / "runtime/host.ccx", HOST_STREAMS, BYTE_MODULE, ROOT / "runtime" / f"host_{HOST_OS}.ccx")
HOST_MODULES = (*CORE, *HOST_RUNTIME, ROOT / "runtime/args.ccx", ROOT / "src/cli.ccx",
                ROOT / "src/version.ccx", ROOT / "src/main.ccx")
UNIT_MODULES = tuple(ROOT / "tests/unit" / f"{name}.ccx" for name in ("unit", "lexer_unit", "encoding_unit", "data_unit"))
UNIT_SOURCES = (*UNIT_MODULES, *CORE, *HOST_RUNTIME)
BYTE_CHECK_SOURCE = Path("tests/modules/bytes_check.ccx")
NATIVE_COVERAGE_FIXTURE = Path("tests/coverage/native_coverage.ccx")
COVERAGE_PROCESS_SOURCE = Path("tests/coverage/native_coverage_process.ccx")
COVERAGE_PROCESS_MANIFEST = Path("tests/coverage/native_coverage_process.build")
COVERAGE_MACOS_SOURCE = Path("tests/coverage/native_coverage_macos.ccx")
COVERAGE_BRANCHES_SOURCE = Path("tests/coverage/native_coverage_branches.ccx")
COVERAGE_BRANCH_DELTAS_SOURCE = Path("tests/coverage/native_coverage_branch_deltas.ccx")
COVERAGE_REGIONS_SOURCE = Path("tests/coverage/native_coverage_regions.ccx")
COVERAGE_TEST_SOURCE = Path("tests/coverage/native_coverage_test.ccx")
COVERAGE_TEST_MANIFEST = Path("tests/coverage/native_coverage_test.build")
WARNINGS = ["-std=c11", "-Wall", "-Wextra", "-Wpedantic", "-Werror", "-Isrc"]
MIN_LINES = 88
MIN_BRANCHES = 70
# AGENTS.md (source organization): a compiler or runtime source over this many lines must be
# split by responsibility before it gains new features.
SOURCE_LIMIT = 1500
LIMITED_SOURCES = ("src", "runtime")
# Host-source mutations without an exact native counterpart. tests/native_mutation.sh requires the
# native mutants that replaced min-integer (parse.ccx) and immediate-upper-bound (target.ccx) to
# be killed.
MUTATIONS = (
    ("object-alignment", "code/finish.ccx", "(data->size + alignment - 1) & ~((types::size_t)alignment - 1)",
     "data->size", "data"),
    ("bare-entry-option", "object.ccx", "slot = &options->entry;", "slot = &options->layout;", "bare-options"),
    ("bare-target-option", "object.ccx", "if (!bare)\n        return 0;", "if (bare)\n        return 0;", "bare-options"),
    ("test-source-usage", "build/compile.ccx",
     "int test_reference = origin == types::TEST_DECLARATION_ORIGIN ||\n"
     "                             (origin && (usage->definitions[origin - 1].flags & types::DEF_TEST));",
     "int test_reference = origin == types::TEST_DECLARATION_ORIGIN;", "source_usage.sh"),
    ("production-test-directive", "c/definitions.ccx", "if (!test_syntax(c))\n                    abi::fail(loc, \"test syntax",
     "if (test && !test_syntax(c))\n                    abi::fail(loc, \"test syntax", "test_source.sh"),
    ("cache-reference-target", "build/cache.ccx", "usage->references[i].target[types::NAME_SIZE - 1]",
     "usage->references[i].target[types::NAME_SIZE - 2]", "source_usage.sh"),
    ("declarator-reference-origin", "c/types.ccx", "usage->references[first_reference].origin = i + 1;",
     "usage->references[first_reference].origin = c->reference_origin;", "source_usage.sh"),
    ("aggregate-copy-order", "c/expressions.ccx",
     "Expr to = field_object(c, dest, m, loc);\n                    Expr from = field_object(c, source, m, loc);",
     "Expr from = field_object(c, source, m, loc);\n                    Expr to = field_object(c, dest, m, loc);",
     "copy_order.sh"),
    ("array-copy-order", "c/expressions.ccx",
     "Expr to = array_object(c, dest, i, loc);\n                Expr from = array_object(c, source, i, loc);",
     "Expr from = array_object(c, source, i, loc);\n                Expr to = array_object(c, dest, i, loc);",
     "copy_order.sh"),
)


class GateError(Exception):
    pass


def oversized_sources(root=ROOT, limit=SOURCE_LIMIT):
    """The .ccx files under src/ and runtime/ of ROOT with more than LIMIT lines, as (path, lines)."""
    found = []
    for top in LIMITED_SOURCES:
        for path in sorted((root / top).rglob("*.ccx")):
            lines = len(path.read_bytes().splitlines())
            if lines > limit:
                found.append((path.relative_to(root).as_posix(), lines))
    return found


def check_source_lengths(root=ROOT):
    found = oversized_sources(root)
    if found:
        listing = ", ".join(f"{path} ({lines} lines)" for path, lines in found)
        raise GateError(f"sources over {SOURCE_LIMIT} lines must first be split by responsibility "
                        f"(AGENTS.md, source organization): {listing}")


def executable(program, llvm_bin=None):
    path = str(llvm_bin / program) if llvm_bin else program
    found = shutil.which(path)
    if not found:
        raise GateError(f"required tool is unavailable: {path}")
    return str(Path(found).resolve())


def command(args, log, env=None, expected=0, output=None):
    args = [str(arg) for arg in args]
    with log.open("a") as record:
        record.write(f"$ {shlex.join(args)}\n")
        record.flush()
        if output:
            with output.open("wb") as stdout:
                result = subprocess.run(args, cwd=ROOT, env=env, stdout=stdout, stderr=record,
                                        check=False)
        else:
            result = subprocess.run(args, cwd=ROOT, env=env, stdout=record,
                                    stderr=subprocess.STDOUT, check=False)
        record.write(f"exit status {result.returncode}\n")
    if result.returncode != expected:
        raise GateError(f"expected exit status {expected}, got {result.returncode}. See {log}")


def build(clang, sources, output, options, log):
    link = shlex.split(os.environ.get("LDFLAGS", ""))
    if HOST_STREAMS in sources:
        options = [*options, "-fno-builtin-fopen", "-fno-builtin-fread", "-fno-builtin-fwrite"]
    command([clang, *WARNINGS, *options, *sources, *link, "-o", output], log)


def rv_runner(args):
    runner = args.rv64_runner or os.environ.get("QEMU_RISCV64")
    if runner:
        return [executable(runner)]
    if platform.system() == "Linux" and platform.machine() == "riscv64":
        return []
    if shutil.which("qemu-riscv64"):
        return [executable("qemu-riscv64")]
    raise GateError("RV64 execution is required. Supply --rv64-runner or install qemu-riscv64.")


def record_layouts(clang, objcopy, compilers, report, env):
    directory = report / "record-layout"
    directory.mkdir()
    log = directory / "compare.log"
    c_source = ROOT / "tests/quality/struct_layout.c"
    plain = directory / "plain.ccx"
    methods = directory / "with-method.ccx"
    impl = directory / "with-impl.ccx"
    source = c_source.read_text()
    marker = "/* method declarations */"
    if source.count(marker) != 1:
        raise GateError("record layout fixture needs one method insertion point")
    module_source = "module test.record_layout;\n\n" + source.replace("struct Record {", "export struct Record {")
    module_source = module_source.replace("\nconst unsigned int record_layout[]",
                                          "\nexport const unsigned int record_layout[]")
    plain.write_text(module_source)
    caller = "\nexport int read(const struct Record *record) { return record->read_tag(); }\n"
    methods.write_text(module_source.replace(marker, "int read_tag(void) const;") +
                       "\nint Record::read_tag(void) const { return self->tag; }\n" + caller)
    impl.write_text(module_source + "\nimpl Record { int read_tag(void) const { return self->tag; } }\n" + caller)
    manifest = directory / "build.ccx"
    manifest.write_text("target targets/riscv64-linux-lp64.target\n"
                        f"module test.record_layout {methods}\n")
    impl_manifest = directory / "impl-build.ccx"
    impl_manifest.write_text("target targets/riscv64-linux-lp64.target\n"
                             f"module test.record_layout {impl}\n")
    lp64_target = ROOT / "targets" / "x86-64-linux-lp64.target"
    profiles = (
        (ROOT / "targets/riscv64-linux-lp64.target", "riscv64-linux-gnu", ["-march=rv64im", "-mabi=lp64"], ".rodata"),
        (ROOT / "targets/aarch64-linux-lp64.target", "aarch64-linux-gnu", [], ".rodata"),
        (lp64_target, "x86_64-linux-gnu", [], ".rodata"),
        (ROOT / "targets/x86-64-windows-llp64.target", "x86_64-pc-windows-msvc", [], ".rdata"),
    )

    def read_values(object_file, section):
        data_file = object_file.with_suffix(".bin")
        command([objcopy, f"--dump-section={section}={data_file}", object_file, os.devnull], log)
        data = data_file.read_bytes()
        if not data or len(data) % 4:
            raise GateError(f"invalid record layout data in {object_file}. See {log}")
        return tuple(value for (value,) in struct.iter_unpack("<I", data))

    for target, triple, flags, section in profiles:
        profile = target.stem
        target_option = f"--target-file={target}"
        reference = directory / f"{profile}-clang.o"
        command([clang, f"--target={triple}", *flags, "-std=c2x", "-include", "stddef.h", "-Wall", "-Wextra", "-Werror",
                 "-ffreestanding", "-fno-data-sections", "-c", c_source, "-o", reference], log)
        expected = read_values(reference, section)
        for name, compiler in compilers:
            variants = (
                ("module", [compiler, target_option, "--emit=obj", plain]),
                ("method", [compiler, "build", manifest, target_option, "--emit=obj"]),
                ("impl", [compiler, "build", impl_manifest, target_option, "--emit=obj"]),
            )
            for mode, args in variants:
                object_file = directory / f"{profile}-{name}-{mode}.o"
                command([*args, "-o", object_file], log, env)
                result = read_values(object_file, section)
                if len(result) != len(expected):
                    raise GateError(f"{profile} {name} {mode} record layout length differs from Clang. See {log}")
                for index, (actual, reference_value) in enumerate(zip(result, expected), start=1):
                    if actual != reference_value:
                        raise GateError(f"{profile} {name} {mode} record layout value {index}: "
                                        f"ccx={actual}, Clang={reference_value}. See {log}")
                with log.open("a") as record:
                    record.write(f"PASS {profile} {name} {mode}: {len(expected)} layout values match Clang\n")
            legacy_object = directory / f"{profile}-{name}-method.o"
            impl_object = directory / f"{profile}-{name}-impl.o"
            if legacy_object.read_bytes() != impl_object.read_bytes():
                raise GateError(f"{profile} {name} method objects differ between syntax forms. See {log}")
            with log.open("a") as record:
                record.write(f"PASS {profile} {name}: method declarations and impl yield identical objects\n")


def host_impl(clang, compiler, report, env):
    output = report / "impl-host.c"
    executable = report / "impl-host"
    log = report / "impl-host.log"
    command([compiler, "build", "tests/modules/impl_host_build.ccx", "--emit=host-c", "-o", output], log, env)
    original = (ROOT / "tests/modules/impl_host.ccx").read_text().splitlines()
    projected = output.read_text().splitlines()
    for statement in ("        return self->value;", "    ++calls;"):
        line = original.index(statement)
        if line >= len(projected) or projected[line] != statement:
            raise GateError(f"host C output shifted source line {line + 1}. See {output}")
    build(clang, [output], executable, ["-O1"], log)
    command([executable], log, expected=42)


def required_checks(env):
    """Return the regression-script checks this gate run must not skip."""
    checks = ["riscv64", "clang"]
    if platform.system() == "Darwin":
        checks = ["riscv64", *MACOS_CHECK_RUNNERS]
    for runner, machine in (("QEMU_AARCH64", "aarch64"), ("QEMU_X86_64", "x86_64")):
        if env.get(runner) or (platform.system() == "Linux" and platform.machine() == machine):
            checks.append(machine)
    return checks


def run_coverage_profile(runner, program, profile, log, env, args=()):
    command([*runner, program, *args], log, {**env, "CCX_PROFILE_FILE": str(profile)}, expected=42)


def pid_profile(runner, program, output, log, env, args=()):
    run_coverage_profile(runner, program, output / "pid-%p-%p.profile", log, env, args)
    profiles = list(output.glob("pid-*.profile"))
    if len(profiles) == 1:
        _, _, suffix = profiles[0].stem.partition("-")
        pid, _, repeated = suffix.partition("-")
        if pid.isdecimal() and 0 < int(pid) <= 2**31 - 1 and pid == repeated:
            return profiles[0]
    return None


def coverage_process(compiler, target, output, log, env):
    program, mapping = output / "profile-process", output / "profile-process.map"
    command([compiler, "build", COVERAGE_PROCESS_MANIFEST, f"--target-file=targets/{target}.target",
             f"--coverage-map={mapping}", "-o", program], log, env)
    return program, mapping


def killed_coverage_process(runner, program, profile, log, env):
    command(["sh", "-c", 'status=0; "$@" || status=$?; test "$status" -eq 137',
             "signal", *runner, program, "-k"], log, {**env, "CCX_PROFILE_FILE": str(profile)})


def coverage_process_count(mapping, profile, statement, log, source=COVERAGE_PROCESS_SOURCE):
    result = profile.with_suffix(".json")
    command([sys.executable, ROOT / "tools/coverage.py", mapping, profile], log, output=result)
    lines = (ROOT / source).read_text().splitlines()
    line, = (str(index) for index, text in enumerate(lines, 1) if statement in text)
    return json.loads(result.read_text())["files"][str(source)]["lines"][line]


def verify_module_coverage(tool, runner, program, mapping, profile, log, env):
    run_coverage_profile(runner, program, profile, log, env)
    result = profile.with_suffix(".json")
    command([*tool, mapping, profile], log, output=result)
    files = json.loads(result.read_text())["files"]
    for source in ("tests/modules/counter.ccx", "tests/modules/main.ccx"):
        if source not in files or not any(files[source]["lines"].values()):
            raise GateError(f"missing native coverage for {source}. See {result}")


def macos_coverage_runner(arch):
    if platform.system() == "Darwin":
        prefix = ["/usr/bin/arch", f"-{arch}"]
        if subprocess.run([*prefix, "/usr/bin/true"], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, check=False).returncode == 0:
            return prefix
    return None


def macos_coverage_program(compiler, target, output, log, env):
    program, mapping = output / "process", output / "process.map"
    command([compiler, f"--target={target}", "--emit=exe", f"--coverage-map={mapping}",
             COVERAGE_MACOS_SOURCE, "-o", program], log, env)
    return program, mapping


def native_macos_coverage(compiler, report, env):
    tool = [sys.executable, ROOT / "tools/coverage.py"]
    for target, arch in (("aarch64-macos-lp64", "arm64"), ("x86-64-macos-lp64", "x86_64")):
        output = report / target
        output.mkdir()
        log = output / "coverage.log"
        program, mapping = macos_coverage_program(compiler, target, output, log, env)
        modules, module_map, module_counts = (output / f"modules{suffix}" for suffix in ("", ".map", ".profile"))
        command([compiler, "build", "tests/modules/build.ccx", f"--target-file=targets/{target}.target",
                 f"--coverage-map={module_map}", "-o", modules], log, env)
        runner = macos_coverage_runner(arch)
        if runner is None:
            # tests/macho.sh already enforces required runner availability.
            continue
        verify_module_coverage(tool, runner, modules, module_map, module_counts, log, env)
        exited = output / "exit.profile"
        run_coverage_profile(runner, program, exited, log, env, ["-e"])
        if coverage_process_count(mapping, exited, "exit(42);", log, COVERAGE_MACOS_SOURCE) != 1:
            raise GateError(f"native coverage lost a macOS exit count. See {log}")
        normal = output / "normal.profile"
        run_coverage_profile(runner, program, normal, log, env)
        for profile in (normal, exited):
            if coverage_process_count(mapping, profile, "++callbacks;", log, COVERAGE_MACOS_SOURCE) != 1:
                raise GateError(f"native coverage lost a macOS exit callback count. See {log}")
        expanded = pid_profile(runner, program, output, log, env)
        if expanded is None or expanded.read_bytes() != normal.read_bytes():
            raise GateError(f"wrong macOS PID profile name or contents. See {log}")
        mapped_env = {**env, "CCX_PROFILE_MODE": "mmap"}
        missing = output / "missing" / "unwritable.profile"
        run_coverage_profile(runner, program, missing, log, mapped_env)
        for mode in (env, mapped_env):
            run_coverage_profile(runner, program, normal, log, mode, ["-e"])
            if expanded.read_bytes() != normal.read_bytes():
                raise GateError(f"macOS native coverage replaced an existing profile. See {log}")
            limited = output / "limited.profile"
            run_coverage_profile(["sh", "-c", 'ulimit -f 0 && exec "$@"', "limited", *runner],
                                 program, limited, log, mode)
            if limited.exists():
                raise GateError(f"macOS native coverage left an incomplete profile. See {log}")
        crash = output / "crash.profile"
        killed_coverage_process(runner, program, crash, log, env)
        if crash.exists():
            raise GateError(f"default macOS native coverage unexpectedly wrote a killed process's profile. See {log}")
        killed_coverage_process(runner, program, crash, log, mapped_env)
        if coverage_process_count(mapping, crash, "raise(9);", log, COVERAGE_MACOS_SOURCE) != 1:
            raise GateError(f"macOS mapped profile lost counts after SIGKILL. See {log}")
        if list(output.glob(".ccx-profile.*")):
            raise GateError(f"macOS native coverage left a staging file. See {log}")


def native_coverage(compiler, report, env, rv64, all_targets):
    report.mkdir()
    env = {key: value for key, value in env.items() if key not in ("CCX_PROFILE_FILE", "CCX_PROFILE_MODE")}
    profiles = [("riscv64-linux-lp64", rv64)]
    if all_targets:
        for target, runner, machine in (("aarch64-linux-lp64", "QEMU_AARCH64", "aarch64"),
                                         ("x86-64-linux-lp64", "QEMU_X86_64", "x86_64")):
            if env.get(runner):
                profiles.append((target, [env[runner]]))
            elif platform.system() == "Linux" and platform.machine() == machine:
                profiles.append((target, []))
            else:
                print(f"SKIP native coverage for {target}: supply --{machine.replace('_', '-')}-runner",
                      flush=True)
    tool = [sys.executable, ROOT / "tools/coverage.py"]
    fixture = NATIVE_COVERAGE_FIXTURE
    for target, runner in profiles:
        output = report / target
        output.mkdir()
        log = output / "coverage.log"
        executable_file = output / "coverage"
        map_file = output / "coverage.map"
        first, second, third = (output / f"{name}.profile" for name in ("first", "second", "third"))
        runs = ((first, ["yes"]), (second, []), (third, ["no"]))
        command([compiler, f"--target={target}", "--emit=exe", f"--coverage-map={map_file}",
                 fixture, "-o", executable_file], log, env)
        for profile, args in runs:
            run_coverage_profile(runner, executable_file, profile, log, env, args)
        original = first.read_bytes()
        run_coverage_profile(runner, executable_file, first, log, env)
        if first.read_bytes() != original:
            raise GateError(f"native coverage replaced an existing profile for {target}")
        expanded = pid_profile(runner, executable_file, output, log, env, ["yes"])
        if expanded is None or expanded.read_bytes() != original:
            raise GateError(f"wrong PID profile name or contents for {target}. See {output}")
        if not runner:
            limited = output / "limited.profile"
            run_coverage_profile(["sh", "-c", 'ulimit -f 0 && exec "$@"', "limited"], executable_file,
                                 limited, log, env)
            if limited.exists():
                raise GateError(f"native coverage left a truncated profile for {target}")
        forked, fork_map = coverage_process(compiler, target, output, log, env)
        run_coverage_profile(runner, forked, output / "fork-%p.profile", log, env)
        fork_profiles = sorted(output.glob("fork-*.profile"))
        if len(fork_profiles) != 2:
            raise GateError(f"native coverage lost a forked process's profile for {target}. See {output}")
        command([*tool, fork_map, *fork_profiles], log, output=output / "fork.json")
        run_coverage_profile(runner, forked, output / "failed-exec-%p.profile", log, env,
                             ["-x", output / "exec.stdout", output / "exec.stderr"])
        if (len(list(output.glob("failed-exec-*.profile"))) != 1 or
                "cannot execute" not in (output / "exec.stderr").read_text()):
            raise GateError(f"the internal exec child wrote a duplicate profile for {target}. See {log}")
        fd3_disabled, fd3_enabled, fd3_profile = (output / name for name in ("fd3-off", "fd3-on", "fd3.profile"))
        command([*runner, forked, fd3_disabled], log, env, expected=42)
        run_coverage_profile(runner, forked, fd3_profile, log, env, [fd3_enabled])
        if fd3_disabled.read_bytes() != b"fd3 sentinel\n" or fd3_enabled.read_bytes() != b"fd3 sentinel\n":
            raise GateError(f"native coverage wrote to the program's descriptor 3 for {target}")
        command([*tool, fork_map, fd3_profile], log, output=output / "fd3.json")
        for arg, syscall in (("-e", "SYS_EXIT"), ("-g", "SYS_EXIT_GROUP")):
            profile = output / f"{syscall}.profile"
            run_coverage_profile(runner, forked, profile, log, env, [arg])
            if coverage_process_count(fork_map, profile, f"linux::{syscall});", log) != 1:
                raise GateError(f"native coverage lost {syscall} counts for {target}. See {log}")
        crash = output / "crash.profile"
        killed_coverage_process(runner, forked, crash, log, env)
        if crash.exists():
            raise GateError(f"default native coverage unexpectedly wrote a killed process's profile for {target}")
        mapped = {**env, "CCX_PROFILE_MODE": "mmap"}
        killed_coverage_process(runner, forked, crash, log, mapped)
        if coverage_process_count(fork_map, crash, "linux::SYS_KILL);", log) != 1:
            raise GateError(f"mapped profile lost counts after SIGKILL for {target}. See {log}")
        normal_mapped = output / "mapped.profile"
        expected_mapped = b"CCXLIV1\0" + original[8:]
        run_coverage_profile(runner, executable_file, normal_mapped, log, mapped, ["yes"])
        if normal_mapped.read_bytes() != expected_mapped:
            raise GateError(f"mapped profile changed counts on normal exit for {target}. See {log}")
        run_coverage_profile(runner, executable_file, normal_mapped, log, mapped)
        if normal_mapped.read_bytes() != expected_mapped:
            raise GateError(f"mapped profile replaced an existing file for {target}. See {log}")
        if not runner:
            limited = output / "mapped-limited.profile"
            run_coverage_profile(["sh", "-c", 'ulimit -f 0 && exec "$@"', "limited"], executable_file,
                                 limited, log, mapped)
            if limited.exists():
                raise GateError(f"native coverage left an incomplete mapped profile for {target}")
        optimized = output / "optimized"
        optimized_map = output / "optimized.map"
        command([compiler, f"--target={target}", "--emit=exe", "-O1", f"--coverage-map={optimized_map}",
                 fixture, "-o", optimized], log, env)
        if map_file.read_bytes() != optimized_map.read_bytes():
            raise GateError(f"optimization changed the native coverage mapping for {target}")
        for baseline, args in runs:
            optimized_profile = output / f"optimized-{baseline.name}"
            run_coverage_profile(runner, optimized, optimized_profile, log, env, args)
            if baseline.read_bytes() != optimized_profile.read_bytes():
                raise GateError(f"optimization changed the native coverage counts for {target}")
        result = output / "coverage.json"
        command([*tool, map_file, first, second, third, "--min-branches=100"], log, output=result)
        source_file = json.loads(result.read_text())["files"][str(fixture)]
        unused = str(fixture.read_text().splitlines().index("    return 0;") + 1)
        counts = sorted((b["true"], b["false"]) for b in source_file["branches"])
        if source_file["lines"].get(unused) != 0 or counts != [(1, 1), (2, 1), (4, 3)]:
            raise GateError(f"unexpected native coverage counts. See {result}")
        command([*tool, map_file, first, "--min-branches=100"], log, expected=1)
        wrong = output / "wrong.profile"
        payload = bytearray(second.read_bytes())
        payload[8] ^= 1
        wrong.write_bytes(payload)
        command([*tool, map_file, wrong], log, expected=2)

    verify_coverage_formats(tool, report)

    output = report / "legacy-target"
    output.mkdir()
    target = output / "legacy.target"
    target.write_text("".join(
        line for line in (ROOT / "targets/riscv64-linux-lp64.target").read_text().splitlines(keepends=True)
        if not line.startswith(("syscall SYS_EXIT_GROUP ", "syscall SYS_RT_SIGACTION ", "syscall SYS_MMAP "))))
    log = output / "coverage.log"
    program, mapping, profile = (output / name for name in ("program", "coverage.map", "coverage.profile"))
    command([compiler, f"--target-file={target}", "--emit=exe", f"--coverage-map={mapping}",
             fixture, "-o", program], log, env)
    run_coverage_profile(rv64, program, profile, log, {**env, "CCX_PROFILE_MODE": "mmap"}, ["yes"])
    if profile.read_bytes() != (report / "riscv64-linux-lp64/first.profile").read_bytes():
        raise GateError(f"older Linux target did not fall back to exit-time coverage. See {log}")

    output = report / "modules"
    output.mkdir()
    log = output / "coverage.log"
    executable_file, map_file, profile = (output / name for name in ("coverage", "coverage.map", "coverage.profile"))
    command([compiler, "build", "tests/modules/build.ccx", f"--coverage-map={map_file}", "-o", executable_file], log, env)
    verify_module_coverage(tool, rv64, executable_file, map_file, profile, log, env)
    native_macos_coverage(compiler, report, env)


def verify_coverage_formats(tool, report):
    log = report / "profile-formats.log"
    name = b"test.ccx"
    sites = struct.pack("<IIIII", 1, 1, 0, 1, len(name)) + name
    sites += struct.pack("<IIIII", 1, 3, 1, 2, len(name)) + name
    maps = []
    for version in (1, 2, 3):
        mapping, profile, result = (report / f"map-v{version}.{suffix}" for suffix in ("map", "profile", "json"))
        data = f"CCXMAP{version}\0".encode() + bytes(32) + sites
        mapping.write_bytes(data)
        header = b"CCXPRO1\0" + hashlib.sha256(data).digest()
        counts = (4, 4, 1) if version == 3 else (4, 1, 3)
        profile.write_bytes(header + struct.pack("<QQQ", *counts))
        command([*tool, mapping, profile], log, output=result)
        maps.append(result.read_bytes())
    if maps[0] != maps[2] or maps[1] != maps[2]:
        raise GateError(f"counter expressions changed the native coverage report. See {log}")
    invalid = report / "invalid-expression.profile"
    invalid.write_bytes(header + struct.pack("<QQQ", 4, 1, 4))
    command([*tool, mapping, invalid, profile], log, expected=2)

    live, summary = report / "shared.profile", report / "shared.json"
    live.write_bytes(b"CCXLIV1\0" + invalid.read_bytes()[8:])
    command([*tool, mapping, live, profile], log, output=summary)
    branch, = json.loads(summary.read_text())["files"]["test.ccx"]["branches"]
    if (branch["true"], branch["false"]) != (5, 3):
        raise GateError(f"shared coverage did not preserve valid edge counts when merged. See {log}")

    zero = report / "uncovered.profile"
    zero.write_bytes(header + struct.pack("<QQQ", 0, 0, 0))
    thresholds = report / "thresholds.log"
    inherited = [*tool, mapping, zero, "--baseline-target=aarch64-macos-lp64"]
    command(inherited, thresholds, expected=1)
    command([*inherited, "--min-lines=0"], thresholds, expected=1)
    command([*inherited, "--min-lines=0", "--min-branches=0"], thresholds)
    command([*tool, mapping, zero], thresholds)
    diagnostics = thresholds.read_text()
    if (diagnostics.count("native coverage lines 0.00% below") != 1 or
            diagnostics.count("native coverage branches 0.00% below") != 2):
        raise GateError(f"incorrect native coverage baseline or override diagnostics. See {thresholds}")

    mutated = report / "coverage-without-defaults.py"
    original = (ROOT / "tools/coverage.py").read_text()
    source = 'minimums = recorded["minimum"]'
    if original.count(source) != 1:
        raise GateError("coverage baseline mutation has a stale source anchor")
    mutated.write_text(original.replace(source, "minimums = {}", 1))
    shutil.copyfile(ROOT / "tools/coverage_baselines.json", report / "coverage_baselines.json")
    mutant_log = report / "coverage-baseline-mutation.log"
    mutant_report = report / "coverage-baseline-mutation.json"
    command([sys.executable, mutated, mapping, zero, "--baseline-target=aarch64-macos-lp64"],
            mutant_log, output=mutant_report)
    if json.loads(mutant_report.read_text())["summary"]["lines"]["covered"]:
        raise GateError(f"coverage baseline mutation did not produce a usable report. See {mutant_log}")
    with mutant_log.open("a") as record:
        record.write("KILLED coverage-baseline-default\n")


def clang_view(module, directory):
    """Write the C view of a plain module for a Clang reference build."""
    # LLVM uses this path to exclude test sources from the coverage totals.
    view = directory / module.with_suffix(".c")
    view.parent.mkdir(parents=True, exist_ok=True)
    view.write_text(c_view.c_view((ROOT / module).read_text()))
    return view


def native_region_program(compiler, directory, runner, log, env, fixture=COVERAGE_REGIONS_SOURCE):
    program, mapping, profile = (directory / f"{fixture.stem}{suffix}" for suffix in ("", ".map", ".profile"))
    command([compiler, "--target=riscv64-linux-lp64", "--emit=exe",
             f"--coverage-map={mapping}", fixture, "-o", program], log, env)
    run_coverage_profile(runner, program, profile, log, env)
    return [sys.executable, ROOT / "tools/coverage.py", mapping, profile]


def verify_native_regions(compiler, directory, runner, env):
    directory.mkdir()
    log = directory / "regions.log"
    args = native_region_program(compiler, directory, runner, log, env)
    formats = {}
    for fmt in ("json", "text", "annotated", "lcov"):
        output = directory / fmt
        command([*args, f"--format={fmt}"], log, output=output)
        formats[fmt] = output.read_text()
    report = json.loads(formats["json"])
    file = report["files"][str(COVERAGE_REGIONS_SOURCE)]
    function_ranges = [(f["function"], f["line"], f["end_line"], f["end_column"], f["count"])
                       for f in file["functions"]]
    region_ranges = [(r["line"], r["column"], r["end_line"], r["end_column"], r["count"])
                     for r in file["regions"]]
    branch, = file["branches"]
    if (function_ranges != [("ccx.module.tests.native_coverage_regions.quiet", 2, 5, 2, 0), ("main", 7, 18, 2, 1)] or
            (9, 9, 10, 11, 1) not in region_ranges or
            (branch["line"], branch["column"], branch["end_line"], branch["end_column"]) != (12, 9, 13, 11)):
        raise GateError(f"incorrect coverage function, declaration or condition range. See {log}")
    if "1/2 (50.00%)  3/5 (60.00%)" not in formats["text"]:
        raise GateError(f"incorrect function or region summary. See {log}")
    if ("0 |     return quiet();" not in formats["annotated"] or
            "branch 9: true 1, false 0" not in formats["annotated"]):
        raise GateError(f"incorrect annotated coverage. See {log}")
    for record in ("FN:2,5,ccx.module.tests.native_coverage_regions.quiet", "FNDA:0,ccx.module.tests.native_coverage_regions.quiet", "FNF:2", "FNH:1",
                   "BRDA:12,0,0,1", "BRDA:12,0,1,0", "BRF:2", "BRH:1", "DA:12,1", "DA:17,0", "end_of_record"):
        if record not in formats["lcov"].splitlines():
            raise GateError(f"missing lcov record {record}. See {log}")
    malformed = directory / "invalid-range.map"
    data = bytearray(args[-2].read_bytes())
    struct.pack_into("<I", data, 40 + 20, 0)
    malformed.write_bytes(data)
    command([*args[:2], malformed, args[-1]], log, expected=2)
    if "invalid source range for coverage site" not in log.read_text():
        raise GateError(f"malformed coverage range lost its diagnostic. See {log}")
    unusual_source, unusual_report = directory / "form-feed.ccx", directory / "form-feed.txt"
    unusual_source.write_bytes(b"module tests.form_feed;\r\nint main(void) {\r\n    /* page\fbreak */ return 42;\r\n}\r\n")
    unusual = native_region_program(compiler, directory, runner, log, env, unusual_source)
    command([*unusual, "--format=annotated"], log, output=unusual_report)
    if "    3        1 |     /* page\fbreak */ return 42;" not in unusual_report.read_text().split("\n"):
        raise GateError(f"annotation line numbering differs from the lexer. See {log}")
    return file["regions"]


def run_covered_tests(compiler, output, target, runner, log, env, pattern, status, optimization):
    result, mapping = output / "tests.txt", output / "suite.map"
    options = [f"--runner={runner[0]}"] if runner else []
    command([compiler, "test", COVERAGE_TEST_MANIFEST, f"--target-file=targets/{target}.target",
             f"--coverage-map={mapping}", f"--filter={pattern}", "--jobs=2", optimization, *options],
            log, env, expected=status, output=result)
    prefix = "Tests: "
    directory, = (ROOT / line.removeprefix(prefix) for line in result.read_text().splitlines()
                  if line.startswith(prefix))
    return mapping, sorted(directory.glob("result-*.profile"))


def native_environment(env):
    """Select every native suite, including the mutation scores, on the host target, whatever the
    shell selected for make check or a bootstrap job."""
    result = {**env, "CCX_NATIVE_SCOPE": "full"}
    result.pop("CCX_NATIVE_TARGET", None)
    return result


def verify_native_test_coverage(compiler, directory, rv64, env):
    targets = [("riscv64-linux-lp64", rv64)]
    if macos_coverage_runner("arm64"):
        targets.append(("aarch64-macos-lp64", []))
    if macos_coverage_runner("x86_64"):
        targets.append(("x86-64-macos-lp64", []))
    tool = [sys.executable, ROOT / "tools/coverage.py"]
    for target, runner in targets:
        cases = (("passes", "*uses_*", 2, 0, [(1, 1), (0, 0)]),
                 ("fails", "*fails_after_running", 1, 1, [(1, 0), (0, 0)]),
                 ("clones", "*counts_clones", 1, 0, [(0, 0), (3, 1)]))
        for name, pattern, count, status, expected_branches in cases:
            reports = []
            for optimization in ("-O0", "-O1"):
                output = directory / target / name / optimization[1:]
                output.mkdir(parents=True)
                log = output / "test.log"
                ignored = output / "parent.profile"
                mapping, profiles = run_covered_tests(compiler, output, target, runner, log,
                                                      {**env, "CCX_PROFILE_FILE": str(ignored)},
                                                      pattern, status, optimization)
                if (ignored.exists() or len(profiles) != count or
                        any(not re.fullmatch(r"result-.*\.[1-9]\d*\.profile", profile.name) for profile in profiles)):
                    raise GateError(f"test processes did not write distinct PID-named suite profiles. See {log}")
                report = output / "coverage.json"
                command([*tool, mapping, *profiles], log, output=report)
                reports.append(json.loads(report.read_text()))
                if name == "clones" and target == "riscv64-linux-lp64":
                    assembly = output / "clone-loop.asm"
                    command([env["CCX_LLVM_OBJDUMP"], "--no-show-raw-insn",
                             "--disassemble-symbols=ccx.module.tests.coverage_suite.clone_loop",
                             profiles[0].parent / "suite"], log, output=assembly)
                    copies = len(re.findall(r"^\s*[0-9a-f]+:\s+xor\s", assembly.read_text(), re.MULTILINE))
                    if copies != (3 if optimization == "-O1" else 1):
                        raise GateError(f"coverage fixture did not exercise the expected loop copies. See {assembly}")
            file = reports[0]["files"][str(COVERAGE_TEST_SOURCE)]
            branches = [(branch["true"], branch["false"]) for branch in file["branches"]]
            if branches != expected_branches:
                raise GateError(f"incorrect coverage of selected test branches. See {output.parent}")
            if reports[0] != reports[1]:
                raise GateError(f"optimization changed native test coverage. See {output.parent}")
    output = directory / "options"
    output.mkdir()
    log = output / "options.log"
    mapping = output / "rejected.map"
    for option in ("--list", "--mutate"):
        command([compiler, "test", COVERAGE_TEST_MANIFEST, option, f"--coverage-map={mapping}"],
                log, env, expected=2)
    if mapping.exists() or "coverage requires unmodified test execution" not in log.read_text():
        raise GateError(f"missing coverage option diagnostic. See {log}")
    manifest = output / "alias.build"
    contents = (ROOT / COVERAGE_TEST_MANIFEST).read_bytes()
    manifest.write_bytes(contents)
    command([compiler, "test", manifest, f"--coverage-map={manifest}"], log, env, expected=2)
    if manifest.read_bytes() != contents or "output path matches input" not in log.read_text():
        raise GateError(f"coverage map overwrote a test build input. See {log}")


def native_branch_program(compiler, report, runner, log, env, fixture=COVERAGE_BRANCHES_SOURCE):
    tool = [sys.executable, ROOT / "tools/coverage.py"]
    results = []
    for optimization in ("-O0", "-O1"):
        program, mapping, profile, result = (report / f"{optimization[1:]}{suffix}" for suffix in
                                             ("", ".map", ".profile", ".json"))
        command([compiler, "--target=riscv64-linux-lp64", "--emit=exe", optimization,
                 f"--coverage-map={mapping}", fixture, "-o", program], log, env)
        run_coverage_profile(runner, program, profile, log, env)
        command([*tool, mapping, profile], log, output=result)
        results.append(json.loads(result.read_text()))
    if results[0] != results[1]:
        raise GateError(f"optimization changed the native coverage report. See {log}")
    return results[0]


def compare_native_branches(compiler, clang, cov, profdata, report, runner, env):
    report.mkdir()
    log = report / "branches.log"
    native = native_branch_program(compiler, report, runner, log, env)
    reference = report / "llvm"
    raw = report / "llvm.profraw"
    profile = report / "llvm.profdata"
    result = report / "llvm.json"
    build(clang, [clang_view(COVERAGE_BRANCHES_SOURCE, report)], reference,
          ["-O0", "-fprofile-instr-generate", "-fcoverage-mapping"], log)
    command([reference], log, {**env, "LLVM_PROFILE_FILE": str(raw)}, expected=42)
    command([profdata, "merge", "-sparse", raw, "-o", profile], log)
    command([cov, "export", reference, f"-instr-profile={profile}"], log, output=result)
    llvm, = json.loads(result.read_text())["data"][0]["files"]
    expected = sorted((line, col, true, false) for line, col, _, _, true, false, *_ in llvm["branches"])
    branches = native["files"][str(COVERAGE_BRANCHES_SOURCE)]["branches"]
    actual = sorted((site["line"], site["column"], site["true"] or 0, site["false"] or 0) for site in branches)
    if actual != expected:
        raise GateError(f"native and LLVM branch locations or counts differ. See {log}")
    annotated = report / "llvm.txt"
    command([cov, "show", reference, f"-instr-profile={profile}", "-show-branches=count"], log, output=annotated)
    folded = sorted((int(line), int(col), "Folded" in true, "Folded" in false) for line, col, true, false in
                    re.findall(r"Branch \((\d+):(\d+)\): \[([^,]+), ([^\]]+)\]", annotated.read_text()))
    ccx_folded = sorted((site["line"], site["column"], site["true"] is None, site["false"] is None)
                        for site in branches)
    if ccx_folded != folded:
        raise GateError(f"native and LLVM folded directions differ. See {annotated}")
    ccx = native["summary"]["branches"]
    llvm = llvm["summary"]["branches"]
    if (ccx["covered"], ccx["total"]) != (llvm["covered"], llvm["count"]):
        raise GateError(f"native and LLVM branch totals differ. See {log}")
    lcov_report = report / "native.info"
    command([sys.executable, ROOT / "tools/coverage.py", report / "O0.map", report / "O0.profile",
             "--format=lcov"], log, output=lcov_report)
    blocks = {}
    unevaluated = False
    for row in lcov_report.read_text().splitlines():
        if row.startswith("BRDA:"):
            line, block, _, taken = row.removeprefix("BRDA:").split(",")
            blocks.setdefault(line, set()).add(int(block))
            unevaluated |= taken == "-"
    if len(blocks) < 2 or any(ids != set(range(len(ids))) for ids in blocks.values()):
        raise GateError(f"lcov branch blocks must be numbered from zero on each line. See {lcov_report}")
    if not unevaluated:
        raise GateError(f"lcov did not distinguish branches that were never evaluated. See {lcov_report}")
    return native


def verify_folded_branch_deltas(compiler, clang, cov, profdata, report, runner, env):
    fixture = COVERAGE_BRANCH_DELTAS_SOURCE
    report.mkdir()
    log = report / "branches.log"
    native = native_branch_program(compiler, report, runner, log, env, fixture)
    branches = native["files"][str(fixture)]["branches"]
    ccx_counts = {(site["line"], site["column"]): (site["true"], site["false"]) for site in branches}

    reference, raw, profile, annotated = (report / file for file in ("llvm", "llvm.profraw", "llvm.profdata", "llvm.txt"))
    build(clang, [clang_view(fixture, report)], reference,
          ["-O0", "-fprofile-instr-generate", "-fcoverage-mapping", "-Wno-constant-logical-operand", "-Wno-self-assign"],
          log)
    command([reference], log, {**env, "LLVM_PROFILE_FILE": str(raw)}, expected=42)
    command([profdata, "merge", "-sparse", raw, "-o", profile], log)
    command([cov, "show", reference, f"-instr-profile={profile}", "-show-branches=count"], log, output=annotated)
    llvm_counts = {
        (int(line), int(col)): tuple(None if field == "Folded" else int(field.split(": ")[1]) for field in (yes, no))
        for line, col, yes, no in re.findall(r"Branch \((\d+):(\d+)\): \[([^,]+), ([^\]]+)\]", annotated.read_text())
    }
    # Each pair lists measured CCX counts and the alternative reported by LLVM 20. A later LLVM
    # may report the same counts as CCX for that source location.
    allowed = {
        (14, 14): ((1, None), (0, None)),  # a && 1
        (15, 9): ((1, None), (0, None)),   # 1 && 1
        (15, 14): ((1, None), (0, None)),
        (16, 9): ((None, 1), (None, 0)),   # 0 || 0
        (16, 14): ((None, 1), (None, 0)),
        (18, 20): ((1, None), (0, None)),  # 0 || (a && 1)
        (20, 10): ((1, None), (0, None)),  # (1 ? 0 : 1) || a
        (22, 10): (None, (0, None)),      # case 1 && 1
        (22, 15): (None, (0, None)),
    }
    for location in ccx_counts.keys() | llvm_counts.keys() | allowed.keys():
        ccx_count, llvm_count = ccx_counts.get(location), llvm_counts.get(location)
        measured, alternative = allowed.get(location, (ccx_count, ccx_count))
        if ccx_count != measured or llvm_count not in (measured, alternative):
            raise GateError(f"unaccounted folded branch difference at {fixture}:{location}. See {log}")


def coverage(cov, profdata, cli, unit, runtime, report):
    log = report / "coverage.log"
    profiles = sorted(report.glob("*.profraw"))
    if not profiles:
        raise GateError("no LLVM coverage profiles were produced")
    merged = report / "merged.profdata"
    command([profdata, "merge", "-sparse", *profiles, "-o", merged], log)
    options = [cli, "-object", unit, "-object", runtime, "-instr-profile", merged,
               r"-ignore-filename-regex=[/\\]tests[/\\]"]
    summary = report / "coverage.json"
    command([cov, "export", "-summary-only", *options], log, output=summary)
    command([cov, "report", *options], log, output=report / "coverage.txt")
    command([cov, "show", "-format=html", f"-output-dir={report / 'coverage'}",
             *options], log)
    data = json.loads(summary.read_text())["data"][0]
    paths = {Path(item["filename"]).resolve() for item in data["files"]}
    if any(path.name == BYTE_CHECK_SOURCE.with_suffix(".c").name for path in paths):
        raise GateError(f"LLVM coverage must exclude the bytes_check test driver. See {summary}")
    for source in (BYTE_MODULE, *HOST_MODULES):
        if source not in paths:
            raise GateError(f"LLVM coverage must include the original {source.relative_to(ROOT)} source")
    totals = data["totals"]
    line = totals["lines"]["percent"]
    branch = totals["branches"]["percent"]
    message = f"coverage: {line:.2f}% lines, {branch:.2f}% branches"
    print(message, flush=True)
    if line < MIN_LINES or branch < MIN_BRANCHES:
        raise GateError(f"{message}. Required {MIN_LINES}% lines and "
                        f"{MIN_BRANCHES}% branches. See {summary}")


def fuzz(clang, cli, host_view, report, runs):
    log = report / "fuzz.log"
    binary = report / "fuzz"
    corpus = report / "corpus"
    artifacts = report / "artifacts"
    corpus.mkdir()
    artifacts.mkdir()
    declarations = (report / "ccx-abi.h.deps.h").read_bytes()
    abi_flags = ["-DCCX_FUZZ_NAMESPACED_ABI"] if b"} __ccx_c_name_ccx_dmodule_dccx_dtypes_dTarget;" in declarations else []
    build(clang, [ROOT / "tests/quality/fuzz.c", BYTE_MODULE, *CORE],
          binary, [*host_view, *abi_flags, "-O1", "-g", "-fsanitize=fuzzer,address,undefined",
                   "-fno-sanitize-recover=all"], log)
    seed = report / "seed.o"
    env = {**os.environ, "LLVM_PROFILE_FILE": str(report / "seed.profraw")}
    command([cli, "--emit=obj", "tests/language/compile.ccx", "-o", seed], log, env)
    data_seed = report / "data-seed.o"
    command([cli, "--emit=obj", "tests/language/data_relocations.ccx", "-o", data_seed], log, env)
    external_source = report / "external-elf.c"
    external_source.write_text("static volatile int state = 41; int main(void) { return ++state; }\n")
    external_object = report / "external-elf.o"
    command([clang, "--target=riscv64-linux-gnu", "-march=rv64im", "-mabi=lp64", "-mcmodel=medany",
             "-mno-relax", "-O2", "-fno-pic", "-fno-pie", "-c", external_source, "-o", external_object], log)
    for name, kind, path in (
        ("target", b"T", ROOT / "targets/riscv64-linux-lp64.target"),
        ("wasm-target", b"T", ROOT / "targets/wasm32-none.target"),
        ("ir", b"I", ROOT / "tests/ir/rv64.ir"),
        ("ir-operations", b"I", ROOT / "tests/ir/ir_operations.ir"),
        ("optimize", b"O", ROOT / "tests/ir/optimize.ir"),
        ("promote", b"O", ROOT / "tests/ir/promote.ir"),
        ("optimize-operations", b"O", ROOT / "tests/ir/ir_operations.ir"),
        ("c", b"M", ROOT / "tests/language/members.ccx"),
        ("callbacks", b"M", ROOT / "tests/language/callbacks.ccx"),
        ("arrays", b"M", ROOT / "tests/language/arrays.ccx"),
        ("byval", b"M", ROOT / "tests/language/byval.ccx"),
        ("aggregate-returns", b"M", ROOT / "tests/language/aggregate_returns.ccx"),
        ("integer-widths", b"M", ROOT / "tests/language/integer_widths.ccx"),
        ("control", b"M", ROOT / "tests/language/noreturn.ccx"),
        ("goto", b"M", ROOT / "tests/language/goto.ccx"),
        ("volatile", b"M", ROOT / "tests/language/volatile.ccx"),
        ("memory_alignment", b"I", ROOT / "tests/ir/memory_alignment.ir"),
        ("object", b"E", seed),
        ("object-data", b"E", data_seed),
        ("external-elf", b"E", external_object),
    ):
        (corpus / name).write_bytes(kind + path.read_bytes())
    (corpus / "runtime-bytes").write_bytes(b"Babcdef")
    command([binary, f"-runs={runs}", "-max_len=16384", "-timeout=10",
             f"-artifact_prefix={artifacts}/", corpus], log)


def mutations(clang, cli, seed, host_views, report):
    for label, filename, old, new, case in MUTATIONS:
        directory = report / "mutations" / label
        directory.mkdir(parents=True)
        cli_case = case.endswith(".sh")
        sources = list(HOST_MODULES if cli_case else UNIT_SOURCES)
        original = ROOT / "src" / filename
        module = module_file(original)
        text = original.read_text()
        if text.count(old) != 1:
            raise GateError(f"mutation {label} has a stale source anchor")
        changed = directory / original.name
        changed.write_text(text.replace(old, new, 1))
        sources[sources.index(module)] = changed
        binary = directory / ("ccx" if cli_case else "unit")
        log = directory / "build.log"
        views = dict(host_views)
        views[module] = project_module(seed, directory, log, original, changed)
        build(clang, sources, binary, [*view_flags(views), "-O1"], log)
        if cli_case:
            command(["sh", ROOT / "tests" / case, binary], directory / "test.log", expected=1)
        else:
            command([binary, case], directory / "test.log", expected=2)


    directory = report / "mutations" / "module-byte-order"
    directory.mkdir(parents=True, exist_ok=True)
    source = BYTE_MODULE
    old = "return a[i] - b[i];"
    text = source.read_text()
    if text.count(old) != 1:
        raise GateError("module-byte-order mutation has a stale source anchor")
    changed = directory / "bytes.ccx"
    changed.write_text(text.replace(old, "return b[i] - a[i];", 1))
    manifest = directory / "bytes-mutation.ccx"
    manifest.write_text(f"target targets/riscv64-linux-lp64.target\nmodule runtime.bytes {changed}\n")
    host_c = directory / "bytes.c"
    binary = directory / "unit"
    log = directory / "build.log"
    # The instrumented compiler writes its profile here instead of the working directory.
    profile_env = {**os.environ, "LLVM_PROFILE_FILE": str(directory / "%p.profraw")}
    command([cli, "build", manifest, "--emit=host-c", "-o", host_c], log, profile_env)
    build(clang, [clang_view(BYTE_CHECK_SOURCE, directory), host_c], binary, ["-O1"], log)
    command([binary], directory / "test.log", expected=2)


def coverage_output_mutations(clang, seed, host_views, report, runner, env, native_branches, native_regions):
    env = {key: value for key, value in env.items() if key != "CCX_PROFILE_MODE"}
    cases = [
        ("coverage-pid-template", "pattern[1] == 'p'", "pattern[1] == 'q'"),
        ("coverage-profile-collision", "replace_nothing = 1", "replace_nothing = 0"),
        ("coverage-exit-group", "number == SYS_EXIT || (SYS_EXIT_GROUP >= 0 && number == SYS_EXIT_GROUP)",
         "number == SYS_EXIT"),
        ("coverage-mapped-counts",
         "active_counts = (unsigned long *)((unsigned char *)mapped + sizeof header);",
         "active_counts = counts;"),
    ]
    macos_arch = platform.machine()
    macos_runner = macos_coverage_runner(macos_arch)
    if macos_runner:
        cases.extend([
            ("coverage-macos-exit", "atexit(flush_profile) == 0", "0"),
            ("coverage-macos-mapped-errno", '    output_profile(1);\\n"\n    "    *__error() = saved;',
             '    output_profile(1);\\n"\n    "    (void)saved;'),
        ])
    cases.extend([
        ("coverage-logical-right", "c->coverage_condition(right, right_value, right_start, p->previous_end);", "(void)right_start;"),
        ("coverage-constant-edge", "if (known) {\n            id = self->coverage_call",
         "if (0 && known) {\n            id = self->coverage_call"),
        ("coverage-inline-true", 'self->emit("const.more", op->loc, address, 8);',
         'self->emit("const.more", op->loc, address, 0);'),
        ("coverage-source-end", "site->end = end;", "site->end.column = site->loc.column + 1;"),
        ("coverage-test-worker-path", "coverage.test_profiles = 1;", "coverage.test_profiles = 0;"),
    ])
    for label, old, new in cases:
        branch_mutant = label in ("coverage-logical-right", "coverage-constant-edge", "coverage-inline-true")
        original = ROOT / "src" / {"coverage-inline-true": "code/emit.ccx", "coverage-logical-right": "c/expressions.ccx",
                                   "coverage-constant-edge": "c/lowering.ccx",
                                   "coverage-source-end": "c/lowering.ccx",
                                   "coverage-test-worker-path": "build/mutants.ccx"}.get(label, "build/coverage.ccx")
        text = original.read_text()
        directory = report / "mutations" / label
        directory.mkdir(parents=True)
        if text.count(old) != 1:
            raise GateError(f"mutation {label} has a stale source anchor")
        changed = directory / original.name
        changed.write_text(text.replace(old, new, 1))
        views = dict(host_views)
        compiler, log = directory / "ccx", directory / "build.log"
        module = module_file(original)
        views[module] = project_module(seed, directory, log, original, changed)
        sources = [changed if source == module else source for source in HOST_MODULES]
        build(clang, sources, compiler, [*view_flags(views), "-O1"], log)
        log = directory / "test.log"
        if branch_mutant:
            result = native_branch_program(compiler, directory, runner, log, env)
            source = str(COVERAGE_BRANCHES_SOURCE)
            killed = result["files"][source]["branches"] != native_branches["files"][source]["branches"]
        elif label == "coverage-source-end":
            result = directory / "regions.json"
            command(native_region_program(compiler, directory, runner, log, env), log, output=result)
            file = json.loads(result.read_text())["files"][str(COVERAGE_REGIONS_SOURCE)]
            killed = file["regions"] != native_regions
        elif label == "coverage-test-worker-path":
            ignored = directory / "parent.profile"
            _, profiles = run_covered_tests(compiler, directory, "riscv64-linux-lp64", runner, log,
                                             {**env, "CCX_PROFILE_FILE": str(ignored)}, "*uses_*", 0, "-O0")
            killed = ignored.is_file() and not profiles
        elif label in ("coverage-pid-template", "coverage-profile-collision"):
            program, mapping = directory / "coverage", directory / "coverage.map"
            command([compiler, "--target=riscv64-linux-lp64", "--emit=exe", f"--coverage-map={mapping}",
                     NATIVE_COVERAGE_FIXTURE, "-o", program], log, env)
            if label == "coverage-pid-template":
                profile = directory / "pid-%p-%p.profile"
                if pid_profile(runner, program, directory, log, env) is not None:
                    raise GateError(f"mutation {label} still wrote a PID profile. See {log}")
            else:
                profile = directory / "existing.profile"
                profile.write_bytes(b"existing profile\n")
                run_coverage_profile(runner, program, profile, log, env)
            killed = profile.is_file() and profile.read_bytes().startswith(b"CCXPRO1\0")
        elif label in ("coverage-macos-exit", "coverage-macos-mapped-errno"):
            target = "aarch64-macos-lp64" if macos_arch == "arm64" else "x86-64-macos-lp64"
            program, _ = macos_coverage_program(compiler, target, directory, log, env)
            profile = directory / "process.profile"
            if label == "coverage-macos-exit":
                run_coverage_profile(macos_runner, program, profile, log, env, ["-e"])
                killed = not profile.exists()
            else:
                missing = directory / "missing" / "process.profile"
                command([*macos_runner, program], log, {**env, "CCX_PROFILE_FILE": str(missing),
                         "CCX_PROFILE_MODE": "mmap"}, expected=43)
                killed = not missing.exists()
        else:
            program, mapping = coverage_process(compiler, "riscv64-linux-lp64", directory, log, env)
            profile = directory / "process.profile"
            if label == "coverage-exit-group":
                run_coverage_profile(runner, program, profile, log, env, ["-g"])
                killed = not profile.exists()
            else:
                killed_coverage_process(runner, program, profile, log, {**env, "CCX_PROFILE_MODE": "mmap"})
                killed = coverage_process_count(mapping, profile, "linux::SYS_KILL);", log) == 0
        if not killed:
            raise GateError(f"could not detect the intended {label} regression. See {log}")
        with log.open("a") as record:
            record.write(f"KILLED {label}\n")


def module_overlay(directory, source, host_source):
    overlay = directory / f"{source.stem}-overlay.json"
    overlay.write_text(json.dumps({
        "version": 0,
        "use-external-names": False,
        "roots": [{"type": "file", "name": str(source), "external-contents": str(host_source)}],
    }))
    return ["-x", "c", "-ivfsoverlay", overlay, "-iquote", directory]


def module_file(source):
    """The module file that SOURCE belongs to: SOURCE itself, or for a module part the file named after
    the part's directory (src/c/types.ccx belongs to src/c.ccx)."""
    owner = source.parent.with_suffix(".ccx")
    return owner if owner.is_file() else source


def project_module(seed, directory, log, original, changed=None):
    manifest = ROOT / "tools" / f"{module_file(original).stem}.ccx"
    if changed:
        contents = manifest.read_text().replace(str(original.relative_to(ROOT)), str(changed))
        manifest = directory / f"{original.stem}-mutated-build.ccx"
        manifest.write_text(contents)
    host_source = directory / f"{original.stem}-view.c"
    command([seed, "build", manifest, "--emit=host-c", "-o", host_source], log)
    return module_overlay(directory, changed or original, host_source)


def view_flags(views):
    return [option for view in views.values() for option in view]


def run(args, report):
    check_source_lengths()
    command([sys.executable, "tools/check_markdown.py"], report / "markdown.log")
    clang = executable("clang", args.llvm_bin)
    cov = executable("llvm-cov", args.llvm_bin)
    profdata = executable("llvm-profdata", args.llvm_bin)
    objcopy = executable("llvm-objcopy", args.llvm_bin)
    qemu_system = executable(os.environ.get("QEMU_SYSTEM_RISCV64", "qemu-system-riscv64"))
    wasm_validator = executable(os.environ.get("CCX_WASM_VALIDATOR") or shutil.which("wasm-tools") or "wasm-validate")
    wasm_node = executable(os.environ.get("CCX_WASM_NODE", "node"))
    runner = rv_runner(args)
    cli = report / "ccx"
    unit = report / "unit"
    build_log = report / "build.log"
    flags = ["-O1", "-g", "-fprofile-instr-generate", "-fcoverage-mapping"]
    command([clang, "--version"], build_log)
    seed = os.environ.get("HOST_VIEW_CCX")
    if not seed:
        command(["make", f"CC={clang}", "build/host-view-seed"], build_log)
        seed = ROOT / "build/host-view-seed"
    seed = executable(seed)
    views = {source: project_module(seed, report, build_log, source)
             for source in (*HOST_MODULES, *UNIT_MODULES)}
    build(clang, HOST_MODULES, cli, [*view_flags(views), *flags], build_log)
    build(clang, UNIT_SOURCES, unit, [*view_flags(views), *flags], build_log)
    host_c = report / "runtime-bytes.c"
    runtime = report / "runtime-bytes"

    print("Running unit tests and target regressions", flush=True)
    env = {**os.environ, "LLVM_PROFILE_FILE": str(report / "%p.profraw")}
    env["CCX_MACHO_CLANG"] = clang
    env["CCX_TEST_CLANG"] = clang
    env["CCX_COFF_READOBJ"] = executable("llvm-readobj", args.llvm_bin)
    env["CCX_LLVM_OBJDUMP"] = executable("llvm-objdump", args.llvm_bin)
    env["QEMU_SYSTEM_RISCV64"] = qemu_system
    env["CCX_WASM_VALIDATOR"] = wasm_validator
    env["CCX_WASM_NODE"] = wasm_node
    if runner:
        env["QEMU_RISCV64"] = runner[0]
    if args.aarch64_runner:
        env["QEMU_AARCH64"] = str(executable(args.aarch64_runner))
    if args.x86_64_runner:
        env["QEMU_X86_64"] = str(executable(args.x86_64_runner))
    requested = env.get("CCX_REQUIRE_RUNNERS", "").split()
    env["CCX_REQUIRE_RUNNERS"] = " ".join(dict.fromkeys([*requested, *required_checks(env)]))
    env = native_environment(env)
    command([unit], report / "unit.log", env)
    for test in ("tests/tools/bootstrap_linux_test.py", "tests/tools/output_corpus_test.py", "tests/tools/native_scope_test.py",
                 "tests/tools/doc_links_test.py", "tests/tools/pre_commit_test.py", "tests/tools/pre_push_test.py",
                 "tests/tools/local_quality_test.py",
                 "tests/tools/changelog_test.py",
                 "tests/tools/c_view_test.py", "tests/tools/host_view_parts_test.py", "tests/tools/quality_gate_test.py",
                 "tests/tools/benchmark_pair_test.py",
                 "tests/tools/performance_verdict_test.py",
                 "tests/tools/performance_build_test.py",
                 "tests/tools/performance_records_test.py",
                 "tests/tools/performance_gate_test.py"):
        command([sys.executable, test], report / "bootstrap-tools.log", env)
    command([sys.executable, "tests/tools/install_test.py"], report / "install.log", env)
    invalid_pass_log = report / "invalid-ir-pass.log"
    command([unit, "invalid-ir-pass"], invalid_pass_log, env, expected=1)
    if "pipeline.ir:5:3: invalid IR after break-return: invalid basic block terminator" not in invalid_pass_log.read_text():
        raise GateError(f"invalid pass diagnostic lost its location or pass name. See {invalid_pass_log}")
    command([cli, "build", "tests/modules/bytes_host.ccx", "--emit=host-c", "-o", host_c], build_log, env)
    host_view = module_overlay(report, BYTE_MODULE, host_c)
    build(clang, [clang_view(BYTE_CHECK_SOURCE, report), BYTE_MODULE], runtime,
          [*host_view, *flags], build_log)
    command([runtime], report / "unit.log", env, expected=42)
    command(["sh", "tests/check.sh", cli], report / "compile.log", env)
    command(["sh", "tests/installed_targets.sh", cli], report / "installed-targets.log", env)
    command([sys.executable, "tests/virt/rv64_virt.py", cli, report / "rv64-virt"], report / "rv64-virt.log", env)
    command(["sh", "tests/wasm.sh", cli, "--run", report / "wasm"], report / "wasm.log", env)
    command(["sh", "tests/macho.sh", cli], report / "mach-o.log", env)
    command(["sh", "tests/macho.sh", cli, "x86-64-macos-lp64"], report / "mach-o-x86-64.log", env)
    command(["sh", "tests/elf_interop.sh", cli], report / "elf-interop.log", env)
    command(["sh", "tests/coff.sh", cli], report / "coff.log", env)
    command(["sh", "tests/pe.sh", cli], report / "pe.log", env)
    command(["sh", "tests/optimize.sh", cli], report / "optimize.log", env)
    command(["sh", "tests/native_test.sh", cli], report / "native-test.log", env)
    native = report / "reference"
    rv = report / "rv64"
    command([clang, *WARNINGS, clang_view(Path("tests/language/compile.ccx"), report), "-o", native], report / "compile.log")
    command([cli, "--emit=exe", "tests/language/compile.ccx", "-o", rv], report / "compile.log", env)
    command([native], report / "compile.log", expected=42)
    command([*runner, rv], report / "compile.log", expected=42)

    compilers = [("hosted", cli)]
    if args.compiler_under_test:
        candidate = executable(args.compiler_under_test)
        compilers.append(("candidate", candidate))
        log = report / "candidate.log"
        candidate_output = report / "candidate-rv64"
        print(f"Running candidate compiler regressions for {candidate}", flush=True)
        command(["sh", "tests/check.sh", candidate], log, env)
        command([sys.executable, "tests/virt/rv64_virt.py", candidate, report / "candidate-virt"], log, env)
        command(["sh", "tests/wasm.sh", candidate, "--run", report / "candidate-wasm"], log, env)
        command(["sh", "tests/macho.sh", candidate], log, env)
        command(["sh", "tests/macho.sh", candidate, "x86-64-macos-lp64"], log, env)
        command(["sh", "tests/elf_interop.sh", candidate], log, env)
        command(["sh", "tests/coff.sh", candidate], log, env)
        command(["sh", "tests/pe.sh", candidate], log, env)
        command(["sh", "tests/optimize.sh", candidate], log, env)
        command(["sh", "tests/native_test.sh", candidate], log, env)
        command([candidate, "--emit=exe", "tests/language/compile.ccx", "-o", candidate_output], log, env)
        command([*runner, candidate_output], log, expected=42)

    print("Comparing record layouts with Clang", flush=True)
    record_layouts(clang, objcopy, compilers, report, env)
    for name, compiler in compilers:
        directory = report / f"host-c-{name}"
        directory.mkdir()
        host_impl(clang, compiler, directory, env)
        command([sys.executable, "tests/tools/host_imported_methods_test.py", compiler,
                 "--cc", clang, "--instrumented", "--native-target", "riscv64-linux-lp64",
                 "--native-runner", *runner],
                directory / "imported-methods.log", env)
    print("Checking CCX native coverage profiles", flush=True)
    for name, compiler in compilers:
        native_coverage(compiler, report / f"native-coverage-{name}", env, runner, name == "hosted")

    print("Comparing CCX and LLVM branch counts", flush=True)
    native_branches = compare_native_branches(cli, clang, cov, profdata, report / "native-branches", runner, env)
    verify_folded_branch_deltas(cli, clang, cov, profdata, report / "native-branch-deltas", runner, env)
    native_regions = verify_native_regions(cli, report / "native-regions", runner, env)
    verify_native_test_coverage(cli, report / "native-test-coverage", runner, env)

    print("Measuring LLVM line and branch coverage", flush=True)
    coverage(cov, profdata, cli, unit, runtime, report)
    print(f"Running {args.fuzz_runs} libFuzzer iterations with ASan and UBSan", flush=True)
    command([seed, "build", "tools/abi.ccx", "--emit=host-c", "-o", report / "ccx-abi.h"], build_log)
    fuzz(clang, cli, [*view_flags(views), *host_view], report, args.fuzz_runs)
    print("Recompiling and checking curated source mutations", flush=True)
    mutations(clang, cli, seed, views, report)
    coverage_output_mutations(clang, seed, views, report, runner, env, native_branches, native_regions)


def keep_reports():
    """Return how many report directories of each kind to keep, from CCX_KEEP_REPORTS."""
    value = os.environ.get("CCX_KEEP_REPORTS", "10")
    if not value.isdigit() or int(value) < 1:
        raise GateError("CCX_KEEP_REPORTS must be a positive integer")
    return int(value)


def prune_reports(directory, pattern, keep):
    """Delete all but the newest KEEP report directories matching PATTERN."""
    runs = sorted((path for path in directory.glob(pattern) if path.is_dir()),
                  key=lambda path: path.stat().st_mtime, reverse=True)
    for path in runs[keep:]:
        shutil.rmtree(path, ignore_errors=True)


def git_output(*args, env=None):
    """Run git in the repository and return its stripped output, or None when unavailable."""
    git = shutil.which("git")
    if not git:
        return None
    try:
        result = subprocess.run([git, *args], cwd=ROOT, env=env, check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout.strip()


def content_tree():
    """Return the git tree of the working tree as `git add -A` would stage it."""
    with tempfile.TemporaryDirectory() as temporary:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temporary) / "index")}
        if git_output("add", "-A", ".", env=env) is None:
            return None
        return git_output("write-tree", env=env)


def record_pass(tree, report=None, *, check_macos=False):
    """Record that TREE passed, for tools/hooks/pre-commit in any worktree of this repository.

    The record names the measured tree, TREE without Markdown files or the top-level performance/
    directory, so a Markdown-only edit or a later performance record keeps the pass."""
    from performance_records import measured_tree
    common = git_output("rev-parse", "--git-common-dir")
    if not tree or not common:
        print("No commit record: the sources are not in a git repository", flush=True)
        return False
    measured = measured_tree(tree, repo=ROOT)
    content = content_tree()
    if not content or measured_tree(content, repo=ROOT) != measured:
        print("No commit record: the working tree changed while the gate ran", flush=True)
        return False
    records = (ROOT / common).resolve() / "ccx-quality"
    system = platform.system()
    receipt = f"head {git_output('rev-parse', 'HEAD')}\nsystem {system}\n"
    if report is not None:
        receipt = f"report {report}\n" + receipt
    # Keep the Darwin proof when a later Linux run records quality for the same tree.
    if system == "Darwin":
        write_pass(records / "macos", measured, receipt)
    if not check_macos:
        write_pass(records, measured, receipt)
    kind = "macOS passing" if check_macos else "passing"
    print(f"Recorded {kind} tree {measured}", flush=True)
    return True


def write_pass(directory, tree, receipt):
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        pending = Path(temporary) / "record"
        pending.write_text(receipt)
        pending.replace(directory / tree)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llvm-bin", type=lambda p: Path(p).resolve())
    parser.add_argument("--rv64-runner", help="path to a program that runs a single RV64 ELF")
    parser.add_argument("--aarch64-runner", help="path to a program that runs a single AArch64 ELF")
    parser.add_argument("--x86-64-runner", help="path to a program that runs a single x86-64 ELF")
    parser.add_argument("--compiler-under-test", help="compiler or wrapper to run extra regressions")
    parser.add_argument("--fuzz-runs", type=int, default=20000)
    args = parser.parse_args()
    if args.fuzz_runs < 1:
        parser.error("fuzz runs must be positive")
    try:
        keep = keep_reports()
    except GateError as error:
        parser.error(str(error))
    directory = ROOT / "build" / "quality"
    directory.mkdir(parents=True, exist_ok=True)
    report = Path(tempfile.mkdtemp(prefix="run-", dir=directory))
    prune_reports(directory, "run-*", keep)
    print(f"Reports: {report}", flush=True)
    tree = content_tree()
    try:
        run(args, report)
    except (GateError, OSError, ValueError, KeyError) as error:
        print(f"Quality gate failed: {error}", file=sys.stderr)
        return 1
    print("Quality gate passed", flush=True)
    record_pass(tree, report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
