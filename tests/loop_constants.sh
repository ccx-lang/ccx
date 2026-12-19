#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=aarch64-macos-lp64
fixture=tests/ir/loop_constants.ir

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>
#include <stdint.h>

extern uint64_t wide_recurrence(uint64_t, uint64_t);
extern uint64_t entry_backedge(uint64_t *, uint64_t *);
extern uint64_t wide_with_call(uint64_t *, uint64_t *);
extern uint64_t backward_without_cycle(uint64_t, uint64_t *, int);
extern uint64_t short_branch_retry(uint64_t *, uint64_t, int);

static const uint64_t scale = UINT64_C(0x9e3779b185ebca87);
static unsigned calls;

void clobber(void)
{
    ++calls;
    __asm__ volatile("mov x12, xzr; mov x13, xzr; mov x14, xzr; mov x15, xzr; mov x16, xzr; mov x17, xzr"
                     ::: "x12", "x13", "x14", "x15", "x16", "x17");
}

int main(void)
{
    const uint64_t seed = UINT64_C(0x800000000000001d);
    uint64_t serial = seed;
    uint64_t cell = seed;
    assert(backward_without_cycle(seed, &cell, 0) == seed && cell == seed);
    assert(backward_without_cycle(seed, &cell, 1) == (seed ^ scale) && cell == (seed ^ scale));
    assert(backward_without_cycle(seed, &cell, 1) == seed && cell == (seed ^ scale));
    assert(wide_recurrence(0, seed) == seed);
    for (uint64_t count = 1; count <= 9; ++count) {
        serial = (serial ^ scale) * scale + UINT64_C(4886718345);
        assert(wide_recurrence(count, seed) == serial);
        uint64_t expected = seed ^ ((count & 1) ? scale : 0);
        uint64_t left = count;
        cell = seed;
        assert(entry_backedge(&cell, &left) == expected && cell == expected && left == 0);
        left = count;
        cell = seed;
        calls = 0;
        assert(wide_with_call(&cell, &left) == expected && cell == expected && left == 0 && calls == count);
        cell = seed;
        assert(short_branch_retry(&cell, count, 0) == expected && cell == expected);
        cell = seed;
        assert(short_branch_retry(&cell, count, 1) == scale + 3 && cell == scale + 3);
    }
}
SOURCE

run_object() {
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$1" -o "$tmp/run"
    "$tmp/run"
}

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/$opt.o"
    run_object "$tmp/$opt.o"
done

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed '/^opt\.loop\.constants;/d' "targets/$target.target" > "$tmp/legacy.target"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O0 "$fixture" -o "$tmp/legacy-O0.o"
cmp "$tmp/O0.o" "$tmp/legacy-O0.o"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O1 "$fixture" -o "$tmp/legacy-O1.o"
run_object "$tmp/legacy-O1.o"

# All allocatable registers are occupied. Planning must leave the object alone.
sed 's/^abi\.leaf\.registers .*/abi.leaf.registers 12;/' "targets/$target.target" > "$tmp/spill.target"
sed '/^opt\.loop\.constants;/d' "$tmp/spill.target" > "$tmp/spill-legacy.target"
for mode in spill spill-legacy; do
    "$ccx" --target-file="$tmp/$mode.target" --emit=obj -O1 "$fixture" -o "$tmp/$mode.o"
done
cmp "$tmp/spill.o" "$tmp/spill-legacy.o"
run_object "$tmp/spill.o"

# MADD can read x16, but this target's ordinary XOR rule cannot encode it.
# With only one candidate register, prefer the four-instruction constant to the three-instruction one.
mkdir "$tmp/restricted" "$tmp/retry"
cp targets/libsystem.imports "$tmp/restricted/"
cp "targets/$target.target" targets/libsystem.imports "$tmp/retry/"
sed 's/^abi\.leaf\.registers .*/abi.leaf.registers 12 13 14 16;/' "targets/$target.target" > "$tmp/restricted/$target.target"
sed '/^insn eor /s/u 5 0) { 0 5 0 0; 5 5 1 0; 16 5 2 0; }/u 4 0) { 0 5 0 0; 5 5 1 0; 16 4 2 0; }/' \
    targets/aarch64-linux-lp64.target > "$tmp/restricted/aarch64-linux-lp64.target"
sed '/^insn cbz /s/(u 5 0, s 21 2) { 0 5 0 0; 5 19 1 2; }/(u 5 0, s 7 2) { 0 5 0 0; 5 5 1 2; }/' \
    targets/aarch64-linux-lp64.target > "$tmp/retry/aarch64-linux-lp64.target"
for mode in restricted retry; do
    "$ccx" --target-file="$tmp/$mode/$target.target" --emit=obj -O1 "$fixture" -o "$tmp/$mode.o"
    run_object "$tmp/$mode.o"
done

for mode in O1 legacy-O1 restricted retry; do
    otool -tvV "$tmp/$mode.o" > "$tmp/$mode.s"
done
python3 - "$tmp" <<'PY'
import sys
from pathlib import Path


def functions(path):
    output = {}
    for line in path.read_text().splitlines():
        if line.startswith('_') and line.endswith(':'):
            body = output[line[1:-1]] = []
        elif fields := line.split(maxsplit=2):
            if len(fields) >= 2 and len(fields[0]) == 16 and fields[0][0] == '0':
                body.append((int(fields[0], 16), fields[1], fields[2] if len(fields) == 3 else ''))
    return output


def around_backedge(body):
    transfers = [(address, int(args.rsplit(',', 1)[-1], 16)) for address, op, args in body
                 if op in ('b', 'cbz', 'cbnz') or op.startswith('b.')]
    back_targets = [target for address, target in transfers if target < address]
    start = min(back_targets)
    return [op for address, op, _ in body if address < start], [op for address, op, _ in body if address >= start]


root = Path(sys.argv[1])
optimized = functions(root / 'O1.s')
control = functions(root / 'legacy-O1.s')
for symbol, chunks in [('wide_recurrence', 5), ('entry_backedge', 3), ('short_branch_retry', 15)]:
    prefix, loop = around_backedge(optimized[symbol])
    assert prefix.count('movk') == chunks and 'movk' not in loop, symbol
    assert 'movk' in around_backedge(control[symbol])[1], symbol

for symbol in ['wide_with_call', 'backward_without_cycle']:
    prefix, loop = around_backedge(optimized[symbol])
    assert 'movk' not in prefix and loop.count('movk') == 3, symbol

restricted = functions(root / 'restricted.s')['wide_recurrence']
assert ('eor', 'x9, x9, x10') in [(op, args) for _, op, args in restricted]
assert any(op == 'madd' and args.endswith(', x16, x11') for _, op, args in restricted)
assert around_backedge(restricted)[0].count('movk') == 3

normal = optimized['short_branch_retry']
retry = functions(root / 'retry.s')['short_branch_retry']
assert sum(op == 'b' for _, op, _ in normal) == 1
# The out-of-range CBZ needs two jumps. The rotated loop keeps its direct conditional backedge.
assert sum(op == 'b' for _, op, _ in retry) == 3
for body in normal, retry:
    (address, target), = [(address, int(args.rsplit(',', 1)[-1], 16))
                          for address, op, args in body if op == 'cbnz']
    assert target < address
assert 'movk' not in around_backedge(retry)[1]
PY

cat > "$tmp/main.ccx" <<'SOURCE'
module tests.loop_constants;
typedef unsigned long long U64;

extern "C" U64 recurrence(U64 value, U64 count)
{
    for (U64 i = 0; i < count; ++i)
        value = value * 0x9e3779b185ebca87ULL + i;
    return value;
}

int main(int argc, char **argv)
{
    return argv && recurrence(3, (U64)argc) == 0xdaa66d1491c35f95ULL ? 0 : 1;
}
SOURCE
cat > "$tmp/main.build" <<MANIFEST
target targets/$target.target
module tests.loop_constants $tmp/main.ccx
entry tests.loop_constants
MANIFEST
manifest="$tmp/main.build"
for mode in cold warm; do
    "$ccx" build "$manifest" -O1 --cache-dir="$tmp/cache" --stats="$tmp/$mode.stats" -o "$tmp/$mode"
done
grep -Fxq 'reused 1' "$tmp/warm.stats"
cmp "$tmp/cold" "$tmp/warm"
"$ccx" build "$manifest" -O1 --target-file="$tmp/legacy.target" \
    --cache-dir="$tmp/cache" --stats="$tmp/legacy.stats" -o "$tmp/legacy"
grep -Fxq 'reused 0' "$tmp/legacy.stats"
if cmp -s "$tmp/cold" "$tmp/legacy"; then exit 1; fi
"$tmp/cold"
"$tmp/legacy"
"$ccx" --target="$target" --emit=obj -O1 "$tmp/main.ccx" -o "$tmp/main.o"
"$ccx" --target-file="$tmp/legacy.target" --emit=exe "$tmp/main.o" -o "$tmp/legacy-link"
"$tmp/legacy-link"
