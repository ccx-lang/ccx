#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=aarch64-macos-lp64
fixture=tests/ir/multiply_add.ir

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>
#include <stdint.h>

extern uint64_t multiply_add_long(uint64_t, uint64_t, uint64_t);
extern uint32_t multiply_add_word(uint32_t, uint32_t, uint32_t);
extern int32_t multiply_add_word_sign(uint32_t, uint32_t, uint32_t);
extern uint64_t multiply_add_immediate(uint64_t, uint64_t);
extern uint64_t multiply_add_spilled(uint64_t *, uint64_t, uint64_t, uint64_t);
extern uint64_t shared_product(uint64_t *, uint64_t, uint64_t, uint64_t);
extern uint64_t separated_product(uint64_t *, uint64_t, uint64_t, uint64_t);
extern uint64_t edge_product(uint64_t, uint64_t, uint64_t, int32_t);
extern uint64_t multiply_add_far(uint64_t *, uint64_t, uint64_t, uint64_t, int32_t);

int main(void)
{
    uint64_t out = 0;
    assert(multiply_add_far(&out, UINT64_MAX, 7, 9, 0) == UINT64_MAX - 6 && out == 0);
    assert(multiply_add_far(&out, UINT64_MAX, 7, 9, 1) == 2 && out == 2);
    const uint64_t values[] = {0, 1, 7, UINT32_C(0x80000000), UINT32_MAX,
                               UINT64_C(0x8000000000000000), UINT64_MAX};
    for (unsigned a = 0; a < sizeof values / sizeof values[0]; ++a) {
        for (unsigned b = 0; b < sizeof values / sizeof values[0]; ++b) {
            uint64_t x = values[a], y = values[b];
            assert(multiply_add_immediate(x, y) == x * y + UINT64_C(0x9E3779B185EBCA87));
            for (unsigned c = 0; c < sizeof values / sizeof values[0]; ++c) {
                uint64_t z = values[c], expected = x * y + z;
                uint32_t word = (uint32_t)expected;
                assert(multiply_add_long(x, y, z) == expected);
                assert(multiply_add_word((uint32_t)x, (uint32_t)y, (uint32_t)z) == word);
                assert(multiply_add_word_sign((uint32_t)x, (uint32_t)y, (uint32_t)z) ==
                       ((word & UINT32_C(0x80000000)) ? -1 : 1));
                assert(multiply_add_spilled(&out, x, y, z) == expected && out == expected);
                assert(shared_product(&out, x, y, z) == expected && out == x * y);
                assert(separated_product(&out, x, y, z) == expected && out == z);
                assert(edge_product(x, y, z, 0) == x * y);
                assert(edge_product(x, y, z, 1) == expected);
            }
        }
    }
}
SOURCE

run_object() {
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$1" -o "$tmp/run"
    "$tmp/run"
}

function_body() {
    awk -v symbol="_$2:" '
        $1 == symbol { body = 1; next }
        body && $1 ~ /^_/ { exit }
        body { print }
    ' "$1"
}

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/$opt.o"
    run_object "$tmp/$opt.o"
    otool -tvV "$tmp/$opt.o" > "$tmp/$opt.s"
done
if grep -Eq 'madd[[:space:]]' "$tmp/O0.s"; then exit 1; fi
for func in multiply_add_long multiply_add_immediate multiply_add_spilled; do
    function_body "$tmp/O1.s" "$func" | grep -Eq 'madd[[:space:]]+x[0-9]+'
done
for func in multiply_add_word multiply_add_word_sign; do
    function_body "$tmp/O1.s" "$func" | grep -Eq 'madd[[:space:]]+w[0-9]+'
done
for func in shared_product separated_product edge_product; do
    function_body "$tmp/O1.s" "$func" > "$tmp/ordinary.s"
    grep -Eq 'mul[[:space:]]' "$tmp/ordinary.s"
    if grep -Eq 'madd[[:space:]]' "$tmp/ordinary.s"; then exit 1; fi
done

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed '/^opt\.multiply\.add /,/^}$/d' "targets/$target.target" > "$tmp/legacy.target"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O0 "$fixture" -o "$tmp/legacy-O0.o"
cmp "$tmp/O0.o" "$tmp/legacy-O0.o"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O1 "$fixture" -o "$tmp/legacy-O1.o"
run_object "$tmp/legacy-O1.o"
if otool -tvV "$tmp/legacy-O1.o" | grep -Eq 'madd[[:space:]]'; then exit 1; fi

sed 's/^abi\.leaf\.registers .*/abi.leaf.registers 12;/' "targets/$target.target" > "$tmp/spill.target"
"$ccx" --target-file="$tmp/spill.target" --emit=obj -O1 "$fixture" -o "$tmp/spill.o"
run_object "$tmp/spill.o"
otool -tvV "$tmp/spill.o" > "$tmp/spill.s"
function_body "$tmp/spill.s" multiply_add_spilled | grep -Eq 'madd[[:space:]]+x9, x9, x10, x11'

# Targets can supply sign extension inside ordinary word arithmetic rules.
mkdir "$tmp/word"
cp targets/libsystem.imports "$tmp/word/"
sed -E '/^abi\.normalize\.i32;/d; /^opt\.compare\.(branch|zero) /,/^}$/d' "targets/$target.target" > "$tmp/word/$target.target"
sed 's/^rule add\.wrap\.i32\.reg .*/rule add.wrap.i32.reg { add.w ($0, $1, $2); sbfm ($0, $0, 0, 31); }/' \
    targets/aarch64-linux-lp64.target > "$tmp/word/aarch64-linux-lp64.target"
"$ccx" --target-file="$tmp/word/$target.target" --emit=obj -O1 "$fixture" -o "$tmp/word.o"
run_object "$tmp/word.o"
otool -tvV "$tmp/word.o" > "$tmp/word.s"
if grep -Eq 'madd[[:space:]]+w[0-9]+' "$tmp/word.s"; then exit 1; fi
grep -Eq 'madd[[:space:]]+x[0-9]+' "$tmp/word.s"

# Force one emit retry while register allocation and multiply-add stay active.
mkdir "$tmp/short"
cp "targets/$target.target" targets/libsystem.imports "$tmp/short/"
sed '/^insn cbz /s/(u 5 0, s 21 2) { 0 5 0 0; 5 19 1 2; }/(u 5 0, s 7 2) { 0 5 0 0; 5 5 1 2; }/' \
    targets/aarch64-linux-lp64.target > "$tmp/short/aarch64-linux-lp64.target"
"$ccx" --target-file="$tmp/short/$target.target" --emit=obj -O1 "$fixture" -o "$tmp/short.o"
run_object "$tmp/short.o"
otool -tvV "$tmp/short.o" > "$tmp/short.s"
function_body "$tmp/O1.s" multiply_add_far | awk '$2 == "b" { exit 1 }'
function_body "$tmp/short.s" multiply_add_far > "$tmp/retry.s"
grep -Eq 'madd[[:space:]]+x[0-9]+' "$tmp/retry.s"
test "$(grep -Ec '[[:space:]]b[[:space:]]' "$tmp/retry.s")" -eq 2

cat > "$tmp/main.ccx" <<'SOURCE'
module tests.multiply_add;
typedef unsigned long long U64;

extern "C" U64 scale(U64 left, U64 right, U64 bias)
{
    return left * right + bias;
}

int main(int argc, char **argv)
{
    U64 n = (U64)argc;
    return argv && scale(n, n + 3, n + 11) == 32 ? 0 : 1;
}
SOURCE
cat > "$tmp/main.build" <<MANIFEST
target targets/$target.target
module tests.multiply_add $tmp/main.ccx
entry tests.multiply_add
MANIFEST
"$ccx" build "$tmp/main.build" -O1 --cache-dir="$tmp/cache" -o "$tmp/cold"
"$tmp/cold" one two
otool -tvV "$tmp/cold" | grep -Eq 'madd[[:space:]]'
"$ccx" build "$tmp/main.build" -O1 --cache-dir="$tmp/cache" --stats="$tmp/warm.stats" -o "$tmp/warm"
grep -Fxq 'reused 1' "$tmp/warm.stats"
cmp "$tmp/cold" "$tmp/warm"
"$ccx" build "$tmp/main.build" --target-file="$tmp/legacy.target" -O1 \
    --cache-dir="$tmp/cache" --stats="$tmp/legacy.stats" -o "$tmp/legacy"
grep -Fxq 'reused 0' "$tmp/legacy.stats"
"$tmp/legacy" one two
"$ccx" --target="$target" --emit=obj -O1 "$tmp/main.ccx" -o "$tmp/main.o"
"$ccx" --target-file="$tmp/legacy.target" --emit=exe "$tmp/main.o" -o "$tmp/legacy-link"
"$tmp/legacy-link" one two
