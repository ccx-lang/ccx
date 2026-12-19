#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=aarch64-macos-lp64
fixture=tests/ir/shifted_logical.ir

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>
#include <stdint.h>

extern uint32_t and_lsl_word(uint32_t, uint32_t);
extern uint32_t or_lsr_word(uint32_t, uint32_t);
extern int32_t xor_asr_word_sign(uint32_t, uint32_t);
extern uint64_t and_asr_long(uint64_t, uint64_t);
extern uint64_t or_lsl_long(uint64_t, uint64_t);
extern uint64_t xor_lsr_long_spill(uint64_t *, uint64_t, uint64_t);
extern uint64_t shifted_recurrence(uint64_t, uint64_t);
extern uint64_t shared_shift(uint64_t *, uint64_t, uint64_t, int32_t);
extern uint64_t edge_shift_use(uint64_t, uint64_t, int32_t);
extern uint64_t separated_shift(uint64_t *, uint64_t, uint64_t);
extern uint64_t dynamic_shift(uint64_t, uint64_t, uint64_t);
extern uint64_t shifted_far(uint64_t *, uint64_t, uint64_t, int32_t);

int main(void)
{
    const uint64_t values[] = {0, 1, 7, UINT32_C(0x80000000), UINT32_MAX,
                               UINT64_C(0x8000000000000000), UINT64_MAX};
    for (unsigned a = 0; a < sizeof values / sizeof values[0]; ++a) {
        const uint64_t scale = UINT64_C(0x9e3779b185ebca87);
        for (unsigned n = 0; n < 7; ++n) {
            uint64_t expected = values[a];
            for (unsigned left = n; left; --left)
                expected = (scale ^ (expected >> 13)) * scale + left;
            assert(shifted_recurrence(values[a], n) == expected);
        }
        for (unsigned b = 0; b < sizeof values / sizeof values[0]; ++b) {
            uint64_t x = values[a], y = values[b], result = y ^ (x >> 13), out = 0;
            uint32_t wx = (uint32_t)x, wy = (uint32_t)y;
            assert(and_lsl_word(wx, wy) == ((wx << 31) & wy));
            assert(or_lsr_word(wx, wy) == (wy | (wx >> 7)));
            assert(xor_asr_word_sign(wx, wy) == (((wx ^ wy) >> 31) ? -1 : 1));
            assert(and_asr_long(x, y) == ((x >> 63) ? y : 0));
            assert(or_lsl_long(x, y) == ((x << 63) | y));
            assert(xor_lsr_long_spill(&out, x, y) == result && out == result);
            assert(shared_shift(&out, x, y, 0) == x >> 13 && out == x >> 13);
            assert(shared_shift(&out, x, y, 1) == result && out == x >> 13);
            assert(edge_shift_use(x, y, 0) == x >> 13);
            assert(edge_shift_use(x, y, 1) == result);
            assert(separated_shift(&out, x, y) == result && out == y);
            assert(dynamic_shift(x, y, 0) == (x ^ y));
            assert(dynamic_shift(x, y, 63) == ((x >> 63) ^ y));
            out = ~y;
            assert(shifted_far(&out, x, y, 0) == y && out == ~y);
            assert(shifted_far(&out, x, y, 1) == result && out == result);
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
shifted='[[:space:]](and|orr|eor)[[:space:]].*, (lsl|lsr|asr) #'
if grep -Eq "$shifted" "$tmp/O0.s"; then exit 1; fi
for func in and_lsl_word or_lsr_word xor_asr_word_sign and_asr_long or_lsl_long xor_lsr_long_spill; do
    function_body "$tmp/O1.s" "$func" | grep -Eq "$shifted"
done
for func in shared_shift edge_shift_use separated_shift dynamic_shift out_of_range_shift negative_shift; do
    function_body "$tmp/O1.s" "$func" > "$tmp/unfused.s"
    grep -Eq '[[:space:]](lsl|lsr)[[:space:]]' "$tmp/unfused.s"
    if grep -Eq "$shifted" "$tmp/unfused.s"; then exit 1; fi
done
function_body "$tmp/O1.s" shifted_recurrence > "$tmp/loop.s"
grep -Eq "$shifted" "$tmp/loop.s"
grep -Eq '[[:space:]]madd[[:space:]]' "$tmp/loop.s"
awk '$2 == "movk" { words++ } $2 == "cmp" && words != 3 { exit 1 } END { if (words != 3) exit 1 }' "$tmp/loop.s"

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed '/^opt\.logical\.shift /,/^}$/d' "targets/$target.target" > "$tmp/legacy.target"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O0 "$fixture" -o "$tmp/legacy-O0.o"
cmp "$tmp/O0.o" "$tmp/legacy-O0.o"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O1 "$fixture" -o "$tmp/legacy-O1.o"
run_object "$tmp/legacy-O1.o"
if otool -tvV "$tmp/legacy-O1.o" | grep -Eq "$shifted"; then exit 1; fi

# A target selects rules by operation and width even when its declarations are reordered.
awk '
    /^opt\.logical\.shift / { shift_block = 1 }
    shift_block && /^[[:space:]]*rule / { rules[++count] = $0; next }
    shift_block && /^}/ {
        for (i = count; i > 0; --i) print rules[i]
        shift_block = 0
    }
    { print }
' "targets/$target.target" > "$tmp/reordered.target"
"$ccx" --target-file="$tmp/reordered.target" --emit=obj -O1 "$fixture" -o "$tmp/reordered.o"
cmp "$tmp/O1.o" "$tmp/reordered.o"

# Hold the result pointer in the sole allocation register, forcing both operands to spill.
sed 's/^abi\.leaf\.registers .*/abi.leaf.registers 12;/' "targets/$target.target" > "$tmp/spill.target"
"$ccx" --target-file="$tmp/spill.target" --emit=obj -O1 "$fixture" -o "$tmp/spill.o"
run_object "$tmp/spill.o"
otool -tvV "$tmp/spill.o" > "$tmp/spill.s"
function_body "$tmp/spill.s" xor_lsr_long_spill | grep -Eq 'eor[[:space:]]+x9, x9, x10, lsr #13'

# A custom package can normalize XOR in its ordinary word rule.
mkdir "$tmp/word" "$tmp/short"
cp targets/libsystem.imports "$tmp/word/"
cp "targets/$target.target" targets/libsystem.imports "$tmp/short/"
sed -E '/^abi\.normalize\.i32;/d; /^opt\.compare\.(branch|zero) /,/^}$/d' "targets/$target.target" > "$tmp/word/$target.target"
sed 's/^rule xor\.i32\.reg .*/rule xor.i32.reg { eor.w ($0, $1, $2); sbfm ($0, $0, 0, 31); }/' \
    targets/aarch64-linux-lp64.target > "$tmp/word/aarch64-linux-lp64.target"
sed '/^insn cbz /s/(u 5 0, s 21 2) { 0 5 0 0; 5 19 1 2; }/(u 5 0, s 7 2) { 0 5 0 0; 5 5 1 2; }/' \
    targets/aarch64-linux-lp64.target > "$tmp/short/aarch64-linux-lp64.target"
for mode in word short; do
    "$ccx" --target-file="$tmp/$mode/$target.target" --emit=obj -O1 "$fixture" -o "$tmp/$mode.o"
    run_object "$tmp/$mode.o"
    otool -tvV "$tmp/$mode.o" > "$tmp/$mode.s"
done
if grep -Eq '[[:space:]](and|orr|eor)[[:space:]]+w.*(lsl|lsr|asr) #' "$tmp/word.s"; then exit 1; fi
grep -Eq 'eor[[:space:]]+x.*, lsr #13' "$tmp/word.s"
function_body "$tmp/O1.s" shifted_far | awk '$2 == "b" { exit 1 }'
function_body "$tmp/short.s" shifted_far > "$tmp/retry.s"
grep -Eq "$shifted" "$tmp/retry.s"
test "$(grep -Ec '[[:space:]]b[[:space:]]' "$tmp/retry.s")" -eq 2

cat > "$tmp/main.ccx" <<'SOURCE'
module tests.shifted_logical;
typedef unsigned long long U64;

extern "C" U64 mix(U64 value)
{
    return value ^ (value >> 13);
}

int main(int argc, char **argv)
{
    U64 value = ((U64)argc << 20) | 0x77;
    return argv && mix(value) == 0x1000f7 ? 0 : 1;
}
SOURCE
cat > "$tmp/main.build" <<MANIFEST
target targets/$target.target
module tests.shifted_logical $tmp/main.ccx
entry tests.shifted_logical
MANIFEST
for mode in cold warm; do
    "$ccx" build "$tmp/main.build" -O1 --cache-dir="$tmp/cache" --stats="$tmp/$mode.stats" -o "$tmp/$mode"
done
grep -Fxq 'reused 1' "$tmp/warm.stats"
cmp "$tmp/cold" "$tmp/warm"
"$ccx" build "$tmp/main.build" -O1 --target-file="$tmp/legacy.target" \
    --cache-dir="$tmp/cache" --stats="$tmp/legacy.stats" -o "$tmp/legacy"
grep -Fxq 'reused 0' "$tmp/legacy.stats"
if cmp -s "$tmp/cold" "$tmp/legacy"; then exit 1; fi
"$tmp/cold"
"$tmp/legacy"
"$ccx" --target="$target" --emit=obj -O1 "$tmp/main.ccx" -o "$tmp/main.o"
"$ccx" --target-file="$tmp/legacy.target" --emit=exe "$tmp/main.o" -o "$tmp/legacy-link"
"$tmp/legacy-link"
