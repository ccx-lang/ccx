"""Check fused AArch64 zero tests and the original branching paths."""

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


CASES = (
    ("word_eq", "i32", "eq", "%value", 0, 0, -1),
    ("wide_ne", "i64", "ne", 0, "%value", 4294967296, 0),
    ("pointer_eq", "ptr", "eq", "%value", 0, 0, "%slot"),
    ("negated", "i32", "eq", "%value", 0, -1, 0),
    ("edge_values", "i64", "ne", "%value", 0, 4294967296, 0),
    ("shared", "i32", "eq", "%value", 0, 0, 1),
)


def fixture(source, target):
    header = [f"ir 1\ntarget {target}\nglobal @counter bss 8, 8;"]
    bodies = []
    main = ["func @main() -> i32 {", "entry:", "  %slot = alloc 8, 8"]
    total = "0"
    lines = {}
    for index, (name, kind, predicate, left, right, yes, no) in enumerate(CASES, 1):
        compare, branch = 2 * index - 1, 2 * index
        line = 10 * index
        for origin, offset, role in ((compare, 0, "comparison"), (branch, 1, "branch")):
            header.append(f'!{origin} = distinct src.construct {{kind: "{role}", '
                          f'loc: "{source}":{line + offset}:1, key: {{ordinal: {offset + 1}, symbol: "{name}"}}}}')
        lines[name.encode()] = line
        bodies.extend((f"func @{name}(%value: {kind}) -> i32 {{", "entry:",
                       f"  %test = cmp {predicate} {kind} {left}, {right} !origin(!{compare})"))
        condition = "%test"
        if name == "negated":
            bodies.append("  %not = cmp eq i32 %test, 0")
            condition = "%not"
        if name == "shared":
            bodies.extend((f"  cbr i32 %test, join(%test, 41), join(%test, -7) !origin(!{branch})",
                           "join(%condition: i32, %seed: i32):",
                           "  %result = add.wrap.i32 %condition, %seed", "  ret %result", "}"))
        elif name == "edge_values":
            bodies.extend((f"  cbr i32 %test, yes(42), no(-7) !origin(!{branch})",
                           "yes(%y: i32):", "  ret %y", "no(%n: i32):", "  ret %n", "}"))
        else:
            bodies.extend((f"  cbr i32 {condition}, yes, no !origin(!{branch})",
                           "yes:", "  ret 42", "no:", "  ret -7", "}"))
        for label, value, result in (("yes", yes, 42), ("no", no, -7)):
            suffix = f"{name}_{label}"
            main.extend((f"  %value_{suffix} = call i32 @{name}({value})",
                         f"  %diff_{suffix} = xor.i32 %value_{suffix}, {result}",
                         f"  %total_{suffix} = or.i32 {total}, %diff_{suffix}"))
            total = f"%total_{suffix}"
    for origin, role in ((100, "comparison"), (101, "branch")):
        header.append(f'!{origin} = distinct src.construct {{kind: "{role}", '
                      f'loc: "{source}":{origin}:1, key: {{ordinal: {origin}, symbol: "spill_zero"}}}}')
    bodies.append("""func @spill_zero(%a: i64, %b: i64, %tested: i64) -> i64 {
entry:
  call void @barrier(%b)
  %test = cmp eq i64 %tested, 0 !origin(!100)
  cbr i32 %test, yes, no !origin(!101)
yes:
  %sum = add.wrap.i64 %a, %b
  ret %sum
no:
  %diff = sub.wrap.i64 %a, %b
  ret %diff
}

local func @barrier(%value: i64) -> void {
entry:
  %address = addr @counter
  %positive = cmp gt.s i64 %value, 0
  cbr i32 %positive, positive, other
positive:
  store volatile i64 %address, %value, align 8
  ret
other:
  store volatile i64 %address, 0, align 8
  ret
}""")
    main.extend(("  %first = call i64 @spill_zero(21, 21, 0)",
                 "  %second = call i64 @spill_zero(10, 17, 4294967296)",
                 "  %first_ok = cmp eq i64 %first, 42",
                 "  %second_ok = cmp eq i64 %second, -7",
                 "  %both_ok = and.i32 %first_ok, %second_ok",
                 "  %spill_diff = xor.i32 %both_ok, 1",
                 f"  %errors = or.i32 {total}, %spill_diff",
                 "  %pass = cmp eq i32 %errors, 0", "  cbr i32 %pass, good, bad",
                 "good:", "  ret 42", "bad:", "  ret 1", "}"))
    source.write_text("\n".join((*header, *bodies, *main, "")))
    return lines


def check_words(image, sidecar, target, source, lines, enabled):
    _, code = text_section(image, "text")
    words = {}
    for first, end, _, name, _, line, _ in read_map(sidecar.read_text(), image, target, "text", source):
        words.setdefault((name, line), []).extend(word for word, in struct.iter_unpack("<I", code[first:end]))
    senses = set()
    for name, line in lines.items():
        compare = words.get((name, line), [])
        branch = words[name, line + 1]
        if name == b"shared":
            assert any(word & 0x7FFF0FE0 == 0x1A9F07E0 for word in compare), name
        elif enabled:
            assert not compare, (target, name, compare)
            opcode = branch[0] & 0xFF000000
            assert opcode in (0xB4000000, 0xB5000000), (target, name, hex(branch[0]))
            senses.add(opcode)
        else:
            assert compare, (target, name)
            assert branch[0] & 0xFF000010 == 0x54000000, (target, name, hex(branch[0]))
    assert senses == ({0xB4000000, 0xB5000000} if enabled else set()), (target, senses)


def check_spill(image, sidecar, target, source):
    _, code = text_section(image, "text")
    words = {}
    for first, end, _, name, _, line, _ in read_map(sidecar.read_text(), image, target, "text", source):
        if name == b"spill_zero" and line in (100, 101):
            words.setdefault(line, []).extend(word for word, in struct.iter_unpack("<I", code[first:end]))
    load, = (word for word in words.get(100, []) if word & 0xFFC003E0 == 0xF94003E0)
    branch = words[101][0]
    assert branch & 0xFF000000 in (0xB4000000, 0xB5000000) and branch & 31 == load & 31, (target, words)


def check_target(compiler, directory, target):
    directory.mkdir()
    stock = Path("targets") / f"{target}.target"
    text = stock.read_text()
    legacy, count = re.subn(r"^opt\.compare\.zero \{\n.*?^\}\n", "", text, flags=re.M | re.S)
    assert count == 1
    for name in ("aarch64-linux-lp64.target", "aarch64-linux-lp64.target.reloc", "libsystem.imports"):
        shutil.copyfile(Path("targets") / name, directory / name)
    old = directory / "legacy.target"
    old.write_text(legacy)
    spill = directory / "spill.target"
    pressure = re.sub(r"^abi\.call\.preserved .*", "abi.call.preserved 19;", text, flags=re.M)
    spill.write_text(pressure)
    linux = target.endswith("-linux-lp64")
    if linux:
        shutil.copyfile(Path(f"{stock}.reloc"), Path(f"{old}.reloc"))
        shutil.copyfile(Path(f"{stock}.reloc"), Path(f"{spill}.reloc"))

    source, sidecar, obj = (directory / name for name in ("probe.ir", "origins.map", "probe.o"))
    lines = fixture(source, target)

    def build(profile, level, output, *options):
        subprocess.run([compiler, f"--target-file={profile}", level, source, "-o", output, *options], check=True)
        return output.read_bytes()

    assert build(stock, "-O0", obj, "--emit=obj") == build(old, "-O0", obj, "--emit=obj"), target
    image = build(spill, "-O1", obj, "--emit=obj", f"--meta-map={sidecar}")
    check_spill(image, sidecar, target, source)
    profiles = {"default": stock, "legacy": old, "spill": spill}
    for name, profile in profiles.items():
        image = build(profile, "-O1", obj, "--emit=obj", f"--meta-map={sidecar}")
        check_words(image, sidecar, target, source, lines, name != "legacy")
        for level in ("-O0", "-O1"):
            build(profile, level, directory / f"{name}{level}.exe", "--emit=exe")

    cache_source = directory / "cache.ccx"
    cache_source.write_text("""module tests.zero_branches;
int main(int argc, char **argv)
{
    if (argc == 0)
        return 1;
    return 42;
}
""")
    check_cache(compiler, directory, stock, old, cache_source, "tests.zero_branches", reuse_unoptimized=not linux)
    check_execution(directory, target, *profiles, check_name="zero-branches")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temporary:
        for target in TARGETS:
            check_target(sys.argv[1], Path(temporary) / target, target)
