"""Narrowing and zero-extension codegen probe for the two AArch64 profiles."""

from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

from indexed_memory import TARGETS, check_cache
from meta_map import read_map, text_section


CACHE_SOURCE = Path("tests/language/integer_extensions.ccx")
CACHE_MODULE = "tests.integer_extension_probe"


CASES = (
    ("sx8", "narrow.i8s", "i32", 0x93401C00, ((205183, 127), (205184, -128), (205311, -1))),
    ("sx8_live", "narrow.i8s", "i32", 0x93401C00, ((384, 256), (385, 258), (1024, 1024))),
    ("zx8", "narrow.i8u", "i32", 0xD3401C00, ((1024, 0), (205184, 128), (-1, 255))),
    ("sx16", "narrow.i16s", "i32", 0x93403C00, ((98303, 32767), (98304, -32768), (-1, -1))),
    ("zx16", "narrow.i16u", "i32", 0xD3403C00, ((65536, 0), (98304, 32768), (-1, 65535))),
    ("zx32", "zext", "i64", 0xD3407C00, ((0, 0), (-2147483648, 2147483648), (-1, 4294967295))),
)

def fixture(source, target):
    lines = [f"ir 1\ntarget {target}\n"]
    functions = []
    expected = {}
    main = ["func @main() -> i32 {", "entry:"]
    error = "0"
    for number, (name, opcode, width, word, examples) in enumerate(CASES, 1):
        line = 10 * number
        expected[name.encode()] = (line, word)
        lines.append(f'!{number} = distinct src.construct {{kind: "cast", '
                     f'loc: "{source}":{line}:1, key: {{ordinal: {number}, symbol: "{name}"}}}}')
        functions.extend((f"func @{name}(%value: i32) -> {width} {{", "entry:",
                          f"  %cast = {opcode} {width} %value !origin(!{number})"))
        if name == "sx8_live":
            functions.extend(("  %sum = add.wrap.i32 %cast, %value", "  ret %sum", "}"))
        else:
            functions.extend(("  ret %cast", "}"))
        for case, (value, result) in enumerate(examples):
            key = name + str(case)
            main.extend((f"  %value_{key} = call {width} @{name}({value})",
                         f"  %wrong_{key} = cmp ne {width} %value_{key}, {result}",
                         f"  %error_{key} = or.i32 {error}, %wrong_{key}"))
            error = f"%error_{key}"
    main.extend((f"  %status = sub.wrap.i32 42, {error}", "  ret %status", "}"))
    source.write_text("\n".join((*lines, *functions, *main, "")))
    return expected

def check_words(object_file, sidecar, target, source, expected, native, profile):
    image = object_file.read_bytes()
    _, text = text_section(image, "text")
    spans = {}
    for begin, end, _, symbol, _, row, _ in read_map(sidecar.read_text(), image, target, "text", source):
        if symbol in expected and row == expected[symbol][0]:
            spans.setdefault(symbol, []).append((begin, end))
    assert spans.keys() == expected.keys(), (target, spans)
    registers = 0x3FF
    for name, regions in spans.items():
        instructions = [word for begin, end in regions
                        for (word,) in struct.iter_unpack("<I", text[begin:end])]
        if native:
            matching = [word for word in instructions if word & ~registers == expected[name][1]]
            assert len(matching) == 1, (target, name, instructions)
            encoding, = matching
            result = source_register = 12
            if profile == "no-registers":
                result = source_register = 9
            elif profile == "limited":
                result = source_register = 9 if name.startswith(b"sx") else 16
            elif name == b"sx8_live":
                result = 9 if profile == "spill" else 13
            assert (encoding & registers) == (result | (source_register << 5)), (target, name, hex(encoding))
        else:
            assert all(word & ~registers != expected[name][1] for word in instructions), (target, name, instructions)

def check_target(compiler, folder, target):
    folder.mkdir()
    source = folder / "extend.ir"
    expected = fixture(source, target)
    description = Path("targets") / f"{target}.target"
    text = description.read_text()
    legacy, removed = re.subn(r"\nopt\.integer\.extend \{[^}]+\}\n", "\n", text)
    assert removed == 1
    no_registers, removed = re.subn(r"^abi\.(?:leaf\.registers|call\.preserved|direct\.instructions) .*;\n",
                                    "", text, flags=re.M)
    assert removed == 3
    single_register = re.sub(r"^(abi\.leaf\.registers) .*;", r"\1 12;", text, flags=re.M)
    single_register = re.sub(r"^abi\.call\.preserved .*;\n", "", single_register, flags=re.M)
    for name in ("aarch64-linux-lp64.target", "aarch64-linux-lp64.target.reloc", "libsystem.imports"):
        shutil.copyfile(Path("targets") / name, folder / name)

    def profile(name, content):
        path = folder / f"{name}.target"
        path.write_text(content)
        if target.endswith("-linux-lp64"):
            shutil.copyfile(Path(f"{description}.reloc"), Path(f"{path}.reloc"))
        return path
    plain, _ = re.split(r"^opt\.", text, maxsplit=1, flags=re.M)
    section = re.search(r"^opt\.integer\.extend \{\n.*?^\}\n", text, flags=re.M | re.S)[0]
    word_rules = plain.replace("abi.normalize.i32;\n", "") + section
    profiles = {
        "original": description,
        "word-rules": profile("word-rules", word_rules),
        "legacy": profile("legacy", legacy),
        "no-registers": profile("no-registers", no_registers),
        "spill": profile("spill", single_register),
    }
    if target.endswith("-linux-lp64"):
        # Restrict signed extensions to low registers while allocating values in high registers.
        limited = re.sub(r"^abi.leaf.registers .*;", "abi.leaf.registers 16 17;", text, flags=re.M)
        lines = limited.splitlines(keepends=True)
        for i, line in enumerate(lines):
            if line.startswith("insn sbfm "):
                lines[i] = line.replace("u 5 0", "u 4 0").replace("0 5 0 0;", "0 4 0 0;").replace("5 5 1 0;", "5 4 1 0;")
        profiles["limited"] = profile("limited", "".join(lines))
    for name, selected in profiles.items():
        for mode in ("-O0", "-O1"):
            base = [compiler, f"--target-file={selected}", mode, source]
            obj, meta, exe = (folder / f"{name}{mode}.{suffix}" for suffix in ("o", "map", "exe"))
            subprocess.run([*base, "--emit=obj", f"--meta-map={meta}", "-o", obj], check=True)
            check_words(obj, meta, target, source, expected, mode == "-O1" and name != "legacy", name)
            subprocess.run([*base, "--emit=exe", "-o", exe], check=True)
    assert (folder / "original-O0.o").read_bytes() == (folder / "legacy-O0.o").read_bytes()
    if target.endswith("-macos-lp64"):
        # Keep the extension section as the only optional rule group in this cache check.
        check_cache(compiler, folder, profile("plain", plain + section), profile("plain-legacy", plain),
                    CACHE_SOURCE, CACHE_MODULE)
    check_execution(folder, target, *profiles)


def check_execution(directory, target, *profiles, check_name="integer-extensions"):
    command = """
        . tests/runner.sh
        directory=$1
        target=$2
        shift 2
        runner=
        if [ "$target" = aarch64-linux-lp64 ]; then
            if ! find_linux_runner aarch64; then exit 0; fi
            runner=$linux_runner
        else
            if ! find_macos_runner arm64; then exit 0; fi
        fi
        execute() {
            if [ "$target" = aarch64-macos-lp64 ]; then
                /usr/bin/arch -arm64 "$1"
            else
                ${runner:+"$runner"} "$1"
            fi
        }
        for variant; do
            for opt in -O0 -O1; do
                actual=0
                execute "$directory/$variant$opt.exe" || actual=$?
                test "$actual" -eq 42
            done
        done
        if [ -x "$directory/cached" ]; then
            actual=0
            execute "$directory/cached" || actual=$?
            test "$actual" -eq 42
        fi
    """
    subprocess.run(["sh", "-eu", "-c", command, check_name, directory, target, *profiles], check=True, timeout=60)


if __name__ == "__main__":
    compiler = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as temporary:
        for target in TARGETS:
            check_target(compiler, Path(temporary) / target, target)
