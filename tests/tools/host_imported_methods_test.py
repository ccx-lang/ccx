#!/usr/bin/env python3
"""Build imported methods through the compiler's host C recipes."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/modules/host_methods"
ENTRY = "tests.host_methods."
MODULES = {
    "c": (f"{ENTRY}first", "first"),
    "ir": ("runtime.text_builder", "second"),
    "parse": (f"{ENTRY}extra", "extra"),
    "target": (f"{ENTRY}consumer", "consumer"),
}
TARGET = ROOT / "targets/riscv64-linux-lp64.target"


def run(args, directory, *, expected=0, env=None):
    result = subprocess.run(args, cwd=directory, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
    if result.returncode != expected:
        raise AssertionError(f"{args}: exit {result.returncode}, expected {expected}\n{result.stdout}")
    return result.stdout


def prepare(directory):
    shutil.copyfile(ROOT / "Makefile", directory / "Makefile")
    (directory / "tools").mkdir()
    (directory / "src").mkdir()
    shutil.copyfile(FIXTURES / "consumer-local.ccx", directory / "src/consumer-local.ccx")
    for name, (module, fixture) in MODULES.items():
        shutil.copyfile(FIXTURES / f"{fixture}.ccx", directory / f"src/{name}.ccx")
        included = {"target": MODULES, "ir": ("ir", "parse")}.get(name, (name,))
        sources = "".join(f"module {MODULES[stem][0]} src/{stem}.ccx\n" for stem in included)
        if name == "target":
            sources += f"module-part {module} src/consumer-local.ccx\n"
        (directory / f"tools/{name}.ccx").write_text(f"target {TARGET}\n{sources}entry {module}\n")
        if name == "target":
            (directory / "native.ccx").write_text(f"target {TARGET}\n{sources}"
                                                  f"module {ENTRY}native_main {FIXTURES}/native_main.ccx\n"
                                                  f"entry {ENTRY}native_main\nlink {ENTRY}consumer\n")
    (directory / "driver.c").write_text("int imported_methods(void);\n"
                                        "int main(void) { return imported_methods(); }\n")


def host_build(compiler, cc, directory, sources, flags=(), driver="driver.c"):
    env = os.environ.copy()
    for key in ("MAKEFLAGS", "MFLAGS", "GNUMAKEFLAGS"):
        env.pop(key, None)
    run(["make", "ccx", f"CC={cc}", f"CFLAGS={' '.join(flags)}", f"HOST_VIEW_CCX={compiler}",
         f"HOST_VIEWS={' '.join(sources)}", "HOST_MODULE_INTERFACES=src/c.ccx src/ir.ccx",
         f"SOURCES={' '.join(sources)} {driver}"], directory, env=env)


def check(compiler, cc, native_target, runner, directory, instrumented):
    prepare(directory)
    sources = [f"build/{name}.c" for name in MODULES]
    host_build(compiler, cc, directory, sources, ["-O1", "-Werror"])
    run(["./ccx"], directory, expected=42)
    consumer = (directory / "build/target.c").read_text()
    for comment in ("/* Counts in the first module. */", "/* This constant belongs to the first module. */"):
        if comment not in consumer:
            raise AssertionError(f"host C output dropped a comment in a qualified name\n{consumer}")
    header = (directory / "build/target.c.deps.h").read_text()
    if "return " in header or "_dHidden_u4_uread" in header:
        raise AssertionError(f"dependency header emitted a method body or private method\n{header}")
    if re.search(r"\b(add|step|bias|stop|clamp|tail)\b|\} state", header):
        raise AssertionError(f"dependency header emitted a private function or object\n{header}")
    if "_Static_assert" in header or not re.search(r"\b__ccx_c_name_\w+_dSTEP_uCOUNT\s*=\s*2\b", header):
        raise AssertionError(f"dependency header retained an assertion or lost a folded enum value\n{header}")
    provider = (directory / "build/c.c").read_text()
    if provider.count("_Static_assert(sizeof(step)") != 2:
        raise AssertionError("the provider lost its file-scope or member assertion")
    source = (directory / "src/c.ccx").read_text().splitlines()
    lines = re.search(r'#line (\d+) "src/c.ccx"\n', header)
    if not lines:
        raise AssertionError(f"dependency header lost the provider location\n{header}")
    mapped = header[lines.end():].splitlines()
    wanted = next(line for line, text in enumerate(source, 1) if text.startswith("export struct Counter"))
    if "Counter {" not in mapped[wanted - int(lines[1])]:
        raise AssertionError(f"dependency header moved line {wanted}\n{header}")
    long_method = re.search(r"\b__ccx_m_\w+_uappend_uunsigned\b", header)
    if not long_method or len(long_method[0]) < 80:
        raise AssertionError(f"dependency header is missing the long method name\n{header}")
    for stem in ("c", "ir"):
        record = f"ccx.module.{MODULES[stem][0]}.Counter"
        tag = record.replace("_", "_u").replace(".", "_d")
        for name in (f"__ccx_m_tag_{tag}", f"__ccx_m_{len(record)}_u{tag}_u3_uget"):
            if name not in header:
                raise AssertionError(f"dependency header is missing {name}\n{header}")

    if native_target:
        target = ROOT / f"targets/{native_target}.target"
        run([compiler, "build", "native.ccx", f"--target-file={target}", "-o", "native"], directory)
        run([*runner, "./native"], directory, expected=42)
    if not instrumented:
        return

    # Match the compiler gate's instrumentation and drive the same host C sources.
    (directory / "ccx").unlink()
    host_build(compiler, cc, directory, sources,
               ["-O1", "-g", "-fprofile-instr-generate", "-fcoverage-mapping"])
    profile = directory / "coverage.profraw"
    run(["./ccx"], directory, expected=42, env={**os.environ, "LLVM_PROFILE_FILE": str(profile)})
    if not profile.stat().st_size:
        raise AssertionError("coverage build did not write a profile")

    (directory / "ccx").unlink()
    (directory / "fuzz.c").write_text("#include <stddef.h>\n#include <stdlib.h>\n"
                                      "int imported_methods(void);\n"
                                      "int LLVMFuzzerTestOneInput(const unsigned char *data, size_t size) {\n"
                                      "    (void)data; (void)size;\n"
                                      "    if (imported_methods() != 42) abort();\n"
                                      "    return 0;\n}\n")
    host_build(compiler, cc, directory, sources,
               ["-O1", "-g", "-fsanitize=fuzzer,address,undefined", "-fno-sanitize-recover=all"], driver="fuzz.c")
    run(["./ccx", "-runs=1"], directory)


def check_unsupported(compiler, directory):
    provider = directory / "src/c.ccx"
    original = provider.read_text()
    command = [compiler, "build", "tools/target.ccx", "--emit=host-c", "-o", "unsupported.c"]
    for definition in ("export int helper(void) { return 0; }", "export const int exported_step = 2;",
                       "export extern int late = 2;", "int late = 2;\nexport extern int late;",
                       'extern "C" int c_helper(void) { return 0; }'):
        provider.write_text(f"{original}\n{definition}\n")
        diagnostic = run(command, directory, expected=1)
        if "host C imports require declaration interfaces" not in diagnostic:
            raise AssertionError(diagnostic)
    provider.write_text(f"module {ENTRY}first;\n"
                        "export struct Counter { int value; int get(void) const; };\n")
    diagnostic = run([compiler, "build", "tools/c.ccx", "--emit=host-c", "-o", "legacy.c"],
                     directory, expected=1)
    if "host C output requires impl method definitions" not in diagnostic:
        raise AssertionError(diagnostic)
    provider.write_text(f"{original}\nimpl Counter {{\n"
                        "    int reserved(int __ccx_c_name_reserved) const { return __ccx_c_name_reserved; }\n"
                        "}\n")
    diagnostic = run(command, directory, expected=1)
    line = original.count("\n") + 3
    if f"src/c.ccx:{line}:22: reserved host C name prefix: __ccx_c_name_reserved" not in diagnostic:
        raise AssertionError(diagnostic)
    (directory / "reserved-import.ccx").write_text(f"module {ENTRY}reserved;\n"
                                                   f"import {ENTRY}extra as extra;\n"
                                                   'extern "C" int __ccx_c_user(void) { return 0; }\n')
    (directory / "reserved-import.build").write_text(f"target {TARGET}\n"
                                                    f"module {ENTRY}extra src/parse.ccx\n"
                                                    f"module {ENTRY}reserved reserved-import.ccx\n"
                                                    f"entry {ENTRY}reserved\n")
    diagnostic = run([compiler, "build", "reserved-import.build", "--emit=host-c",
                      "-o", "reserved-import.c"], directory, expected=1)
    if "reserved-import.ccx:3:16: reserved host C name prefix: __ccx_c_user" not in diagnostic:
        raise AssertionError(diagnostic)
    (directory / "long-name.ccx").write_text(f"module {ENTRY}limit;\nint {'a' * 80}(void) {{ return 0; }}\n")
    diagnostic = run([compiler, f"--target-file={TARGET}", "--emit=ir", "long-name.ccx",
                      "-o", "long-name.ir"], directory, expected=1)
    if "long-name.ccx:2:5: token exceeds length limit" not in diagnostic:
        raise AssertionError(diagnostic)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--cc", default=os.environ.get("CCX_TEST_CLANG", "clang"))
    parser.add_argument("--native-target")
    parser.add_argument("--native-runner", nargs="*", default=[])
    parser.add_argument("--instrumented", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ccx-host-methods-") as temporary:
        compiler = args.compiler.resolve()
        directory = Path(temporary)
        check(compiler, args.cc, args.native_target, args.native_runner, directory, args.instrumented)
        check_unsupported(compiler, directory)
    print("PASS imported methods in separately linked host C projections")


if __name__ == "__main__":
    main()
