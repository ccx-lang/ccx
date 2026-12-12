#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=aarch64-macos-lp64
fixture=tests/ir/leaf_registers.ir

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>

typedef unsigned long long U64;
extern U64 leaf_sum(const U64 *data, U64 count);
extern void leaf_swap(U64 count, U64 a, U64 b, U64 c, U64 d, U64 *out);
extern U64 leaf_scramble(int flag, U64 start);
extern U64 leaf_reenter(U64 value);
extern U64 leaf_stack(U64 a, U64 b, U64 c, U64 d, U64 e, U64 f, U64 g, U64 h, U64 ninth);
extern U64 counter;

int main(void)
{
    const U64 data[] = {0xFEDCBA9876543210ULL, 41, 0x124456789ABCDEF0ULL, 85};
    assert(leaf_sum(data, 0) == 0);
    assert(leaf_sum(data, 4) == data[0] + data[1] + data[2] + data[3]);
    for (unsigned count = 0; count < 6; ++count) {
        U64 output[4] = {0};
        leaf_swap(count, data[0], data[1], data[2], data[3], output);
        for (unsigned i = 0; i < 4; ++i)
            assert(output[i] == data[i ^ (count & 1)]);
    }
    const U64 start = data[0], offset = start + 4097;
    assert(leaf_scramble(1, start) == ((start + 255) ^ (1ULL - 101) ^ (offset * 99) ^ (17 ^ 81)));
    assert(leaf_scramble(0, start) == ((71ULL + 412) ^ (12ULL - 1001) ^ (start * 19) ^ (51 ^ offset)));
    assert(leaf_reenter(42) == 44 && counter == 3);
    assert(leaf_stack(start, 1, 2, 3, 4, 5, 6, 7, offset) == start + offset);
    return 0;
}
SOURCE

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/leaf-$opt.o"
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/leaf-$opt.o" -o "$tmp/leaf"
    "$tmp/leaf"
done

otool -tvV "$tmp/leaf-O0.o" | sed -n '/^_leaf_sum:/,/^_leaf_swap:/p' > "$tmp/baseline.s"
otool -tvV "$tmp/leaf-O1.o" | sed -n '/^_leaf_sum:/,/^_leaf_swap:/p' > "$tmp/allocated.s"
grep -q '^_leaf_sum:' "$tmp/allocated.s"
grep -q 'ldr.*\[sp' "$tmp/baseline.s"
grep -q 'ldr.*\[x' "$tmp/allocated.s"
if grep -Eq '(ldr|str).*\[sp' "$tmp/allocated.s"; then
    cat "$tmp/allocated.s" >&2
    exit 1
fi

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed 's/abi\.leaf\.registers .*/abi.leaf.registers 12 13;/' "targets/$target.target" > "$tmp/reduced.target"
"$ccx" --target-file="$tmp/reduced.target" --emit=obj -O1 "$fixture" -o "$tmp/reduced.o"
${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/reduced.o" -o "$tmp/reduced"
"$tmp/reduced"
otool -tvV "$tmp/reduced.o" | grep -q 'str.*\[sp'

sed 's/abi\.leaf\.registers .*/abi.leaf.registers 11;/' "targets/$target.target" > "$tmp/overlap.target"
if "$ccx" --target-file="$tmp/overlap.target" --emit=obj -O1 "$fixture" -o "$tmp/invalid.o" 2> "$tmp/error"; then
    exit 1
fi
grep -q 'invalid or overlapping leaf allocation register' "$tmp/error"

cat > "$tmp/leaf.ccx" <<'SOURCE'
module leaf;
static int sum(int n) {
    int result = 0;
    for (int i = 0; i < n; ++i)
        result += i;
    return result;
}
int main(int argc, char **argv) {
    return argv && sum(argc * 5) == 10 ? 0 : 1;
}
SOURCE
cat > "$tmp/leaf.build" <<SOURCE
target targets/$target.target
module leaf $tmp/leaf.ccx
entry leaf
SOURCE
sed '/^abi\.leaf\.registers /d; /^abi\.call\.preserved /d' "targets/$target.target" > "$tmp/legacy.target"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O0 "$tmp/leaf.ccx" -o "$tmp/legacy.o"
"$ccx" --target="$target" --emit=obj -O0 "$tmp/leaf.ccx" -o "$tmp/default.o"
cmp "$tmp/legacy.o" "$tmp/default.o"
"$ccx" --target="$target" --input=obj --emit=exe "$tmp/legacy.o" -o "$tmp/from-legacy"
"$tmp/from-legacy"
"$ccx" build "$tmp/leaf.build" --cache-dir="$tmp/cache" -O1 -o "$tmp/cold"
"$ccx" build "$tmp/leaf.build" --cache-dir="$tmp/cache" --stats="$tmp/warm.stats" -O1 -o "$tmp/warm"
"$ccx" build "$tmp/leaf.build" --target-file="$tmp/legacy.target" \
    --cache-dir="$tmp/cache" --stats="$tmp/legacy.stats" -O1 -o "$tmp/legacy"
grep -q '^reused 1$' "$tmp/warm.stats"
grep -q '^reused 0$' "$tmp/legacy.stats"
"$tmp/cold"
"$tmp/warm"
"$tmp/legacy"
cmp "$tmp/cold" "$tmp/warm"
if cmp -s "$tmp/cold" "$tmp/legacy"; then
    exit 1
fi
