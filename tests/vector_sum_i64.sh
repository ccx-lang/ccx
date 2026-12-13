#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=aarch64-macos-lp64
fixture=tests/ir/vector_sum_i64.ir

cat > "$tmp/driver.c" <<'C'
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

extern uint64_t seeded_sum(uint64_t seed, uint64_t count, const void *data);
extern uint64_t volatile_sum(const uint64_t *data, uint64_t count);
extern uint64_t strided_sum(const uint64_t *data, uint64_t count);

int main(void)
{
    const size_t page = (size_t)sysconf(_SC_PAGESIZE);
    unsigned char *buffer = mmap(NULL, 2 * page, PROT_READ | PROT_WRITE,
                                  MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(buffer != MAP_FAILED);
    assert(mprotect(buffer + page, page, PROT_NONE) == 0);
    assert(seeded_sum(UINT64_MAX, 0, buffer + page) == UINT64_MAX);
    assert(volatile_sum((const uint64_t *)(buffer + page), 0) == 0);

    for (unsigned pad = 0; pad <= 1; ++pad) {
        for (uint64_t n = 1; n <= 257; ++n) {
            unsigned char *data = buffer + page - n * sizeof(uint64_t) - pad;
            uint64_t total = 0, seed = UINT64_C(0xFEDCBA9876543210) + n;
            for (uint64_t i = 0; i < n; ++i) {
                uint64_t value = UINT64_C(0x7FFFFFFF80000000) + (i * 173) % 2063;
                memcpy(data + i * sizeof value, &value, sizeof value);
                total += value;
            }
            assert(seeded_sum(seed, n, data) == total + seed);
            if (!pad)
                assert(volatile_sum((const uint64_t *)data, n) == total);
        }
    }
    assert(munmap(buffer, 2 * page) == 0);
    const uint64_t strided[] = {1, 0, 2, UINT64_MAX, 3, 0, 4, 0, 5, 0, 6, 0, 7, 0, 8};
    assert(strided_sum(strided, 8) == 36);
    return 0;
}
C

run_object() {
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$1" -o "$tmp/run"
    "$tmp/run"
}

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/$opt.o"
    run_object "$tmp/$opt.o"
done

otool -tvV "$tmp/O1.o" > "$tmp/vector.s"
sed -n '/^_seeded_sum:/,/^_volatile_sum:/p' "$tmp/vector.s" |
    grep -Eq 'ldp[[:space:]]+q6, q7'
sed -n '/^_volatile_sum:/,$p' "$tmp/vector.s" > "$tmp/scalar.s"
if grep -Eq 'ldp[[:space:]]+q[0-9]+, q[0-9]+' "$tmp/scalar.s"; then
    exit 1
fi

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed '/^abi\.leaf\.registers /,$d' "targets/$target.target" > "$tmp/vector-only.target"
sed -n '/^opt\.sum\.i64 /,/^}$/p' "targets/$target.target" >> "$tmp/vector-only.target"
"$ccx" --target-file="$tmp/vector-only.target" --emit=obj -O1 "$fixture" -o "$tmp/vector-only.o"
run_object "$tmp/vector-only.o"
otool -tvV "$tmp/vector-only.o" > "$tmp/vector-only.s"
sed -n '/^_seeded_sum:/,/^_volatile_sum:/p' "$tmp/vector-only.s" |
    grep -Eq 'ldp[[:space:]]+q6, q7'

sed 's/^opt\.sum\.i64 align 32 interleave {/opt.sum.i64 align 32 {/; /^  insn neon\.ldp4\.second /d; /^  rule sum\.pair\.groups /,/^}$/ { /^}$/!d; }' \
    "targets/$target.target" > "$tmp/single.target"
"$ccx" --target-file="$tmp/single.target" --emit=obj -O0 "$fixture" -o "$tmp/single-O0.o"
cmp "$tmp/O0.o" "$tmp/single-O0.o"
"$ccx" --target-file="$tmp/single.target" --emit=obj -O1 "$fixture" -o "$tmp/single-O1.o"
run_object "$tmp/single-O1.o"
otool -tvV "$tmp/single-O1.o" > "$tmp/single.s"
grep -Eq 'ldp[[:space:]]+q2, q3' "$tmp/single.s"
if grep -Eq 'ldp[[:space:]]+q6, q7' "$tmp/single.s"; then exit 1; fi

sed '/^opt\.sum\.i64 /,/^}$/d' "targets/$target.target" > "$tmp/scalar.target"
"$ccx" --target-file="$tmp/scalar.target" --emit=obj -O0 "$fixture" -o "$tmp/scalar-O0.o"
cmp "$tmp/O0.o" "$tmp/scalar-O0.o"
"$ccx" --target-file="$tmp/scalar.target" --emit=obj -O1 "$fixture" -o "$tmp/scalar-O1.o"
otool -tvV "$tmp/scalar-O1.o" > "$tmp/scalar-only.s"
if grep -Eq 'ldp[[:space:]]+q[0-9]+, q[0-9]+' "$tmp/scalar-only.s"; then
    exit 1
fi
run_object "$tmp/scalar-O1.o"
for symbol in _volatile_sum _strided_sum; do
    scalar=$(nm -n "$tmp/scalar-O1.o" | awk -v symbol="$symbol" '$3 == symbol {print $1}')
    vector=$(nm -n "$tmp/O1.o" | awk -v symbol="$symbol" '$3 == symbol {print $1}')
    test "$((0x$scalar % 32))" -eq "$((0x$vector % 32))"
done

mkdir "$tmp/optional-only"
cp "targets/$target.target" targets/libsystem.imports "$tmp/optional-only/"
sed '/^rule and\.i64\.reg /d' targets/aarch64-linux-lp64.target > "$tmp/optional-only/aarch64-linux-lp64.target"
"$ccx" --target-file="$tmp/optional-only/$target.target" --emit=obj -O1 "$fixture" -o "$tmp/optional.o"
run_object "$tmp/optional.o"
otool -tvV "$tmp/optional.o" | grep -Eq 'ldp[[:space:]]+q[0-9]+, q[0-9]+'

sed '/^}$/i\
  rule unexpected.optimization ret ();
' "targets/$target.target" > "$tmp/invalid.target"
if "$ccx" --target-file="$tmp/invalid.target" --emit=obj -O0 "$fixture" -o "$tmp/invalid.o" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'vector sum requires exactly its own rules' "$tmp/error"

sed 's/^opt\.sum\.i64 align 32/opt.sum.i64 align 3/' "targets/$target.target" > "$tmp/invalid.target"
if "$ccx" --target-file="$tmp/invalid.target" --emit=obj -O1 "$fixture" -o "$tmp/invalid.o" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'invalid vector sum prefix alignment' "$tmp/error"

sed '/^reloc\.call /i\
text.align 2;
' "targets/$target.target" > "$tmp/invalid.target"
if "$ccx" --target-file="$tmp/invalid.target" --emit=obj -O1 "$fixture" -o "$tmp/invalid.o" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'vector sum requires four-byte instruction alignment' "$tmp/error"

cat > "$tmp/source.ccx" <<'CCX'
module tests.vector_sum;
typedef unsigned long long U64;

extern "C" U64 source_sum(const U64 *data, U64 count)
{
    U64 sum = 0xD23456789ABCDEFFULL;
    for (U64 i = 0; i < count; ++i)
        sum += data[i];
    return sum;
}

int main(int argc, char **argv)
{
    const U64 values[] = {1, 2, 3, 4, 5};
    return argv && argc == 5 && source_sum(values, (unsigned)argc) == 0xD23456789ABCDF0EULL ? 0 : 1;
}
CCX
cat > "$tmp/source.build" <<MANIFEST
target targets/$target.target
module tests.vector_sum $tmp/source.ccx
entry tests.vector_sum
MANIFEST
"$ccx" build "$tmp/source.build" -O1 --cache-dir="$tmp/cache" -o "$tmp/source"
"$tmp/source" a b c d
"$ccx" build "$tmp/source.build" -O1 --cache-dir="$tmp/cache" --stats="$tmp/warm.stats" -o "$tmp/source-warm"
grep -q '^reused 1$' "$tmp/warm.stats"
cmp "$tmp/source" "$tmp/source-warm"
otool -tvV "$tmp/source" > "$tmp/source.s"
grep -Eq 'ldp[[:space:]]+q6, q7' "$tmp/source.s"
"$ccx" build "$tmp/source.build" --target-file="$tmp/single.target" -O1 \
    --cache-dir="$tmp/cache" --stats="$tmp/single.stats" -o "$tmp/source-single"
grep -q '^reused 0$' "$tmp/single.stats"
"$tmp/source-single" a b c d
if cmp -s "$tmp/source" "$tmp/source-single"; then exit 1; fi
"$ccx" build "$tmp/source.build" --target-file="$tmp/scalar.target" -O1 \
    --cache-dir="$tmp/cache" --stats="$tmp/scalar.stats" -o "$tmp/source-scalar"
grep -q '^reused 0$' "$tmp/scalar.stats"
"$tmp/source-scalar" a b c d

# The shorter prefix can round to the same length at alignments 16 and 32.
# Use a larger alignment that changes this fixture's prefix padding.
sed 's/^opt\.sum\.i64 align 32/opt.sum.i64 align 256/' "targets/$target.target" > "$tmp/align256.target"
"$ccx" build "$tmp/source.build" --target-file="$tmp/align256.target" -O1 \
    --cache-dir="$tmp/cache" --stats="$tmp/align256.stats" -o "$tmp/source-align256"
grep -q '^reused 0$' "$tmp/align256.stats"
"$tmp/source-align256" a b c d
if cmp -s "$tmp/source" "$tmp/source-align256"; then
    exit 1
fi
"$ccx" --target="$target" --emit=obj -O1 "$tmp/source.ccx" -o "$tmp/source-pair.o"
"$ccx" --target-file="$tmp/single.target" --emit=exe "$tmp/source-pair.o" -o "$tmp/from-legacy"
"$tmp/from-legacy" a b c d
