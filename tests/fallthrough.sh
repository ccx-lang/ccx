#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=aarch64-macos-lp64
fixture=tests/ir/fallthrough.ir

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>
#include <stdint.h>

extern uint64_t adjacent_args(uint64_t *, uint64_t, uint64_t);
extern uint64_t true_next(uint64_t *, uint64_t, uint64_t, int64_t);
extern uint64_t false_next(uint64_t *, uint64_t, uint64_t, int);
extern uint64_t same_next(uint64_t *, uint64_t, uint64_t, uint64_t);
extern uint64_t nonadjacent(uint64_t *, uint64_t, uint64_t, int);
extern uint64_t reenter(uint64_t *);
extern int far_conditional(uint64_t *, int, uint64_t, uint64_t);

static unsigned observations;

void observe_far(uint64_t value)
{
    assert(value == 73);
    ++observations;
}

int main(void)
{
    const uint64_t a = UINT64_C(0xFEDCBA9876543210), b = UINT64_C(0x119876543210FEDC);
    uint64_t out[] = {0, 0};
    assert(adjacent_args(out, a, b) == a && out[0] == a && out[1] == b);
    assert(true_next(out, a, b, INT64_MIN) == a && out[0] == b);
    assert(true_next(out, a, b, 0) == b && out[0] == a);
    assert(false_next(out, a, b, 1) == a && out[0] == b);
    assert(false_next(out, a, b, 0) == b && out[0] == a);
    assert(same_next(out, a, b, UINT64_MAX) == b && out[0] == a);
    assert(same_next(out, a, b, 0) == a && out[0] == b);
    assert(nonadjacent(out, a, b, 1) == a && out[0] == b);
    assert(nonadjacent(out, a, b, 0) == b && out[0] == a);
    for (uint64_t count = 1; count <= 5; ++count) {
        out[0] = count;
        assert(reenter(out) == 0 && out[0] == 0);
    }
    assert(far_conditional(out, 0, 73, 12) == -7 && out[0] == 0 && observations == 0);
    assert(far_conditional(out, 1, 73, 12) == 42 && out[0] == 12 && observations == 1);
}
SOURCE

run_object() {
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$1" -o "$tmp/run"
    "$tmp/run"
    otool -tvV "$1" > "$2"
}

count_jumps() {
    actual=$(awk -v symbol="_$2:" '
        $1 == symbol { found = 1; next }
        found && $1 ~ /^_/ { exit }
        found && $2 == "b" { jumps++ }
        END { if (!found) exit 1; print jumps+0 }
    ' "$1")
    if [ "$actual" -ne "$3" ]; then
        printf 'expected %s unconditional jumps in %s, found %s\n' "$3" "$2" "$actual" >&2
        exit 1
    fi
}

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/$opt.o"
    run_object "$tmp/$opt.o" "$tmp/$opt.s"
done

count_jumps "$tmp/O0.s" adjacent_args 1
count_jumps "$tmp/O0.s" same_next 2
count_jumps "$tmp/O1.s" adjacent_args 0
count_jumps "$tmp/O1.s" true_next 1
count_jumps "$tmp/O1.s" false_next 1
count_jumps "$tmp/O1.s" same_next 1
count_jumps "$tmp/O1.s" nonadjacent 2
count_jumps "$tmp/O1.s" reenter 0
count_jumps "$tmp/O1.s" far_conditional 0
sed -n '/^_true_next:/,/^_false_next:/p' "$tmp/O1.s" | grep -Eq 'b\.lt[[:space:]]'
sed -n '/^_false_next:/,/^_same_next:/p' "$tmp/O1.s" | grep -Eq 'cbz[[:space:]]'
"$ccx" --target="$target" --emit=ir -O1 "$fixture" -o "$tmp/optimized.ir"
sed -n '/^func @reenter(/,/^}/p' "$tmp/optimized.ir" > "$tmp/entry.ir"
grep -Eq '^  cbr i32 .*, entry, done$' "$tmp/entry.ir"

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed '/^abi\.leaf\.registers /,$d' "targets/$target.target" > "$tmp/stack.target"
"$ccx" --target-file="$tmp/stack.target" --emit=obj -O1 "$fixture" -o "$tmp/stack.o"
run_object "$tmp/stack.o" "$tmp/stack.s"
count_jumps "$tmp/stack.s" adjacent_args 0
count_jumps "$tmp/stack.s" true_next 2
count_jumps "$tmp/stack.s" false_next 1
count_jumps "$tmp/stack.s" same_next 1

# Restrict CBZ to a signed seven-bit byte displacement. The near block exceeds
# that range, while the local skip over the edge copies and jump still fits.
sed '/^insn cbz /s/(u 5 0, s 21 2) { 0 5 0 0; 5 19 1 2; }/(u 5 0, s 7 2) { 0 5 0 0; 5 5 1 2; }/' \
    targets/aarch64-linux-lp64.target > "$tmp/aarch64-linux-lp64.target"
"$ccx" --target-file="$tmp/stack.target" --emit=obj -O1 "$fixture" -o "$tmp/short.o"
run_object "$tmp/short.o" "$tmp/short.s"
count_jumps "$tmp/short.s" far_conditional 2
