#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=aarch64-macos-lp64
fixture=tests/ir/call_registers.ir

cat > "$tmp/abi.s" <<'SOURCE'
.text
.globl _clobber_stack
.p2align 2
_clobber_stack:
    ldr x1, [sp]
    b _clobber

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
SOURCE

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>

typedef unsigned long long U64;
extern U64 clobber(U64 a, U64 b);
extern U64 probe(U64 keep, U64 (*indirect)(U64, U64));
extern U64 register_stack_call(U64 keep);

int main(void)
{
    const U64 keep = 0xFBADBEEF01234567ULL;
    assert(probe(keep, clobber) == keep + ((keep + 17) ^ (keep + 86)));
    assert(register_stack_call(keep) == keep + keep + 83);
    return 0;
}
SOURCE

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/call-$opt.o"
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/abi.s" "$tmp/call-$opt.o" -o "$tmp/call"
    "$tmp/call"
done
otool -tvV "$tmp/call-O1.o" > "$tmp/allocated.s"
grep -q 'str.*x19, \[sp' "$tmp/allocated.s"
grep -q 'ldr.*x19, \[sp' "$tmp/allocated.s"
grep -q 'blr' "$tmp/allocated.s"

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed 's/abi\.call\.preserved .*/abi.call.preserved 19;/' "targets/$target.target" > "$tmp/reduced.target"
"$ccx" --target-file="$tmp/reduced.target" --emit=obj -O1 "$fixture" -o "$tmp/reduced.o"
${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/abi.s" "$tmp/reduced.o" -o "$tmp/reduced"
"$tmp/reduced"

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
