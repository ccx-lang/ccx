#!/bin/sh
set -eu

ccx=$1
target=aarch64-macos-lp64
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
source=tests/language/span_loop_versioning.ccx

for opt in 0 1; do
    "$ccx" --target="$target" -O"$opt" --emit=exe "$source" -o "$tmp/test$opt"
done
python3 - "$tmp/test0" "$tmp/test1" <<'PY'
import signal
import subprocess
import sys

for args, output, status in (([], b"", 42), (["short"], b"+++", None),
                             (["empty", "view"], b"+", None),
                             (["offset", "out", "of-bounds"], b"", None),
                             (["fast", "with", "side", "effects"], b"++", 8),
                             (["bounds", "in", "the", "fourth", "loop"], b"", None)):
    original, optimized = (subprocess.run([image, *args], capture_output=True) for image in sys.argv[1:])
    if status is None:
        assert original.returncode in (-signal.SIGILL, -signal.SIGTRAP), original
    else:
        assert original.returncode == status, original
    assert original.stdout == optimized.stdout == output, (original, optimized)
    assert original.returncode == optimized.returncode, (original, optimized)
PY

"$ccx" --target="$target" -O1 --emit=ir "$source" -o "$tmp/first.ir"
"$ccx" --target="$target" -O1 --emit=ir "$tmp/first.ir" -o "$tmp/second.ir"
for name in sum visible_sum shifted budgeted_sum; do
    sed -n "/^local func @ccx\.module\.tests\.span_loop_versioning\.$name(/,/^}/p" \
        "$tmp/first.ir" > "$tmp/$name.ir"
done

# A scalar call was inlined, but the cumulative budget still covers only three loops.
grep -Eq '^  %ccx\.inline\.[0-9]+ = add\.wrap\.i64' "$tmp/budgeted_sum.ir"
test "$(grep -Ec '^  %ccx\.bound\.value\.[0-9]+ = cmp lt\.u i64 %a0, %a[12]$' "$tmp/budgeted_sum.ir")" -eq 3

for name in sum visible_sum; do
    test "$(grep -c '^  cbr .*ccx\.bound\.fast\.' "$tmp/$name.ir")" -eq 2
    grep -q '^  unreachable$' "$tmp/$name.ir"
    grep -Eq '^ccx\.bound\.fast\.[0-9]+\(.+: ptr' "$tmp/$name.ir"
done
if grep -q 'ccx\.bound\.fast\.' "$tmp/shifted.ir"; then exit 1; fi
# Re-optimizing an existing fast/slow pair must preserve its version count.
count_original_versions()
{
    sed '/^local func @ccx\.module\.tests\.span_loop_versioning\.budgeted_sum(/,/^}/d' "$1" |
        grep -c '^ccx\.bound\.fast\.'
}
test "$(count_original_versions "$tmp/first.ir")" -eq "$(count_original_versions "$tmp/second.ir")"

"$ccx" --target="$target" -O1 --emit=ir benchmarks/loop_managed.ccx -o "$tmp/managed.ir"
python3 - "$tmp/managed.ir" <<'PY'
import re
import sys
from pathlib import Path

text = Path(sys.argv[1]).read_text()
fast_blocks = re.findall(r"^(ccx\.bound\.fast\.\d+).*:\n((?:  .*\n)+)", text, re.M)
assert fast_blocks
fast = "".join(body for _, body in fast_blocks)
assert fast.count("  cbr ") == 1, fast
increments = re.findall(r"^  (%[^ ]+) = ptradd %[^,]+, 8$", fast, re.M)
assert len(increments) == 1 and re.search(r"  br ccx\.bound\.fast\.\d+\([^\n]*" +
                                          re.escape(increments[0]) + r"[,)]", fast), fast
PY
