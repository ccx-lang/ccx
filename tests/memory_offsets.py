"""Check scaled constant memory offsets in AArch64 ELF and Mach-O."""

from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

from indexed_memory import TARGETS, check_cache
from integer_extensions import check_execution
from meta_map import read_map, text_section
from trap_loop_layout import NATIVE_TEXT_LIMIT, capacity_shape, native_text_filler


SOURCE = Path("tests/language/memory_offsets.ccx")
EXPECTED = {
    b"load_i8s": 0x39800C00, b"load_i8u": 0x39401400,
    b"load_i16s": 0x79801000, b"load_i16u": 0x79400C00,
    b"load_i32": 0xB9800C00, b"load_i64": 0xF9400800,
    b"store_i8": 0x39001400, b"store_i16": 0x79000800,
    b"store_i32": 0xB9000400, b"store_i64": 0xF9000C00,
    b"maximum_offset": 0xF97FFC00,
}
REGISTERS = 0x3FF
BASE_REGISTER = 0x3E0
DISPLACEMENT = 0x003FFC00


def source_words(image, sidecar, target):
    _, text = text_section(image, "text")
    lines = {}
    for line, source in enumerate(SOURCE.read_bytes().splitlines(), 1):
        function = re.match(rb'export extern "C" \w+ (\w+)\(', source)
        if function and function[1] in EXPECTED:
            lines[function[1]] = line + 2
    words = {}
    for first, end, _, symbol, _, line, _ in read_map(sidecar.read_text(), image, target, "text", SOURCE):
        if symbol in EXPECTED and line != lines[symbol]:
            continue
        words.setdefault(symbol, []).extend(word for word, in struct.iter_unpack("<I", text[first:end])
                                             if word & BASE_REGISTER != BASE_REGISTER)
    assert words.keys() >= EXPECTED.keys(), (target, words.keys())
    return words


def check_words(words, target, selected, excluded=()):
    for symbol, encoding in EXPECTED.items():
        matches = [instruction for instruction in words[symbol] if instruction & ~REGISTERS == encoding]
        expected = int(selected and symbol not in excluded)
        assert len(matches) == expected, (target, symbol, expected, [hex(word) for word in words[symbol]])
    for symbol, opcode in ((b"beyond_offset", 0xF9400000), (b"negative_offset", 0xF9400000),
                           (b"shared_offset", 0xB9800000), (b"volatile_offset", 0xB9800000),
                           (b"separated_store_i16", 0x79000000)):
        assert not any(word & ~(REGISTERS | DISPLACEMENT) == opcode and word & DISPLACEMENT
                       for word in words[symbol]), (target, symbol)


def check_capacity(compiler, directory, limited, legacy):
    source, image = directory / "capacity.ir", directory / "capacity.o"

    def emit(calls, stores, profile):
        source.write_text("ir 1\ntarget aarch64-macos-lp64\n\n" + native_text_filler(calls, stores) +
                          "func @load(%base: ptr) -> i64 {\nentry:\n"
                          "  %address = ptradd %base, 16\n  %word = load i64 %address\n  ret %word\n}\n")
        subprocess.run([compiler, f"--target-file={profile}", "-O1", source, "--emit=obj", "-o", image], check=True)
        return text_section(image.read_bytes(), "text")[1]

    calls, stores = capacity_shape(lambda calls, stores: len(emit(calls, stores, legacy)), 1800)
    old_text = emit(calls, stores, legacy)
    assert len(old_text) == NATIVE_TEXT_LIMIT
    assert emit(calls, stores, limited) == old_text


def check_target(compiler, directory, target):
    directory.mkdir()
    description = Path("targets") / f"{target}.target"
    text = description.read_text()
    section = re.search(r"^opt\.memory\.offset \{\n.*?^\}\n", text, flags=re.M | re.S)
    assert section, target
    legacy = text[:section.start()] + text[section.end():]
    for name in ("aarch64-linux-lp64.target", "aarch64-linux-lp64.target.reloc", "libsystem.imports"):
        shutil.copyfile(Path("targets") / name, directory / name)

    def profile(name, content):
        path = directory / f"{name}.target"
        path.write_text(content)
        if target.endswith("-linux-lp64"):
            shutil.copyfile(Path(f"{description}.reloc"), Path(f"{path}.reloc"))
        return path

    original = profile("legacy", legacy)
    spill = profile("spill", re.sub(r"^abi\.leaf\.registers .*", "abi.leaf.registers 12;", text, flags=re.M))
    object_path, sidecar = directory / "image.o", directory / "origins.map"

    def obj(rule_set, level, source=SOURCE):
        subprocess.run([compiler, f"--target-file={rule_set}", level, "--emit=obj", f"--meta-map={sidecar}",
                        source, "-o", object_path], check=True)
        return object_path.read_bytes()

    unoptimized = obj(description, "-O0")
    check_words(source_words(unoptimized, sidecar, target), target, False)
    assert unoptimized == obj(original, "-O0"), target
    check_words(source_words(obj(original, "-O1"), sidecar, target), target, False)
    for rule_set in (description, spill):
        words = source_words(obj(rule_set, "-O1"), sidecar, target)
        check_words(words, target, True)
        assert any(word & ~BASE_REGISTER == EXPECTED[b"store_i8"] | 31 for word in words[b"store_i8"]), target

    misaligned = directory / "misaligned.ir"
    misaligned.write_text(f"""ir 1
target {target}
func @probe(%base: ptr) -> i32 {{
entry:
  %bytes = ptradd %base, 2
  %value = load i32 %bytes, align 1
  ret %value
}}
""")
    _, native = text_section(obj(description, "-O1", misaligned), "text")
    _, fallback = text_section(obj(original, "-O1", misaligned), "text")
    assert native == fallback, target

    limited = re.sub(r"^abi\.leaf\.registers .*", "abi.leaf.registers 16 17;", text, flags=re.M)
    limited = re.sub(r"^insn (?:br|ldr) ", "insn ldr.offset.low 0xf9400000 (u 4 0, u 4 0, u 15 3) "
                     r"{ 0 4 0 0; 5 4 1 0; 10 12 2 3; }" "\n" r"\g<0>", limited, count=1, flags=re.M)
    limited = limited.replace("rule mem.offset.load.i64 ldr (", "rule mem.offset.load.i64 ldr.offset.low (")
    limited = re.sub(r"^(abi\.direct\.instructions [^;]+);", r"\1 ldr.offset.low;", limited, flags=re.M)
    custom = profile("limited", limited)
    words = source_words(obj(custom, "-O1"), sidecar, target)
    check_words(words, target, True, (b"load_i64", b"maximum_offset"))
    assert 0xF9400210 in words[b"load_i64"], words[b"load_i64"]
    if target.endswith("-macos-lp64"):
        limited_legacy = re.sub(r"^abi\.leaf\.registers .*", "abi.leaf.registers 16 17;", legacy, flags=re.M)
        check_capacity(compiler, directory, custom, profile("limited-legacy", limited_legacy))
        plain, _ = re.split(r"^opt\.", text, maxsplit=1, flags=re.M)
        feature = profile("offset-only", plain + section[0])
        check_cache(compiler, directory, feature, profile("no-options", plain), SOURCE, "tests.memory_offsets")
    else:
        check_cache(compiler, directory, description, original, SOURCE, "tests.memory_offsets", reuse_unoptimized=False)
    profiles = {"default": description, "legacy": original, "spill": spill, "limited": custom}
    for name, rule_set in profiles.items():
        for level in ("-O0", "-O1"):
            subprocess.run([compiler, f"--target-file={rule_set}", level, "--emit=exe",
                            SOURCE, "-o", directory / f"{name}{level}.exe"], check=True)
    check_execution(directory, target, *profiles, check_name="memory-offsets")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temporary:
        for target in TARGETS:
            check_target(sys.argv[1], Path(temporary) / target, target)
