"""Check AArch64 scalar ADD/SUB immediates and register fallback."""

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


# Golden words exclude the low ten bits that select the two registers.
CASES = (
    ("add_negative_word", "add", 32, -4095, 0x513FFC00),
    ("sub_limit_word", "sub", 32, 4095, 0x513FFC00),
    ("add_shift_word", "add", 32, 4096, 0x11400400),
    ("add_negative_shift_word", "add", 32, -4096, 0x51400400),
    ("sub_negative_max_word", "sub", 32, -16773120, 0x117FFC00),
    ("sub_shift_long", "sub", 64, 4096, 0xD1400400),
    ("sub_negative_shift_long", "sub", 64, -4096, 0x91400400),
    ("add_max_long", "add", 64, 16773120, 0x917FFC00),
    ("add_negative_max_long", "add", 64, -16773120, 0xD17FFC00),
    ("sub_unaligned_word", "sub", 32, 4097, None),
    ("add_large_word", "add", 32, 16777216, None),
    ("sub_min_word", "sub", 32, -2147483648, None),
    ("add_unaligned_long", "add", 64, -4097, None),
    ("add_large_long", "add", 64, 16777216, None),
    ("sub_min_long", "sub", 64, -9223372036854775808, None),
)


def fixture(path, target):
    header = [f"ir 1\ntarget {target}\n"]
    functions = []
    main = ["func @main() -> i32 {", "entry:"]
    expected = {}
    checks = "0"
    for number, (name, operation, bits, literal, word) in enumerate(CASES, 1):
        location = 4 * number
        width = f"i{bits}"
        header.append(f'!{number} = distinct src.construct {{kind: "{operation}", '
                      f'loc: "{path}":{location}:1, key: {{ordinal: {number}, symbol: "{name}"}}}}')
        functions.extend((f"func @{name}(%value: {width}) -> {width} {{", "entry:",
                          f"  %result = {operation}.wrap.{width} %value, {literal} !origin(!{number})",
                          "  ret %result", "}"))
        expected[name.encode()] = (location, word)
        sign = 1 << (bits - 1)
        delta = literal if operation == "add" else -literal
        for case, operand in enumerate((0, -1, sign - 1, -sign)):
            key = f"{name}{case}"
            result = (operand + delta + sign) % (2 * sign) - sign
            main.extend((f"  %actual_{key} = call {width} @{name}({operand})",
                         f"  %wrong_{key} = cmp ne {width} %actual_{key}, {result}",
                         f"  %status_{key} = or.i32 {checks}, %wrong_{key}"))
            checks = f"%status_{key}"
    main.extend((f"  %status = sub.wrap.i32 42, {checks}", "  ret %status", "}"))
    path.write_text("\n".join((*header, *functions, *main, "")))
    return expected


def check_words(image, sidecar, target, source, expected, profile, optimized):
    _, text = text_section(image, "text")
    seen = {symbol: [] for symbol in expected}
    for begin, end, _, symbol, _, line, _ in read_map(sidecar.read_text(), image, target, "text", source):
        if symbol not in expected or line != expected[symbol][0]:
            continue
        seen[symbol].extend(word for (word,) in struct.iter_unpack("<I", text[begin:end]))
    for symbol, instructions in seen.items():
        golden = expected[symbol][1]
        wanted = [golden] if optimized and golden is not None else []
        # Ignore register copies and ADD on x10 used to materialize the right operand.
        words = [word for word in instructions if word & 0x3F800000 == 0x11000000 and word & 0x3FFC00
                 and word & 0x3FF != (10 | (10 << 5))]
        assert [word & ~0x3FF for word in words] == wanted, (target, profile, symbol, words, wanted)
        if wanted and profile == "no-registers":
            assert words[0] & 0x3FF == 9 | (9 << 5), (target, profile, symbol, words)
        if not wanted:
            assert any(word & 0x1F200000 == 0x0B000000 for word in instructions), (target, profile, symbol)


def check_capacity(compiler, folder, limited, legacy):
    source, image = folder / "capacity.ir", folder / "capacity.o"

    def emit(calls, stores, selected):
        source.write_text("ir 1\ntarget aarch64-macos-lp64\n\n" + native_text_filler(calls, stores) +
                          "func @one(%value: i64) -> i64 {\nentry:\n"
                          "  %result = sub.wrap.i64 %value, 4096\n  ret %result\n}\n")
        subprocess.run([compiler, f"--target-file={selected}", "-O1", source, "--emit=obj", "-o", image], check=True)
        return text_section(image.read_bytes(), "text")[1]

    calls, stores = capacity_shape(lambda calls, stores: len(emit(calls, stores, legacy)), 1800)
    old_text = emit(calls, stores, legacy)
    assert len(old_text) == NATIVE_TEXT_LIMIT
    assert emit(calls, stores, limited) == old_text


def check_target(compiler, root, target):
    folder = root / target
    folder.mkdir()
    description = Path("targets") / f"{target}.target"
    content = description.read_text()
    section = re.search(r"^opt\.arithmetic\.immediate \{\n.*?^\}\n", content, flags=re.M | re.S)
    assert section
    legacy = content[:section.start()] + content[section.end():]
    for name in ("aarch64-linux-lp64.target", "aarch64-linux-lp64.target.reloc", "libsystem.imports"):
        shutil.copyfile(Path("targets") / name, folder / name)

    def profile(name, text):
        path = folder / f"{name}.target"
        path.write_text(text)
        if target.endswith("-linux-lp64"):
            shutil.copyfile(Path(f"{description}.reloc"), Path(f"{path}.reloc"))
        return path

    no_registers = re.sub(r"^abi\.(?:leaf\.registers|call\.preserved|direct\.instructions) .*;\n",
                          "", content, flags=re.M)
    restricted = re.sub(r"^abi\.leaf\.registers .*;", "abi.leaf.registers 16 17;", content, flags=re.M)
    # The allocated registers are outside this rule's encoding.
    restricted = re.sub(r"^  insn addsub\.imm.*$", lambda m: m[0].replace("u 5 0", "u 4 0")
                        .replace("0 5 0 0;", "0 4 0 0;").replace("5 5 1 0;", "5 4 1 0;"), restricted, flags=re.M)
    profiles = {
        "original": description,
        "legacy": profile("legacy", legacy),
        "no-registers": profile("no-registers", no_registers),
        "limited": profile("limited", restricted),
    }
    source = folder / "arithmetic.ir"
    expected = fixture(source, target)
    if target.endswith("-linux-lp64"):
        incomplete = profile("incomplete", re.sub(r"^  rule addsub\.i64\.imm .*\n", "", content, flags=re.M))
        failure = subprocess.run([compiler, f"--target-file={incomplete}", "-O1", source,
                                  "--emit=obj", "-o", folder / "unexpected.o"], capture_output=True, text=True)
        assert failure.returncode == 1 and "arithmetic immediates require exactly their own rules" in failure.stderr
    for name, selected in profiles.items():
        for mode in ("-O0", "-O1"):
            command = [compiler, f"--target-file={selected}", mode, source]
            obj, meta, exe = (folder / f"{name}{mode}.{suffix}" for suffix in ("o", "map", "exe"))
            subprocess.run([*command, "--emit=obj", f"--meta-map={meta}", "-o", obj], check=True)
            optimized = mode == "-O1" and name in ("original", "no-registers")
            check_words(obj.read_bytes(), meta, target, source, expected, name, optimized)
            subprocess.run([*command, "--emit=exe", "-o", exe], check=True)
    assert (folder / "original-O0.o").read_bytes() == (folder / "legacy-O0.o").read_bytes()
    if target.endswith("-macos-lp64"):
        limited_legacy = re.sub(r"^opt\.arithmetic\.immediate \{\n.*?^\}\n", "", restricted, flags=re.M | re.S)
        check_capacity(compiler, folder, profiles["limited"], profile("limited-legacy", limited_legacy))
        cache_source = folder / "cache.ccx"
        cache_source.write_text("module tests.arithmetic_immediates;\n"
                                "int main(void) { volatile int value = 4138; return value - 4096; }\n")
        plain, _ = re.split(r"^opt\.", content, maxsplit=1, flags=re.M)
        check_cache(compiler, folder, profile("cache-feature", plain + section[0]),
                    profile("cache-legacy", plain), cache_source, "tests.arithmetic_immediates")
    check_execution(folder, target, *profiles, check_name="arithmetic-immediates")


if __name__ == "__main__":
    compiler = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as temporary:
        for target in TARGETS:
            check_target(compiler, Path(temporary), target)
