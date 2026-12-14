#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=${2:-aarch64-macos-lp64}
fixture=tests/ir/call_registers.ir

cat > "$tmp/abi.s" <<'SOURCE'
.text
.globl _clobber_stack
.p2align 2
_clobber_stack:
    ldr x1, [sp]
    b _clobber

.globl _clobber_pair
.p2align 2
_clobber_pair:
    b _clobber

.globl _read_large_frame
.p2align 2
_read_large_frame:
    ldr x1, [x0, #504]
    str xzr, [x0, #504]
    add x0, x1, #1
    ret

.globl _clobber
.p2align 2
_clobber:
    mov x9, sp
    tst x9, #15
    b.ne Lmisaligned
    mov x12, #12
    mov x13, #13
    mov x14, #14
    mov x15, #15
    mov x16, #16
    mov x17, #17
    add x0, x0, x1
    ret
Lmisaligned:
    brk #0

.globl _probe
.p2align 2
_probe:
    stp x29, x30, [sp, #-48]!
    mov x29, sp
    stp x19, x20, [sp, #16]
    str x21, [sp, #32]
    mov x19, #91
    mov x20, #102
    mov x21, #113
    bl _register_calls
    cmp x19, #91
    b.ne Lbad
    cmp x20, #102
    b.ne Lbad
    cmp x21, #113
    b.eq Ldone
Lbad:
    mov x0, #0
Ldone:
    ldr x21, [sp, #32]
    ldp x19, x20, [sp, #16]
    ldp x29, x30, [sp], #48
    ret
.globl _probe_register_pressure
.p2align 2
_probe_register_pressure:
    stp x21, x30, [sp, #-16]!
    mov x21, #113
    bl _register_pressure
    cmp x21, #113
    csel x0, x0, xzr, eq
    ldp x21, x30, [sp], #16
    ret

SOURCE

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>

typedef unsigned long long U64;
struct Pair { U64 first, second; };
struct Large { U64 first, second, third; };
extern U64 register_pair_call(struct Pair *out, U64 keep);
extern void register_large_call(struct Large *out, struct Large (*make)(U64, U64), U64 input);
extern U64 register_frame_far(const U64 *input);
extern U64 clobber(U64 a, U64 b);
extern U64 probe(U64 keep, U64 (*indirect)(U64, U64));
extern U64 register_stack_call(U64 keep);
extern U64 register_disjoint_call(U64 keep, int invoke);
extern U64 register_outgoing_call(U64 keep);
extern U64 register_result_at_call(U64 input);
extern U64 probe_register_pressure(U64 keep);
extern U64 register_loop_call(U64 input, U64 limit);
extern U64 coalesced_call_loop(U64 input, U64 limit);
extern U64 call_keeps_parameter(U64 input, U64 limit, U64 *observed);
extern U64 call_keeps_other_edge(U64 input, U64 limit, int update);
extern U64 call_result_crosses_call(U64 input, U64 limit);
extern U64 call_results_on_predecessors(U64 left, U64 right, U64 limit, int swap);

static struct Large make_large(U64 first, U64 second)
{
    return (struct Large){first, second, first ^ second};
}

int main(void)
{
    const U64 keep = 0xFBADBEEF01234567ULL;
    struct Pair pair = {0, 0};
    assert(register_pair_call(&pair, keep) == keep + 2);
    assert(pair.first == keep + 31 && pair.second == 29);
    struct Large large = {0, 0, 0};
    register_large_call(&large, make_large, keep);
    assert(large.first == keep + 5 && large.second == 53 && large.third == ((keep + 5) ^ 53));
    U64 frame_input[64];
    frame_input[63] = keep;
    assert(register_frame_far(frame_input) == keep + 1 && frame_input[63] == keep);
    assert(probe(keep, clobber) == keep + ((keep + 17) ^ (keep + 86)));
    assert(register_stack_call(keep) == keep + keep + 83);
    assert(register_disjoint_call(keep, 0) == keep);
    assert(register_disjoint_call(keep, 1) == 31);
    assert(register_outgoing_call(keep) == keep);
    assert(register_result_at_call(keep) == keep + 7);
    assert(probe_register_pressure(keep) == (keep ^ 3) + 7);
    assert(register_loop_call(keep, 0) == keep);
    assert(register_loop_call(keep, 4) == keep + 6);
    assert(coalesced_call_loop(keep, 0) == keep);
    assert(coalesced_call_loop(keep, 4) == keep + 6);
    U64 observed = 0;
    assert(call_keeps_parameter(keep, 4, &observed) == keep + 6 && observed == keep + 3);
    assert(call_keeps_other_edge(keep, 4, 0) == keep);
    assert(call_keeps_other_edge(keep, 4, 1) == keep + 28);
    assert(call_result_crosses_call(keep, 4) == keep + 6);
    assert(call_results_on_predecessors(keep, 9, 3, 0) == keep - 15);
    assert(call_results_on_predecessors(keep, 9, 3, 1) == 10 - keep);
    return 0;
}
SOURCE

if [ "$target" = aarch64-linux-lp64 ]; then
    . tests/aarch64_elf_registers.sh
    build_aarch64_elf_registers "$ccx" "$fixture" "$tmp/abi.s" "$tmp"
    objdump=${CCX_LLVM_OBJDUMP:-$(command -v llvm-objdump || true)}
    if [ -n "$objdump" ]; then
        "$objdump" -d --disassemble-symbols=register_calls "$tmp/registers-O1.o" > "$tmp/call.s"
        grep -Eq 'str[[:space:]]+x19, \[sp' "$tmp/call.s"
        grep -Eq 'ldr[[:space:]]+x19, \[sp' "$tmp/call.s"
        grep -Eq 'blr[[:space:]]+x[0-9]+' "$tmp/call.s"
    fi
    exit 0
fi

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/call-$opt.o"
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/abi.s" "$tmp/call-$opt.o" -o "$tmp/call"
    "$tmp/call"
done
otool -tvV "$tmp/call-O1.o" > "$tmp/allocated.s"
grep -q 'str.*x19, \[sp' "$tmp/allocated.s"
grep -q 'ldr.*x19, \[sp' "$tmp/allocated.s"
grep -q 'blr' "$tmp/allocated.s"

function_body()
{
    awk -v symbol="_$1:" '
        $0 == symbol { printing = 1; next }
        printing && /^[^[:space:]]+:/ { exit }
        printing { print }
    ' "${2:-$tmp/allocated.s}"
}

for func in register_disjoint_call register_result_at_call; do
    function_body "$func" > "$tmp/part.s"
    grep -Eq '[[:space:]]bl[[:space:]]' "$tmp/part.s"
    if grep -Eq '(^|[^[:alnum:]_])x(19|2[0-8])([^[:alnum:]_]|$)' "$tmp/part.s"; then exit 1; fi
done
function_body register_outgoing_call > "$tmp/part.s"
grep -q 'str.*x19, \[sp' "$tmp/part.s"
grep -q 'ldr.*x19, \[sp' "$tmp/part.s"
grep -Eq '[[:space:]]stp[[:space:]]+x29, x30, \[sp' "$tmp/part.s"
grep -Eq '[[:space:]]ldp[[:space:]]+x29, x30, \[sp' "$tmp/part.s"

# A 512-byte outgoing copy places the frame record beyond the paired offset range.
function_body register_frame_far > "$tmp/part.s"
for reg in x29 x30; do
    grep -Eq "[[:space:]]str[[:space:]]+$reg, \[sp" "$tmp/part.s"
    grep -Eq "[[:space:]]ldr[[:space:]]+$reg, \[sp" "$tmp/part.s"
done

# The small result is copied through its destination after the call.
function_body register_pair_call > "$tmp/part.s"
grep -Eq '[[:space:]]add[[:space:]]+x10, x19, #0x0' "$tmp/part.s"

# The large result is written by the callee through Darwin's x8 argument.
function_body register_large_call > "$tmp/part.s"
grep -Eq '[[:space:]]add[[:space:]]+x8, x1[2-7], #0x0' "$tmp/part.s"

# The call returns the next iteration's first argument into the same location
# used to prepare that argument. An intermediate register would leave a copy
# on the backedge.
function_body coalesced_call_loop > "$tmp/part.s"
if ! awk '
    $2 == "add" && $3 == "x0," { input = $4 }
    $2 == "bl" { call = 1; next }
    call && !checked { checked = ($2 == "add" && $3 == input && $4 == "x0,") ? 1 : -1 }
    END { exit checked != 1 }
' "$tmp/part.s"; then
    printf '%s\n' 'expected the call result to reuse the loop value register' >&2
    exit 1
fi

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed 's/abi\.call\.preserved .*/abi.call.preserved 19;/' "targets/$target.target" > "$tmp/reduced.target"
"$ccx" --target-file="$tmp/reduced.target" --emit=obj -O1 "$fixture" -o "$tmp/reduced.o"
${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/abi.s" "$tmp/reduced.o" -o "$tmp/reduced"
"$tmp/reduced"

# Leave one caller-saved register and two non-consecutive preserved ones.
# The first spans the call, and the second can hold the addend.
sed -e 's/abi\.leaf\.registers .*/abi.leaf.registers 12;/' \
    -e 's/abi\.call\.preserved .*/abi.call.preserved 19 21;/' \
    "targets/$target.target" > "$tmp/pressure.target"
"$ccx" --target-file="$tmp/pressure.target" --emit=obj -O1 "$fixture" -o "$tmp/pressure.o"
${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/abi.s" "$tmp/pressure.o" -o "$tmp/pressure"
"$tmp/pressure"
otool -tvV "$tmp/pressure.o" > "$tmp/pressure.s"
function_body register_pressure "$tmp/pressure.s" > "$tmp/part.s"
grep -Eq '[[:space:]]add[[:space:]]+x21, x12, #0x4' "$tmp/part.s"
grep -Eq '[[:space:]]stp[[:space:]]+x19, x21, \[sp' "$tmp/part.s"
grep -Eq '[[:space:]]ldp[[:space:]]+x19, x21, \[sp' "$tmp/part.s"

sed 's/abi\.call\.preserved .*/abi.call.preserved 18;/' "targets/$target.target" > "$tmp/overlap.target"
if "$ccx" --target-file="$tmp/overlap.target" --emit=obj -O1 "$fixture" -o "$tmp/invalid.o" 2> "$tmp/error"; then
    exit 1
fi
grep -q 'invalid or overlapping preserved allocation register' "$tmp/error"

cat > "$tmp/scalar_call.ccx" <<'SOURCE'
module scalar_call;
static int step(int value) { return value + 7; }
static int run(int count) {
    int value = 0;
    for (int i = 0; i < count; ++i)
        value = step(value) + i;
    return value;
}
int main(int argc, char **argv) {
    return argv && run(argc * 3) == 24 ? 0 : 1;
}
SOURCE
cat > "$tmp/call.build" <<SOURCE
target targets/$target.target
module scalar_call $tmp/scalar_call.ccx
entry scalar_call
SOURCE
"$ccx" build "$tmp/call.build" --cache-dir="$tmp/cache" -O1 -o "$tmp/normal"
"$ccx" build "$tmp/call.build" --target-file="$tmp/reduced.target" --cache-dir="$tmp/cache" \
    --stats="$tmp/reduced.stats" -O1 -o "$tmp/reduced-cache"
grep -q '^reused 0$' "$tmp/reduced.stats"
"$tmp/normal"
"$tmp/reduced-cache"

# The first two objects each define their own first callee, with different ABI layouts.
cat > "$tmp/layout_left.ccx" <<'SOURCE'
module test.layout_left;
static int distance(int value, int limit)
{
    if (value < limit)
        return value + limit;
    return value - limit;
}
export int first(int value) { return distance(value, 5); }
export int second(int value) { return distance(value, 13); }
SOURCE
cat > "$tmp/layout_right.ccx" <<'SOURCE'
module test.layout_right;
struct Triple { int first; int second; int third; };
static struct Triple adjust(int a, int b, int c, int d, int e, int f, int g, int h,
                            signed char delta, struct Triple value)
{
    if (a + b + c + d + e + f + g + h != 36)
        return (struct Triple){0, 0, 0};
    value.first += a + h + delta;
    return value;
}
export int adjusted(int value)
{
    struct Triple original = {value, 41, -6};
    struct Triple result = adjust(1, 2, 3, 4, 5, 6, 7, 8, -7, original);
    return original.first == value && result.second == 41 && result.third == -6 ? result.first : -1;
}
SOURCE
cat > "$tmp/layout_entry.ccx" <<'SOURCE'
module test.layout_entry;
import test.layout_left as left;
import test.layout_right as right;
int main(void)
{
    return left::first(10) == 5 && left::second(10) == 23 && right::adjusted(40) == 42 ? 0 : 1;
}
SOURCE
cat > "$tmp/layout.build" <<SOURCE
target targets/$target.target
module test.layout_left $tmp/layout_left.ccx
module test.layout_right $tmp/layout_right.ccx
module test.layout_entry $tmp/layout_entry.ccx
entry test.layout_entry
SOURCE
for opt in O0 O1; do
    "$ccx" build "$tmp/layout.build" "-$opt" -o "$tmp/layout"
    "$tmp/layout"
done

# Enable paired transfers by themselves, including for callers using stack slots.
sed '/^abi\.leaf\.registers /,$d' "targets/$target.target" > "$tmp/plain.target"
sed -n '/^opt\.stack\.pair /,/^}$/p' "targets/$target.target" > "$tmp/pair.rules"
cat "$tmp/plain.target" "$tmp/pair.rules" > "$tmp/pair.target"
for config in plain pair; do
    "$ccx" build "$tmp/layout.build" --target-file="$tmp/$config.target" -O0 -o "$tmp/$config-O0"
    "$ccx" build "$tmp/layout.build" --target-file="$tmp/$config.target" -O1 \
        --cache-dir="$tmp/pair-cache" --stats="$tmp/$config.stats" -o "$tmp/$config-O1"
    grep -Fxq 'reused 0' "$tmp/$config.stats"
    "$tmp/$config-O1"
done
cmp "$tmp/plain-O0" "$tmp/pair-O0"
if cmp -s "$tmp/plain-O1" "$tmp/pair-O1"; then exit 1; fi

sed 's/15 7 2 3;/15 6 2 3;/; s/s 10 3, u 1 0/s 9 3, u 1 0/' "$tmp/pair.target" > "$tmp/bad-pair.target"
if "$ccx" --target-file="$tmp/bad-pair.target" --emit=obj -O1 "$fixture" -o "$tmp/invalid.o" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'invalid stack register pair rule' "$tmp/error"
