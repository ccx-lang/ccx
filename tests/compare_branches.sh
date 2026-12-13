#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=aarch64-macos-lp64
fixture=tests/ir/compare_branches.ir

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>
#include <stdint.h>

extern uint64_t unsigned_words(uint32_t, uint32_t, uint64_t, uint64_t);
extern int signed_words(int32_t, int32_t);
extern int signed_longs(int64_t, int64_t);
extern int unsigned_longs(uint64_t, uint64_t);
extern int equal_pointers(const void *, const void *);
extern int unequal_longs(uint64_t, uint64_t);
extern int used_on_edge(uint64_t, uint64_t);
extern int used_in_successor(int64_t, int64_t, uint64_t);
extern int separated_by_call(uint64_t, uint64_t);

static int observations;

void observe(int value)
{
    observations = 2 * observations + value;
}

int main(void)
{
    const uint64_t a = UINT64_C(0xFEDCBA9876543210), b = UINT64_C(0x119876543210FEDC);
    const int32_t words[] = {INT32_MIN, INT32_MAX, -1, 0, 1};
    const int64_t longs[] = {INT64_MIN, INT64_MAX, -1, 0, 1};
    for (unsigned i = 0; i < 5; ++i) {
        for (unsigned j = 0; j < 5; ++j) {
            assert(unsigned_words((uint32_t)words[i], (uint32_t)words[j], a, b) ==
                   ((uint32_t)words[i] < (uint32_t)words[j] ? a - b : b - a));
            assert(signed_words(words[i], words[j]) == (words[i] < words[j] ? 42 : -7));
            assert(signed_longs(longs[i], longs[j]) == (longs[i] >= longs[j] ? 42 : -7));
            assert(unsigned_longs((uint64_t)longs[i], (uint64_t)longs[j]) ==
                   ((uint64_t)longs[i] >= (uint64_t)longs[j] ? 42 : -7));
            assert(unequal_longs((uint64_t)longs[i], (uint64_t)longs[j]) == (i != j ? 42 : -7));
        }
    }
    assert(equal_pointers(&a, &a) == 42 && equal_pointers(&a, &b) == -7);
    assert(equal_pointers(0, 0) == 42 && equal_pointers(0, &b) == -7);
    assert(used_on_edge(a, b) == -7 && used_on_edge(b, a) == 43 && used_on_edge(a, a) == -7);
    assert(used_in_successor(-1, 1, 0) == 1 && observations == 0);
    assert(used_in_successor(41, -1, 42) == 0 && observations == 1);
    assert(used_in_successor(41, -1, 40) == 42 && observations == 3);
    assert(separated_by_call(b, a) == 42 && observations == 23);
    assert(separated_by_call(a, b) == -7 && observations == 63);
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

otool -tvV "$tmp/O1.o" > "$tmp/direct.s"
sed -n '/^_unsigned_words:/,/^_used_on_edge:/p' "$tmp/direct.s" > "$tmp/fused.s"
for condition in hs ge lt lo ne eq; do
    grep -Eq "b\.$condition[[:space:]]" "$tmp/fused.s"
done
if grep -Eq '(cset|cbz)[[:space:]]' "$tmp/fused.s"; then exit 1; fi
sed -n '/^_used_on_edge:/,$p' "$tmp/direct.s" > "$tmp/shared.s"
test "$(grep -Ec 'cset[[:space:]]' "$tmp/shared.s")" -ge 3
otool -tvV "$tmp/O0.o" | grep -Eq 'cset[[:space:]]'

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed '/^opt\.compare\.branch /,/^}$/d' "targets/$target.target" > "$tmp/legacy.target"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O0 "$fixture" -o "$tmp/legacy-O0.o"
cmp "$tmp/O0.o" "$tmp/legacy-O0.o"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O1 "$fixture" -o "$tmp/legacy-O1.o"
run_object "$tmp/legacy-O1.o"
otool -tvV "$tmp/legacy-O1.o" | grep -Eq 'cset[[:space:]]'

cat > "$tmp/main.ccx" <<'SOURCE'
module tests.compare_branches;

int main(int argc, char **argv)
{
    if (argc != 2)
        return 1;
    return 0;
}
SOURCE
cat > "$tmp/main.build" <<MANIFEST
target targets/$target.target
module tests.compare_branches $tmp/main.ccx
entry tests.compare_branches
MANIFEST
"$ccx" build "$tmp/main.build" -O1 --cache-dir="$tmp/cache" -o "$tmp/cold"
"$ccx" build "$tmp/main.build" -O1 --cache-dir="$tmp/cache" --stats="$tmp/warm.stats" -o "$tmp/warm"
grep -Fxq 'reused 1' "$tmp/warm.stats"
cmp "$tmp/cold" "$tmp/warm"
"$ccx" build "$tmp/main.build" --target-file="$tmp/legacy.target" -O1 \
    --cache-dir="$tmp/cache" --stats="$tmp/legacy.stats" -o "$tmp/legacy"
grep -Fxq 'reused 0' "$tmp/legacy.stats"
if cmp -s "$tmp/cold" "$tmp/legacy"; then exit 1; fi
"$tmp/cold" argument
"$tmp/legacy" argument

"$ccx" --target="$target" --emit=obj -O1 "$tmp/main.ccx" -o "$tmp/main.o"
"$ccx" --target-file="$tmp/legacy.target" --emit=exe "$tmp/main.o" -o "$tmp/legacy-link"
"$tmp/legacy-link" argument
