"""Check indexed scalar memory encodings, source addresses, and execution."""

from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

from meta_map import read_map, text_section


TARGETS = ("aarch64-linux-lp64", "aarch64-macos-lp64")
SOURCE = Path("tests/language/indexed_memory.ccx")
OPCODES = {
    b"get_i8s": 0x38A06800, b"get_i8u": 0x38606800,
    b"get_i16s": 0x78A07800, b"get_i16u": 0x78607800,
    b"get_i32": 0xB8A07800, b"get_i64": 0xF8607800,
    b"put_i8": 0x38206800, b"put_i16": 0x78207800,
    b"put_i32": 0xB8207800, b"put_i64": 0xF8207800, b"read_after_call": 0xF8607800,
}
REGISTER_BITS = 0x001F03FF
FACT_PROBE = """
global @cells data 12, 4 = {42, 0, 0, 0, 43, 0, 0, 0, 44, 0, 0, 0};
func @read(%base: ptr, %index: i64 !fact.range(0..1)) -> i32 {
entry:
  %bytes = mul.wrap.i64 %index, 4
  %address = ptradd %base, %bytes
  %value = load i32 %address, align 4
  ret %value
}
func @cross_block(%base: ptr, %index: i64, %use: i32) -> i32 {
entry:
  %bytes = mul.wrap.i64 %index, 4
  %address = ptradd %base, %bytes
  cbr i32 %use, fetch, skip
fetch:
  %value = load i32 %address, align 4
  ret %value
skip:
  ret -1
}
func @shared_scale(%base: ptr, %index: i64) -> i64 {
entry:
  %bytes = mul.wrap.i64 %index, 8
  %address = ptradd %base, %bytes
  %value = load i64 %address, align 8
  %result = xor.i64 %value, %bytes
  ret %result
}
func @main() -> i32 {
entry:
  %base = addr @cells
  %value = call i32 @read(%base, 2)
  ret %value
}
"""


def indexed_words(image):
    _, text = text_section(image, "text")
    encodings = OPCODES.values()
    return [(4 * i, word) for i, (word,) in enumerate(struct.iter_unpack("<I", text))
            if word & ~REGISTER_BITS in encodings]


def check_locations(image, sidecar, target):
    expected_lines = {}
    for line, text in enumerate(SOURCE.read_bytes().splitlines(), 1):
        function = re.match(rb'export extern "C" \w+ (\w+)\(', text)
        if function and function[1] in OPCODES:
            expected_lines[function[1]] = line + 2
    rows = read_map(sidecar.read_text(), image, target, "text", SOURCE)
    seen = {}
    for address, word in indexed_words(image):
        row, = (row for row in rows if row[0] <= address < row[1])
        name = row[3]
        if name == b"main":
            continue
        assert name in OPCODES and name not in seen, (target, name, row)
        assert word & ~REGISTER_BITS == OPCODES[name], (target, name, hex(word))
        assert row[5] == expected_lines[name], (target, name, row)
        seen[name] = word
    assert seen.keys() == OPCODES.keys(), (target, seen)
    return seen


def check_execution(target, directory):
    machine = "aarch64" if target.endswith("-linux-lp64") else "macos-arm64"
    command = """
        . tests/runner.sh
        directory=$1
        if [ "$2" = aarch64 ]; then
            if ! find_linux_runner aarch64; then exit 0; fi
            set -- ${linux_runner:+"$linux_runner"}
        else
            if ! find_macos_runner arm64; then exit 0; fi
            set -- /usr/bin/arch -arm64
        fi
        ulimit -c 0
        for mode in O0 O1 spill; do
            actual=0
            "$@" "$directory/probe-$mode" || actual=$?
            test "$actual" -eq 42
        done
        actual=0
        "$@" "$directory/fact-unchecked" || actual=$?
        test "$actual" -eq 44
        actual=0
        "$@" "$directory/fact-checked" || actual=$?
        test "$actual" -eq 132 || test "$actual" -eq 133
        actual=0
        "$@" "$directory/fact-valid" || actual=$?
        test "$actual" -eq 43
    """
    subprocess.run(["sh", "-eu", "-c", command, "indexed-memory", directory, machine], check=True, timeout=60)


def check_cache(compiler, directory, description, legacy, source, module, *, reuse_unoptimized=True):
    manifest = directory / "cache.build"
    manifest.write_text(f"target {description}\nmodule {module} {source}\nentry {module}\n")
    binary, stats = directory / "cached", directory / "cache.stats"

    def build(profile, optimization, *options):
        subprocess.run([compiler, "build", manifest, f"--target-file={profile}", optimization,
                        *options, "-o", binary], check=True)
        return binary.read_bytes()

    cache = (f"--cache-dir={directory / 'cache'}", f"--stats={stats}")
    for optimization in ("-O0", "-O1"):
        reference = build(legacy, optimization, *cache)
        cold = build(description, optimization)
        assert (reference == cold) == (optimization == "-O0"), optimization
        assert build(description, optimization, *cache) == cold, optimization
        reused = "reused 1" in stats.read_text().splitlines()
        assert reused == (optimization == "-O0" and reuse_unoptimized), optimization
        assert build(description, optimization, *cache) == cold, optimization
        assert "reused 1" in stats.read_text().splitlines(), optimization


def check_target(compiler, parent, target):
    directory = parent / target
    directory.mkdir()
    description = Path("targets") / f"{target}.target"
    text = description.read_text()
    legacy_text = re.sub(r"^opt\.memory\.index \{\n.*?^\}\n", "", text, flags=re.M | re.S)
    assert legacy_text != text
    for name in ("aarch64-linux-lp64.target", "aarch64-linux-lp64.target.reloc", "libsystem.imports"):
        shutil.copyfile(Path("targets") / name, directory / name)
    original = directory / "legacy.target"
    original.write_text(legacy_text)
    if target.endswith("-linux-lp64"):
        shutil.copyfile(Path("targets") / f"{target}.target.reloc", directory / "legacy.target.reloc")
    spill = directory / "spill.target"
    spill.write_text(re.sub(r"^abi\.leaf\.registers .*", "abi.leaf.registers 12;", text, flags=re.M))
    if target.endswith("-linux-lp64"):
        shutil.copyfile(Path("targets") / f"{target}.target.reloc", directory / "spill.target.reloc")

    def compile_with(profile, opt, source, output, *options):
        subprocess.run([compiler, f"--target-file={profile}", opt, source, *options, "-o", output], check=True)

    object_path, sidecar = directory / "image.o", directory / "origins.map"

    def object_image(profile, opt, source=SOURCE, *options):
        compile_with(profile, opt, source, object_path, "--emit=obj", f"--meta-map={sidecar}", *options)
        return object_path.read_bytes()

    unoptimized = object_image(description, "-O0")
    assert unoptimized == object_image(original, "-O0"), target
    assert not indexed_words(unoptimized) and not indexed_words(object_image(original, "-O1")), target
    seen = check_locations(object_image(description, "-O1"), sidecar, target)
    assert seen[b"get_i32"] == 0xB8AD798C and seen[b"put_i32"] == 0xB82D798E, (target, seen)
    check_locations(object_image(spill, "-O1"), sidecar, target)

    for mode, profile, opt in (("O0", description, "-O0"), ("O1", description, "-O1"), ("spill", spill, "-O1")):
        compile_with(profile, opt, SOURCE, directory / f"probe-{mode}", "--emit=exe")
    if target.endswith("-macos-lp64"):
        check_cache(compiler, directory, description, original, SOURCE, "tests.indexed_memory")

    fact = directory / "check.ir"
    fact_text = f"ir 1\ntarget {target}\n\n" + FACT_PROBE
    fact.write_text(fact_text)
    for options in ((), ("--check-facts",)):
        access, = indexed_words(object_image(description, "-O1", fact, *options))
        assert access[1] & ~REGISTER_BITS == OPCODES[b"get_i32"], (target, access)
    compile_with(description, "-O1", fact, directory / "fact-unchecked", "--emit=exe")
    compile_with(description, "-O1", fact, directory / "fact-checked", "--emit=exe", "--check-facts")
    fact.write_text(fact_text.replace("@read(%base, 2)", "@read(%base, 1)"))
    compile_with(description, "-O1", fact, directory / "fact-valid", "--emit=exe", "--check-facts")
    check_execution(target, directory)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temporary:
        for target in TARGETS:
            check_target(sys.argv[1], Path(temporary), target)
