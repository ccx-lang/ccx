"""Check AArch64 scalar zero stores, including indexed stores and fallback."""

from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

from indexed_memory import TARGETS, check_cache
from meta_map import read_map, text_section


SOURCE = Path("tests/language/zero_store.ccx")
MODULE = "tests.zero_store"
OPTION = "opt.memory.zero 31;\n"
BASE_OPCODES = (0x39000000, 0x79000000, 0xB9000000, 0xF9000000)
INDEX_OPCODES = (0x38206800, 0x78207800, 0xB8207800, 0xF8207800)
BASE_MASK = 0x3FF
INDEX_MASK = 0x1F03FF
WIDTHS = (b"8", b"16", b"32", b"64")
AUDITED_STORE = """
global @cells data 12, 4 = {11, 0, 0, 0, 15, 0, 0, 0, 19, 0, 0, 0};
func @clear(%base: ptr, %index: i64 !fact.range(0..1)) -> void {
entry:
  %offset = mul.wrap.i64 %index, 4
  %address = ptradd %base, %offset
  store i32 %address, 0, align 4
  ret
}
func @main() -> i32 {
entry:
  %base = addr @cells
  call void @clear(%base, INDEX)
  %address = ptradd %base, OFFSET
  %value = load i32 %address, align 4
  %status = add.wrap.i32 %value, 42
  ret %status
}
"""


def check_words(image, sidecar, target, optimized, zero, *, restricted=False):
    _, text = text_section(image, "text")
    expected = dict(zip((b"clear_i" + width for width in WIDTHS), BASE_OPCODES))
    expected.update(zip((b"clear_at_i" + width for width in WIDTHS),
                        INDEX_OPCODES if optimized else BASE_OPCODES))
    expected.update({b"clear_volatile": BASE_OPCODES[2], b"put_value": BASE_OPCODES[3]})
    store_lines = {}
    for line, source in enumerate(SOURCE.read_bytes().splitlines(), 1):
        match = re.match(rb'export extern "C" void (\w+)\(', source)
        if match:
            store_lines[match[1]] = line + 2

    hits = set()
    for start, end, _, name, _, line, *_ in read_map(sidecar.read_text(), image, target, "text", SOURCE):
        if name not in expected or line != store_lines[name]:
            continue
        opcode = expected[name]
        register_mask = INDEX_MASK if opcode in INDEX_OPCODES else BASE_MASK
        for (word,) in struct.iter_unpack("<I", text[start:end]):
            if word & ~register_mask != opcode:
                continue
            wants_zero = zero and name not in (b"clear_volatile", b"put_value")
            if restricted and name == b"clear_i8":
                wants_zero = False
            assert name not in hits and (word & 31 == 31) == wants_zero, (target, name, hex(word))
            assert (word >> 5) & 31 != 31, (target, name, hex(word))
            hits.add(name)
    assert hits == expected.keys(), (target, expected.keys() - hits)


def check_target(compiler, directory, target):
    directory.mkdir()
    description = Path("targets") / f"{target}.target"
    text = description.read_text()
    assert text.count(OPTION) == 1
    for name in ("aarch64-linux-lp64.target", "aarch64-linux-lp64.target.reloc", "libsystem.imports"):
        shutil.copyfile(Path("targets") / name, directory / name)

    def profile(name, content):
        path = directory / f"{name}.target"
        path.write_text(content)
        if target.endswith("-linux-lp64"):
            shutil.copyfile(Path(f"{description}.reloc"), Path(f"{path}.reloc"))
        return path

    def compile_image(selected, optimization, output, *options):
        subprocess.run([compiler, f"--target-file={selected}", optimization,
                        SOURCE, "-o", output, *options], check=True)
        return output.read_bytes()

    def object_image(selected, optimization, enabled, *, restricted=False):
        sidecar = directory / "store.map"
        image = compile_image(selected, optimization, directory / "store.o",
                              "--emit=obj", f"--meta-map={sidecar}")
        check_words(image, sidecar, target, optimization == "-O1", enabled, restricted=restricted)
        return image

    legacy = profile("legacy", text.replace(OPTION, ""))
    assert object_image(description, "-O0", False) == object_image(legacy, "-O0", False), target
    object_image(legacy, "-O1", False)
    object_image(description, "-O1", True)
    if target.endswith("-linux-lp64"):
        # The ordinary byte store accepts only low data registers on this custom target.
        reduced, changes = re.subn(r"(^insn strb 0x39000000 \(u )5( .*\{ 0 )5( 0 0;)",
                                   r"\g<1>4\g<2>4\g<3>", text, flags=re.M)
        assert changes == 1
        restricted = profile("restricted", reduced)
        object_image(restricted, "-O1", True, restricted=True)
        compile_image(restricted, "-O1", directory / "probe-restricted", "--emit=exe")
    else:
        # Isolate the zero-store flag in the Mach-O cache key.
        plain, _ = re.split(r"^opt\.", text, maxsplit=1, flags=re.M)
        check_cache(compiler, directory, profile("plain", plain + OPTION),
                    profile("plain-legacy", plain), SOURCE, MODULE)

    for opt in ("-O0", "-O1"):
        compile_image(description, opt, directory / f"probe{opt}", "--emit=exe")
    bad = profile("bad-zero", text.replace(OPTION, "opt.memory.zero 30;\n"))
    invalid = subprocess.run([compiler, f"--target-file={bad}", "--emit=obj", SOURCE,
                              "-o", directory / "bad.o"], capture_output=True, text=True)
    assert invalid.returncode == 1 and "AArch64 zero stores require register 31" in invalid.stderr, invalid.stderr

    facts = directory / "store.ir"
    for mode, index, flags in (("invalid", 2, ("--check-facts",)), ("valid", 1, ("--check-facts",)),
                               ("unchecked", 2, ())):
        facts.write_text(f"ir 1\ntarget {target}\n" +
                         AUDITED_STORE.replace("INDEX", str(index)).replace("OFFSET", str(4 * index)))
        subprocess.run([compiler, f"--target-file={description}", "-O1", "--emit=exe", *flags,
                        facts, "-o", directory / f"audit-{mode}"], check=True)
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
        ulimit -c 0
        for image in "$directory"/probe-* "$directory"/audit-valid "$directory"/audit-unchecked; do
            result=0
            "$@" "$image" || result=$?
            test "$result" -eq 42
        done
        result=0
        "$@" "$directory/audit-invalid" || result=$?
        test "$result" -eq 132 || test "$result" -eq 133
    """
    subprocess.run(["sh", "-eu", "-c", command, "zero-store", directory, target],
                   check=True, timeout=60)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temporary:
        for name in TARGETS:
            check_target(sys.argv[1], Path(temporary) / name, name)
