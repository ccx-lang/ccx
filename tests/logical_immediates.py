"""Check AArch64 scalar logical masks, source anchors, and fallback."""

from pathlib import Path
import operator
import re
import shutil
import struct
import subprocess
import sys
import tempfile

from indexed_memory import TARGETS, check_cache
from integer_extensions import check_execution
from meta_map import read_map, text_section


SOURCE = Path("tests/language/logical_immediates.ccx")
MODULE = "tests.logical_immediates"
OPCODES = {"and": 0x12000000, "or": 0x32000000, "xor": 0x52000000}
OPERATIONS = {"and": operator.and_, "or": operator.or_, "xor": operator.xor}
CASES = (
    ("and_word", "and", 32, 0x80000001, True),
    ("and_word_live", "and", 32, 0x80000001, True),
    ("or_word", "or", 32, 0x00FF00FF, True),
    ("xor_word", "xor", 32, 0x55555555, True),
    ("and_long", "and", 64, 0xFF000000000000FF, True),
    ("or_long", "or", 64, 0x0000FFFF0000FFFF, True),
    ("xor_long", "xor", 64, 0x7FFF00007FFF0000, True),
    ("fallback_word", "and", 32, 0x12345678, False),
    ("fallback_long", "or", 64, 0x123456789ABCDEF0, False),
)
OPCODE_MASK = 0xFF800000


def signed(value, bits):
    return value if value < (1 << (bits - 1)) else value - (1 << bits)


def write_fixture(source, target):
    header = [f"ir 1\ntarget {target}\n"]
    functions = []
    main = ["func @main() -> i32 {", "entry:"]
    expected = {}
    checks = "0"
    for number, (name, operation, bits, mask, encodable) in enumerate(CASES, 1):
        location = 10 * number
        opcode = OPCODES[operation] | (0x80000000 if bits == 64 else 0)
        expected[name.encode()] = (location, opcode, bits, mask, encodable)
        header.append(f'!{number} = distinct src.construct {{kind: "{operation}", '
                      f'loc: "{source}":{location}:1, key: {{ordinal: {number}, symbol: "{name}"}}}}')
        width = f"i{bits}"
        functions.extend((f"func @{name}(%value: {width}) -> {width} {{", "entry:",
                          f"  %result = {operation}.{width} %value, {signed(mask, bits)} !origin(!{number})"))
        if name == "and_word_live":
            functions.extend((f"  %mix = xor.{width} %result, %value", "  ret %mix", "}"))
        else:
            functions.extend(("  ret %result", "}"))
        for case, operand in enumerate((0, (1 << bits) - 1, 0xD4D59831ABCD6513 & ((1 << bits) - 1))):
            key = f"{name}{case}"
            result = OPERATIONS[operation](operand, mask)
            if name == "and_word_live":
                result ^= operand
            result = signed(result, bits)
            main.extend((f"  %actual_{key} = call {width} @{name}({signed(operand, bits)})",
                         f"  %wrong_{key} = cmp ne {width} %actual_{key}, {result}",
                         f"  %status_{key} = or.i32 {checks}, %wrong_{key}"))
            checks = f"%status_{key}"
    main.extend((f"  %status = sub.wrap.i32 42, {checks}", "  ret %status", "}"))
    source.write_text("\n".join((*header, *functions, *main, "")))
    return expected


def decode_mask(word, bits):
    size_code = (((word >> 22) & 1) << 6) | (~(word >> 10) & 63)
    assert size_code >= 2
    period = 1 << (size_code.bit_length() - 1)
    assert period <= bits
    levels = period - 1
    count = ((word >> 10) & levels) + 1
    rotate = (word >> 16) & levels
    assert count < period
    base = (1 << count) - 1
    rotated = ((base >> rotate) | (base << (period - rotate))) & ((1 << period) - 1)
    return sum(rotated << bit for bit in range(0, bits, period))


def check_words(image, sidecar, target, source, expected, enabled, profile):
    _, text = text_section(image, "text")
    seen = {}
    anchors = read_map(sidecar.read_text(), image, target, "text", source)
    for begin, end, _, symbol, _, line, _ in anchors:
        if symbol not in expected or line != expected[symbol][0]:
            continue
        _, opcode, bits, mask, encodable = expected[symbol]
        for (word,) in struct.iter_unpack("<I", text[begin:end]):
            if word & OPCODE_MASK == opcode:
                assert enabled and encodable and symbol not in seen, (target, profile, symbol)
                assert decode_mask(word, bits) == mask, (target, profile, symbol, hex(word))
                result = source_register = 12
                if profile in ("limited", "no-registers"):
                    result = source_register = 9
                elif symbol == b"and_word_live":
                    result = 9 if profile == "spill" else 13
                assert (word & 0x3FF) == (result | (source_register << 5)), (target, profile, symbol, hex(word))
                seen[symbol] = word
    wanted = {name for name, data in expected.items() if enabled and data[-1]}
    assert seen.keys() == wanted, (target, profile, seen.keys(), wanted)


def check_target(compiler, root, target):
    folder = root / target
    folder.mkdir()
    desc = Path("targets") / f"{target}.target"
    text = desc.read_text()
    legacy, removed = re.subn(r"^opt\.logical\.immediate \{\n.*?^\}\n", "", text, flags=re.M | re.S)
    assert removed == 1
    for name in ("aarch64-linux-lp64.target", "aarch64-linux-lp64.target.reloc", "libsystem.imports"):
        shutil.copyfile(Path("targets") / name, folder / name)

    def profile(name, content):
        path = folder / f"{name}.target"
        path.write_text(content)
        if target.endswith("-linux-lp64"):
            shutil.copyfile(Path(f"{desc}.reloc"), Path(f"{path}.reloc"))
        return path

    source = folder / "logical.ir"
    expected = write_fixture(source, target)
    no_registers = re.sub(r"^abi\.(?:leaf\.registers|call\.preserved|direct\.instructions) .*;\n",
                          "", text, flags=re.M)
    single_register = re.sub(r"^(abi\.leaf\.registers) .*;", r"\1 12;", text, flags=re.M)
    single_register = re.sub(r"^abi\.call\.preserved .*;\n", "", single_register, flags=re.M)
    profiles = {
        "original": desc,
        "legacy": profile("legacy", legacy),
        "no-registers": profile("no-registers", no_registers),
        "spill": profile("spill", single_register),
    }
    if target.endswith("-linux-lp64"):
        limited = re.sub(r"^abi.leaf.registers .*;", "abi.leaf.registers 16 17;", text, flags=re.M)
        lines = limited.splitlines(keepends=True)
        for i, line in enumerate(lines):
            if re.match(r"  insn (?:and|or|xor)\.mask", line):
                lines[i] = line.replace("u 5 0", "u 4 0").replace("0 5 0 0;", "0 4 0 0;").replace("5 5 1 0;", "5 4 1 0;")
        profiles["limited"] = profile("limited", "".join(lines))
    for name, selected in profiles.items():
        for mode in ("-O0", "-O1"):
            command = [compiler, f"--target-file={selected}", mode, source]
            image, sidecar, exe = (folder / f"{name}{mode}.{suffix}" for suffix in ("o", "map", "exe"))
            subprocess.run([*command, "--emit=obj", f"--meta-map={sidecar}", "-o", image], check=True)
            check_words(image.read_bytes(), sidecar, target, source, expected, mode == "-O1" and name != "legacy", name)
            subprocess.run([*command, "--emit=exe", "-o", exe], check=True)
    assert (folder / "original-O0.o").read_bytes() == (folder / "legacy-O0.o").read_bytes()
    if target.endswith("-macos-lp64"):
        # Compare the cache with this rule group isolated from the other optimizations.
        plain, _ = re.split(r"^opt\.", text, maxsplit=1, flags=re.M)
        section = re.search(r"^opt\.logical\.immediate \{\n.*?^\}\n", text, flags=re.M | re.S)[0]
        check_cache(compiler, folder, profile("plain", plain + section), profile("plain-legacy", plain), SOURCE, MODULE)
    check_execution(folder, target, *profiles, check_name="logical-immediates")


if __name__ == "__main__":
    ccx = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as temporary:
        for target in TARGETS:
            check_target(ccx, Path(temporary), target)
