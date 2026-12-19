#!/bin/sh
set -eu

ccx=$1
target=${2:-aarch64-macos-lp64}
. tests/runner.sh
runnable=1
runner=
case "$target" in
    riscv64-linux-lp64) machine=riscv64 ;;
    aarch64-linux-lp64) machine=aarch64 ;;
    x86-64-linux-lp64) machine=x86_64 ;;
    aarch64-macos-lp64) machine= ;;
    *) exit 2 ;;
esac
if [ -n "$machine" ]; then
    find_linux_runner "$machine" || runnable=0
    runner=$linux_runner
fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
source=tests/language/span_loop_versioning.ccx

if [ -n "$machine" ]; then
    cat > "$tmp/output.ccx" <<'SOURCE'
module tests.span_output;
import target.linux as linux;

extern "C" long __ccx_syscall6(long a0, long a1, long a2, long a3, long a4, long a5, long number);

export extern "C" long write(int fd, const void *data, unsigned long size)
{
    return __ccx_syscall6(fd, (long)data, (long)size, 0, 0, 0, linux::SYS_WRITE);
}
SOURCE
    "$ccx" --target="$target" --emit=obj "$tmp/output.ccx" -o "$tmp/output.o"
fi
for opt in 0 1; do
    if [ -n "$machine" ]; then
        "$ccx" --target="$target" -O"$opt" --emit=obj "$source" -o "$tmp/test$opt.o"
        "$ccx" --target="$target" --emit=exe "$tmp/test$opt.o" "$tmp/output.o" -o "$tmp/test$opt"
    else
        "$ccx" --target="$target" -O"$opt" --emit=exe "$source" -o "$tmp/test$opt"
    fi
done
if [ "$runnable" = 1 ]; then
python3 - "$tmp/test0" "$tmp/test1" "$runner" <<'PY'
import signal
import subprocess
import sys

first, second, runner = sys.argv[1:]
prefix = [runner] if runner else []

for args, output, status in (([], b"", 42), (["short"], b"+++", None),
                             (["empty", "view"], b"+", None),
                             (["offset", "out", "of-bounds"], b"", None),
                             (["fast", "with", "side", "effects"], b"++", 8),
                             (["bounds", "in", "the", "fifth", "loop"], b"", None)):
    original, optimized = (subprocess.run([*prefix, image, *args], capture_output=True)
                           for image in (first, second))
    if status is None:
        assert original.returncode in (-signal.SIGILL, -signal.SIGTRAP), original
    else:
        assert original.returncode == status, original
    assert original.stdout == optimized.stdout == output, (original, optimized)
    assert original.returncode == optimized.returncode, (original, optimized)
PY
fi

"$ccx" --target="$target" -O1 --emit=ir --ir-meta=code "$source" -o "$tmp/first.ir"
"$ccx" --target="$target" -O1 --emit=ir --ir-meta=code "$tmp/first.ir" -o "$tmp/second.ir"
"$ccx" --emit=ir --ir-meta=code "$tmp/first.ir" -o "$tmp/round-trip.ir"
cmp "$tmp/first.ir" "$tmp/round-trip.ir"
sed -e '/^static U64 add_bias(/,/^}/d' -e 's/U64 total = add_bias(count);/U64 total = count + 1;/' \
    "$source" > "$tmp/no-inline.ccx"
"$ccx" --target="$target" -O1 --emit=ir --ir-meta=code "$tmp/no-inline.ccx" -o "$tmp/no-inline.ir"
for name in sum visible_sum shifted budgeted_sum; do
    sed -n "/^local func @ccx\.module\.tests\.span_loop_versioning\.$name(/,/^}/p" \
        "$tmp/first.ir" > "$tmp/$name.ir"
done

# Each of the five checked loops gets one version with or without the inlined call.
grep -Eq '^  %ccx\.inline\.[0-9]+ = add\.wrap\.i64' "$tmp/budgeted_sum.ir"
python3 - "$tmp/first.ir" "$tmp/second.ir" "$tmp/no-inline.ir" <<'PY'
from collections import Counter
from pathlib import Path
import re
import sys

for path in sys.argv[1:]:
    text = Path(path).read_text()
    function = re.search(r'^local func @ccx\.module\.tests\.span_loop_versioning\.budgeted_sum\(.*?^}',
                         text, re.MULTILINE | re.DOTALL)[0]
    versions = Counter(re.findall(r'!loop\(!([0-9]+)\):$', function, re.MULTILINE))
    assert sorted(versions.values()) == [2] * 5, (path, versions)
    for label in versions:
        assert f'!{label} = distinct loop {{heap.views: 0, unrolled: 0, versions: 1}}' in text, path
PY

for name in sum visible_sum; do
    test "$(grep -c '^  cbr .*ccx\.bound\.fast\.' "$tmp/$name.ir")" -eq 2
    grep -q '^  unreachable$' "$tmp/$name.ir"
    grep -Eq '^ccx\.bound\.fast\.[0-9]+\(.+: ptr' "$tmp/$name.ir"
done
if grep -q 'ccx\.bound\.fast\.' "$tmp/shifted.ir"; then exit 1; fi
test "$(grep -c '^ccx\.bound\.fast\.' "$tmp/first.ir")" -eq "$(grep -c '^ccx\.bound\.fast\.' "$tmp/second.ir")"

"$ccx" --target="$target" -O1 --emit=ir benchmarks/loop_managed.ccx -o "$tmp/managed.ir"
python3 - "$tmp/managed.ir" "$target" <<'PY'
import re
import sys
from pathlib import Path

text = Path(sys.argv[1]).read_text()
fast_blocks = re.findall(r"^(ccx\.bound\.fast\.\d+).*:\n((?:  .*\n)+)", text, re.M)
assert fast_blocks
fast = "".join(body for _, body in fast_blocks)
assert fast.count("  cbr ") == 1, fast
if sys.argv[2].startswith("aarch64-"):
    # The fast loop keeps the element index for scaled register addressing.
    indexed_load = re.compile(
        r"^  (?P<scale>%\S+) = mul\.wrap\.i64 (?P<index>%\S+), 8\n"
        r"  (?P<address>%\S+) = ptradd %[^,]+, (?P=scale)\n"
        r"  %\S+ = load i64 (?P=address), align 8$",
        re.M,
    )
    loads = list(indexed_load.finditer(fast))
    assert len(loads) == 1, fast
    index = re.escape(loads[0]["index"])
    increments = re.findall(rf"^  (%\S+) = add\.wrap\.i64 {index}, 1$", fast, re.M)
else:
    increments = re.findall(r"^  (%\S+) = ptradd %[^,]+, 8$", fast, re.M)
assert len(increments) == 1, fast
assert re.search(r"  br ccx\.bound\.fast\.\d+\([^\n]*" + re.escape(increments[0]) + r"\)", fast), fast
PY
