"""Check immediate CMP encoding, source anchors, cache identity, and branches."""

from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

from indexed_memory import TARGETS, check_cache
from meta_map import read_map, reject, text_section


# Each case records the original operands, the expected CMP word (excluding Rn),
# and two inputs on different sides of the comparison.
CASES = (
    ("unsigned_4095", "lt.u", "i64", "%value", 4095, 0xF13FFC1F, 4094, 4095),
    ("unsigned_shifted", "lt.u", "i64", "%value", 4096, 0xF140041F, 4095, 4096),
    ("unsigned_maximum", "lt.u", "i64", "%value", 16773120, 0xF17FFC1F, 16773119, 16773120),
    ("signed_word", "lt.s", "i32", "%value", 4095, 0xF13FFC1F, -2147483648, 4095),
    ("unsigned_word", "lt.u", "i32", "%value", 4095, 0xF13FFC1F, 4094, -1),
    ("reverse_signed", "gt.s", "i32", 4095, "%value", 0xF13FFC1F, -1, 4096),
    ("zero", "eq", "i64", "%value", 0, 0xF100001F, 0, -1),
    ("unaligned", "lt.u", "i64", "%value", 4097, None, 4096, 4097),
    ("past_range", "lt.u", "i64", "%value", 16777216, None, 16777215, 16777216),
    ("wide_plain", "lt.u", "i64", "%value", 4294967296, None, 4294967295, 4294967296),
    ("wide_shifted", "lt.u", "i64", "%value", 4294971392, None, 4294971391, 4294971392),
    ("negative", "lt.s", "i32", "%value", -1, None, -2, -1),
    ("constant_left", "lt.u", "i64", 4095, "%value", None, 4096, 4095),
    ("shared_result", "lt.u", "i64", "%value", 4095, None, 4094, 4095),
)
CMP_REGISTER = 0xFFE0FC1F
REGISTER_WORD = 0xEB00001F
BRANCH_MASK = 0xFF000010
CONDITIONAL_BRANCH = 0x54000000


def fixture(path, target):
    header = [f"ir 1\ntarget {target}\n"]
    lines = []
    expected = {}
    main = ["func @main() -> i32 {\nentry:"]
    total = "0"
    for index, (name, predicate, ir_type, left, right, word, yes, no) in enumerate(CASES, 1):
        origin, line = 2 * index - 1, 10 * index
        for offset, kind in enumerate(("comparison", "branch")):
            header.append(f'!{origin + offset} = distinct src.construct {{kind: "{kind}", '
                          f'loc: "{path}":{line + offset}:1, key: {{ordinal: {offset + 1}, symbol: "{name}"}}}}')
        expected[name.encode()] = (line, word)
        lines.append(f"""func @{name}(%value: {ir_type}) -> i32 {{
entry:
  %test = cmp {predicate} {ir_type} {left}, {right} !origin(!{origin})""")
        if name == "shared_result":
            lines.append(f"""  cbr i32 %test, join(%test, 41), join(%test, -7) !origin(!{origin + 1})
join(%condition: i32, %seed: i32):
  %result = add.wrap.i32 %condition, %seed
  ret %result
}}""")
        else:
            lines.append(f"""  cbr i32 %test, yes, no !origin(!{origin + 1})
yes:
  ret 42
no:
  ret -7
}}""")
        for suffix, argument, result in (("yes", yes, 42), ("no", no, -7)):
            key = name + "_" + suffix
            main.extend((f"  %value_{key} = call i32 @{name}({argument})",
                         f"  %diff_{key} = xor.i32 %value_{key}, {result}",
                         f"  %result_{key} = or.i32 {total}, %diff_{key}"))
            total = "%result_" + key
    main.extend((f"  %ok = cmp eq i32 {total}, 0", """  cbr i32 %ok, passed, failed
passed:
  ret 42
failed:
  ret 1
}"""))
    path.write_text("\n".join((*header, *lines, *main, "")))
    return expected


def check_words(image, sidecar, target, source, expected, immediate):
    _, text = text_section(image, "text")
    words = [word for (word,) in struct.iter_unpack("<I", text)]
    origins = {}
    for start, _, _, name, _, line, _ in read_map(sidecar.read_text(), image, target, "text", source):
        key = name, line
        origins[key] = min(start, origins.get(key, start))
    for name, (line, encoding) in expected.items():
        compare = origins[name, line] // 4
        branch = origins[name, line + 1] // 4
        assert compare < branch, (target, name, compare, branch)
        if name == b"shared_result":
            # Forwarding the comparison on an edge requires a materialized boolean.
            assert any(word & 0x7FFF0FE0 == 0x1A9F07E0 for word in words[compare:branch]), name
            continue

        assert words[branch] & BRANCH_MASK == CONDITIONAL_BRANCH, (target, name, hex(words[branch]))
        comparison = words[branch - 1]
        if immediate and encoding is not None:
            assert branch == compare + 1, (target, name, compare, branch)
            assert comparison & ~0x3E0 == encoding, (target, name, hex(comparison), hex(encoding))
        else:
            assert comparison & CMP_REGISTER == REGISTER_WORD, (target, name, hex(comparison))


def check_target(compiler, directory, target):
    directory.mkdir()
    stock = Path("targets") / f"{target}.target"
    text = re.sub(r"^opt\.compare\.zero \{\n.*?^\}\n", "", stock.read_text(), flags=re.M | re.S)
    source, sidecar = directory / "compare.ir", directory / "compare.map"
    expected = fixture(source, target)
    legacy, count = re.subn(r"^  (?:insn cmpi\.shifted|rule compare\.flags\.immediate).*\n", "", text, flags=re.M)
    assert count == 3, target
    for name in ("aarch64-linux-lp64.target", "aarch64-linux-lp64.target.reloc", "libsystem.imports"):
        shutil.copyfile(Path("targets") / name, directory / name)

    def profile(name, content):
        path = directory / f"{name}.target"
        path.write_text(content)
        if target.endswith("-linux-lp64"):
            shutil.copyfile(Path(f"{stock}.reloc"), Path(f"{path}.reloc"))
        return path

    def build(rules, optimization, image, *options):
        command = [compiler, f"--target-file={rules}", optimization, source, "-o", image]
        subprocess.run([*command, *options], check=True)
        return image.read_bytes()

    description = profile("immediate", text)
    old = profile("legacy", legacy)
    obj = directory / "compare.o"
    assert build(description, "-O0", obj, "--emit=obj") == build(old, "-O0", obj, "--emit=obj"), target
    for rules, immediate in ((description, True), (old, False)):
        image = build(rules, "-O1", obj, "--emit=obj", f"--meta-map={sidecar}")
        check_words(image, sidecar, target, source, expected, immediate)

    shifted = "rule compare.flags.immediate.shifted cmpi.shifted ($0, $1);"
    for invalid in (shifted.replace("$1", "0"), shifted.replace("cmpi.shifted", "cmpi")):
        broken = profile("bad", text.replace(shifted, invalid))
        reject(compiler, "invalid flag-setting immediate compare rule", f"--target-file={broken}",
               "--emit=obj", source, "-o", obj)
    missing = profile("missing", text.replace(shifted, ""))
    reject(compiler, "compare branches require exactly their own rules", f"--target-file={missing}",
           "--emit=obj", source, "-o", obj)
    if target.endswith("-macos-lp64"):
        module = "tests.compare_immediate"
        module_source = directory / "compare.ccx"
        module_source.write_text(f"""module {module};
int main(int argc, char **argv) {{
    if (argc != 4095)
        return 42;
    return 1;
}}
""")
        check_cache(compiler, directory, description, old, module_source, module)

    for option, rules in (("O0", description), ("O1", description), ("legacy", old)):
        build(rules, "-O0" if option == "O0" else "-O1", directory / f"run-{option}", "--emit=exe")
    command = """
        . tests/runner.sh
        directory=$1
        if [ "$2" = aarch64-linux-lp64 ]; then
            if ! find_linux_runner aarch64; then exit 0; fi
            set -- ${linux_runner:+"$linux_runner"}
        else
            if ! find_macos_runner arm64; then exit 0; fi
            set -- /usr/bin/arch -arm64
        fi
        for image in "$directory"/run-*; do
            result=0
            "$@" "$image" || result=$?
            test "$result" -eq 42
        done
    """
    subprocess.run(["sh", "-eu", "-c", command, "compare-immediate", directory, target],
                   check=True, timeout=60)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temporary:
        for target in TARGETS:
            check_target(sys.argv[1], Path(temporary) / target, target)
