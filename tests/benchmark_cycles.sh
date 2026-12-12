#!/bin/sh
set -eu

mca=${1:-llvm-mca}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

cat > "$tmp/kernel.s" <<'SOURCE'
.text
.globl _kernel
.p2align 2
_kernel:
    cbz x0, Lzero
    tbz x0, #0, Leven
    adr x1, Lconstant
    ldr x2, Lconstant
    add x0, x0, x2
    b Lfinish
Leven:
    adrp x1, Lconstant@PAGE
    add x1, x1, Lconstant@PAGEOFF
    ldr x2, [x1]
    sub x0, x0, x2
    b Lfinish
Lzero:
    mov x0, #7
Lfinish:
    ret

.globl _calls_kernel
_calls_kernel:
    stp x29, x30, [sp, #-16]!
    bl _kernel
    ldp x29, x30, [sp], #16
    ret

.p2align 3
Lconstant:
    .quad 7
SOURCE

cat > "$tmp/driver.c" <<'SOURCE'
#include <stdlib.h>
#include <string.h>

extern long kernel(long);
extern long calls_kernel(long);

int main(int argc, char **argv)
{
    if (argc != 4 || strcmp(argv[2], "two words") != 0)
        return 2;
    long value = strtol(argv[3], NULL, 10);
    long result = strcmp(argv[1], "call") == 0 ? calls_kernel(value) : kernel(value);
    long expected = !value ? 7 : (value & 1) ? value + 7 : value - 7;
    return result != expected;
}
SOURCE

image="$tmp/test image"
${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 -O1 -g "$tmp/driver.c" "$tmp/kernel.s" -o "$image"
"$image" --direct 'two words' 5
"$image" --direct 'two words' 6
"$image" call 'two words' 5

compare() {
    python3 tools/benchmark_cycles.py --cpu apple-m1 --llvm-mca "$mca" "$image" "$image" "$@"
}

compare "$tmp/odd" --symbol kernel -- --direct 'two words' 5
compare "$tmp/even" --symbol kernel -- --direct 'two words' 6
python3 - "$tmp" <<'PY'
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
for case, expected, value in (("odd", 7, "5"), ("even", 8, "6")):
    folder = root / case
    report = json.loads((folder / "report.json").read_text())
    assert report["arguments"] == ["--direct", "two words", value]
    assert report["cpu"] == "apple-m1"
    assert report["before"] == report["after"]
    assert report["before"]["instructions"] == expected
    assert report["before"]["cycles"] > 0
    for name in ("path.s", "llvm-mca.txt"):
        assert (folder / "before" / name).read_bytes() == (folder / "after" / name).read_bytes()
PY

reject() {
    name=$1
    diagnostic=$2
    shift 2
    if compare "$tmp/$name" "$@" > "$tmp/error" 2>&1; then
        printf 'benchmark_cycles: expected failure for %s\n' "$name" >&2
        exit 1
    fi
    test ! -e "$tmp/$name/report.json"
    grep -Fq "$diagnostic" "$tmp/$name/before/lldb.log"
}

reject call 'calls another function' --symbol calls_kernel -- call 'two words' 5
reject missing 'expected one location' --symbol absent -- --direct 'two words' 5
reject limit 'exceeded the limit of 1 instructions' --max-instructions 1 --symbol kernel -- --direct 'two words' 5

# A valid report for the first binary must not publish a partial comparison.
cat > "$tmp/alter-mca" <<'PY'
#!/usr/bin/env python3
import os
from pathlib import Path
import re
import subprocess
import sys

argv = sys.argv[1:]
run = subprocess.run([os.environ["CCX_TEST_LLVM_MCA"], *argv], capture_output=True, text=True)
output = run.stdout
if run.returncode == 0 and Path(argv[-1]).parent.name == "after":
    output, count = re.subn(r"\b00 00 00 b4\b", "00 00 00 b5", output, count=1)
    assert count == 1
sys.stdout.write(output)
sys.stderr.write(run.stderr)
sys.exit(run.returncode)
PY
chmod +x "$tmp/alter-mca"
if CCX_TEST_LLVM_MCA="$mca" mca="$tmp/alter-mca" \
    compare "$tmp/bad-encoding" --symbol kernel -- --direct 'two words' 5 > "$tmp/error" 2>&1; then
    printf 'benchmark_cycles: expected an encoding mismatch\n' >&2
    exit 1
fi
grep -Fq 'model encoding changed at +0x0' "$tmp/error"
test -f "$tmp/bad-encoding/before/llvm-mca.txt"
test ! -e "$tmp/bad-encoding/report.json"
