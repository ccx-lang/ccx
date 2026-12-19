#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=${2:-aarch64-macos-lp64}
# leaf_sum carries its pointer explicitly to exercise the register budget.
fixture=tests/ir/leaf_registers.ir

cat > "$tmp/probe.s" <<'SOURCE'
.text
.globl _probe_leaf_sum
.p2align 2
_probe_leaf_sum:
    adrp x8, _leaf_sum@PAGE
    add x8, x8, _leaf_sum@PAGEOFF
    b Lprobe

.globl _probe_leaf_swap
.p2align 2
_probe_leaf_swap:
    adrp x8, _leaf_swap@PAGE
    add x8, x8, _leaf_swap@PAGEOFF
Lprobe:
    stp x29, x30, [sp, #-32]!
    mov x29, sp
    stp x19, x20, [sp, #16]
    mov x19, #113
    mov x20, #217
    blr x8
    cmp x19, #113
    b.ne Lbad
    cmp x20, #217
    b.ne Lbad
    ldp x19, x20, [sp, #16]
    ldp x29, x30, [sp], #32
    ret
Lbad:
    brk #0
SOURCE

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>

typedef unsigned long long U64;
extern U64 probe_leaf_sum(const U64 *data, U64 count);
extern void probe_leaf_swap(U64 count, U64 a, U64 b, U64 c, U64 d, U64 *out);
extern U64 leaf_scramble(int flag, U64 start);
extern U64 leaf_reenter(U64 value);
extern U64 leaf_stack(U64 a, U64 b, U64 c, U64 d, U64 e, U64 f, U64 g, U64 h, U64 ninth);
extern int leaf_operands(int *slot, int bias);
extern int leaf_narrow(const unsigned char *data, unsigned char *out);
extern U64 counter;

int main(void)
{
    const U64 data[] = {0xFEDCBA9876543210ULL, 41, 0x124456789ABCDEF0ULL, 85};
    assert(probe_leaf_sum(data, 0) == 0);
    assert(probe_leaf_sum(data, 3) == data[0] + data[1] + data[2]);
    assert(probe_leaf_sum(data, 4) == data[0] + data[1] + data[2] + data[3]);
    for (unsigned count = 0; count < 6; ++count) {
        U64 output[4] = {0};
        probe_leaf_swap(count, data[0], data[1], data[2], data[3], output);
        for (unsigned i = 0; i < 4; ++i)
            assert(output[i] == data[i ^ (count & 1)]);
    }
    const U64 start = data[0], offset = start + 4097;
    assert(leaf_scramble(1, start) == ((start + 255) ^ (1ULL - 101) ^ (offset * 99) ^ (17 ^ 81)));
    assert(leaf_scramble(0, start) == ((71ULL + 412) ^ (12ULL - 1001) ^ (start * 19) ^ (51 ^ offset)));
    assert(leaf_reenter(42) == 44 && counter == 3);
    assert(leaf_stack(start, 1, 2, 3, 4, 5, 6, 7, offset) == start + offset);
    int slot[2] = {0x7fffef02, 211};
    unsigned first = (unsigned)slot[0] + 97;
    int remainder = (int)(first + 4095 + 4097) % 97;
    assert((unsigned)leaf_operands(slot, 97) == first + (unsigned)remainder + 1);
    assert(slot[0] == remainder && slot[1] == 211);
    const unsigned char narrow[3] = {0x80, 0x00, 0x81};
    unsigned char copied[3] = {0};
    assert(leaf_narrow(narrow, copied) == -32640);
    assert(copied[0] == 0x80 && copied[1] == 0x80 && copied[2] == 0x80);
    return 0;
}
SOURCE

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

if [ "$target" = aarch64-linux-lp64 ]; then
    . tests/aarch64_elf_registers.sh
    build_aarch64_elf_registers "$ccx" "$fixture" "$tmp/probe.s" "$tmp"

    sed '/^abi\.leaf\.registers /,$d' "targets/$target.target" > "$tmp/plain.target"
    cp "targets/$target.target.reloc" "$tmp/plain.target.reloc"
    "$ccx" --target-file="$tmp/plain.target" --emit=obj -O0 "$tmp/registers.ir" -o "$tmp/plain.o"
    cmp "$tmp/plain.o" "$tmp/registers-O0.o"
    "$ccx" --target-file="$tmp/plain.target" --input=obj --emit=exe \
        "$tmp/driver.o" "$tmp/probe.o" "$tmp/registers-O1.o" -o "$tmp/mixed"
    run_aarch64_registers "$tmp/mixed"

    "$ccx" build "$tmp/leaf.build" --cache-dir="$tmp/cache" -O1 -o "$tmp/cold"
    "$ccx" build "$tmp/leaf.build" --cache-dir="$tmp/cache" --stats="$tmp/warm.stats" -O1 -o "$tmp/warm"
    grep -qx 'reused 1' "$tmp/warm.stats"
    cmp "$tmp/cold" "$tmp/warm"
    "$ccx" build "$tmp/leaf.build" --target-file="$tmp/plain.target" --cache-dir="$tmp/cache" \
        --stats="$tmp/plain.stats" -O1 -o "$tmp/plain"
    grep -qx 'reused 0' "$tmp/plain.stats"
    run_aarch64_registers "$tmp/cold"
    run_aarch64_registers "$tmp/plain"
    if cmp -s "$tmp/cold" "$tmp/plain"; then exit 1; fi

    sed 's/^scratch 9 10 11;/scratch 9 10 12;/' "targets/$target.target" > "$tmp/overlap.target"
    if "$ccx" --target-file="$tmp/overlap.target" --emit=obj -O1 "$tmp/registers.ir" \
        -o "$tmp/rejected.o" 2>"$tmp/error"; then
        exit 1
    fi
    grep -q 'invalid or overlapping leaf allocation register' "$tmp/error"

    objdump=${CCX_LLVM_OBJDUMP:-$(command -v llvm-objdump || true)}
    if [ -n "$objdump" ]; then
        "$objdump" -d --disassemble-symbols=leaf_sum "$tmp/registers-O1.o" > "$tmp/leaf.s"
        grep -Eq 'ldr[[:space:]]+x1[2-7], \[x1[2-7]\]' "$tmp/leaf.s"
        if grep -Eq '(ldr|str).*\[sp' "$tmp/leaf.s"; then exit 1; fi
    fi
    exit 0
fi

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/leaf-$opt.o"
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/probe.s" "$tmp/leaf-$opt.o" -o "$tmp/leaf"
    "$tmp/leaf"
done

otool -tvV "$tmp/leaf-O0.o" | sed -n '/^_leaf_sum:/,/^_leaf_swap:/p' > "$tmp/baseline.s"
otool -tvV "$tmp/leaf-O1.o" | sed -n '/^_leaf_sum:/,/^_leaf_swap:/p' > "$tmp/allocated.s"
grep -q '^_leaf_sum:' "$tmp/allocated.s"
grep -q 'ldr.*\[sp' "$tmp/baseline.s"
register='x1[2-7]'
grep -Eq "ldr[[:space:]]+$register, \[$register\]" "$tmp/allocated.s"
grep -Eq "add[[:space:]]+$register, $register, $register[[:space:]]*$" "$tmp/allocated.s"
otool -tvV "$tmp/leaf-O1.o" | sed -n '/^_leaf_swap:/,/^_leaf_scramble:/p' > "$tmp/store.s"
grep -Eq "str[[:space:]]+$register, \[$register\]" "$tmp/store.s"
if grep -Eq '(ldr|str).*\[sp' "$tmp/allocated.s"; then
    cat "$tmp/allocated.s" >&2
    exit 1
fi

# Give an ordinary arithmetic rule a fixed clobber in its imported machine rules.
# Excluding that register through the allocator must match an explicit ABI mask.
mkdir "$tmp/fixed"
awk '
    /^target / { sub(/ 1;$/, " 2;") }
    /^rule / && !declared {
        print "insn alloc.clobber.x12 0xd280000c () implicit.clobber(12) { }"
        declared = 1
    }
    /^rule add\.wrap\.i64\.reg / {
        print "rule add.wrap.i64.reg { add ($0, $1, $2); alloc.clobber.x12 (); }"
        next
    }
    { print }
' targets/aarch64-linux-lp64.target > "$tmp/fixed/aarch64-linux-lp64.target"
cp "targets/$target.target" targets/libsystem.imports "$tmp/fixed/"
sed 's/^abi\.leaf\.registers 12 /abi.leaf.registers /' "targets/$target.target" > "$tmp/fixed/explicit.target"
for opt in O0 O1; do
    "$ccx" --target-file="$tmp/fixed/$target.target" --emit=obj "-$opt" "$fixture" -o "$tmp/fixed-$opt.o"
    "$ccx" --target-file="$tmp/fixed/explicit.target" --emit=obj "-$opt" "$fixture" -o "$tmp/explicit-$opt.o"
    cmp "$tmp/fixed-$opt.o" "$tmp/explicit-$opt.o"
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/probe.s" "$tmp/fixed-$opt.o" -o "$tmp/fixed-test"
    "$tmp/fixed-test"
done

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed 's/abi\.leaf\.registers .*/abi.leaf.registers 12 13;/' "targets/$target.target" > "$tmp/reduced.target"
"$ccx" --target-file="$tmp/reduced.target" --emit=obj -O1 "$fixture" -o "$tmp/reduced.o"
${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/probe.s" "$tmp/reduced.o" -o "$tmp/reduced"
"$tmp/reduced"
otool -tvV "$tmp/reduced.o" > "$tmp/reduced.s"
sed -n '/^_leaf_sum:/,/^_leaf_swap:/p' "$tmp/reduced.s" > "$tmp/reduced_sum.s"
grep -Eq 'ldr[[:space:]]+x2[0-8], \[x(19|2[0-8])\]' "$tmp/reduced_sum.s"
grep -Eq 'stp[[:space:]]+x19, x20, \[sp' "$tmp/reduced_sum.s"
grep -Eq 'ldp[[:space:]]+x19, x20, \[sp' "$tmp/reduced_sum.s"
sed -n '/^_leaf_scramble:/,/^_leaf_reenter:/p' "$tmp/reduced.s" > "$tmp/acyclic.s"
grep -Eq 'str.*\[sp' "$tmp/acyclic.s"
if grep -Eq '(^|[^[:alnum:]_])x(19|2[0-8])([^[:alnum:]_]|$)' "$tmp/acyclic.s"; then
    exit 1
fi

# The loop still runs correctly when its spill budget is one preserved register.
sed 's/abi\.call\.preserved .*/abi.call.preserved 19;/' "$tmp/reduced.target" > "$tmp/one.target"
"$ccx" --target-file="$tmp/one.target" --emit=obj -O1 "$fixture" -o "$tmp/one.o"
${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/probe.s" "$tmp/one.o" -o "$tmp/one"
"$tmp/one"
otool -tvV "$tmp/one.o" > "$tmp/one.s"
sed -n '/^_leaf_sum:/,/^_leaf_swap:/p' "$tmp/one.s" > "$tmp/one_sum.s"
grep -Eq 'str[[:space:]]+x19, \[sp' "$tmp/one_sum.s"
grep -Eq 'str[[:space:]]+x9, \[sp' "$tmp/one_sum.s"

# The allocator chooses x16 and x17. This package limits adds and i32 normalization
# to x0 through x15 and gives the unmarked store a writeback.
mkdir "$tmp/limited"
cp targets/libsystem.imports "$tmp/limited/"
sed -e 's/abi\.leaf\.registers .*/abi.leaf.registers 16 17;/' \
    -e '/^abi\.direct\.instructions /s/ str\.w / /' \
    "targets/$target.target" > "$tmp/limited/$target.target"
sed -E \
    -e '/^insn (add|addi\.w|sbfm) /s/u 5 0/u 4 0/g' \
    -e '/^insn (add|addi\.w|sbfm) /s/ 5 ([012] 0;)/ 4 \1/g' \
    -e '/^insn str\.w /a\
insn str.w.post 0xb8004400 (u 5 0, u 5 0) { 0 5 0 0; 5 5 1 0; }\
' \
    -e 's/^rule mem\.store\.i32 .*/rule mem.store.i32 str.w.post ($0, $1);/' \
    -e '/^abi\.leaf\.registers /,$d' \
    targets/aarch64-linux-lp64.target > "$tmp/limited/aarch64-linux-lp64.target"
"$ccx" --target-file="$tmp/limited/$target.target" --emit=obj -O1 "$fixture" -o "$tmp/limited.o"
${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/probe.s" "$tmp/limited.o" -o "$tmp/limited-run"
"$tmp/limited-run"
otool -tvV "$tmp/limited.o" | sed -n '/^_leaf_sum:/,/^_leaf_swap:/p' > "$tmp/limited.s"
grep -Eq 'add[[:space:]]+x9, x9, x10' "$tmp/limited.s"
otool -tvV "$tmp/limited.o" | sed -n '/^_leaf_operands:/,/^_leaf_narrow:/p' > "$tmp/limited-operands.s"
grep -Eq 'add[[:space:]]+w9, w9, #0xfff' "$tmp/limited-operands.s"
grep -Eq 'mov[[:space:]]+x10, #0x1001' "$tmp/limited-operands.s"
grep -Eq 'add[[:space:]]+w9, w9, w10' "$tmp/limited-operands.s"

sed 's/^abi\.direct\.instructions .*/abi.direct.instructions nonexistent;/' \
    "targets/$target.target" > "$tmp/invalid-direct.target"
if "$ccx" --target-file="$tmp/invalid-direct.target" --emit=obj -O1 "$fixture" -o "$tmp/invalid.o" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'unknown direct instruction: nonexistent' "$tmp/error"

sed 's/abi\.leaf\.registers .*/abi.leaf.registers 11;/' "targets/$target.target" > "$tmp/overlap.target"
if "$ccx" --target-file="$tmp/overlap.target" --emit=obj -O1 "$fixture" -o "$tmp/invalid.o" 2> "$tmp/error"; then
    exit 1
fi
grep -q 'invalid or overlapping leaf allocation register' "$tmp/error"

sed '/^abi\.leaf\.registers /,$d' "targets/$target.target" > "$tmp/legacy.target"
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

# Changing only direct instruction selection must invalidate the usual cache,
# while objects remain compatible with the default profile.
sed '/^abi\.direct\.instructions /d' "targets/$target.target" > "$tmp/scratch.target"
"$ccx" build "$tmp/leaf.build" --target-file="$tmp/scratch.target" \
    --cache-dir="$tmp/cache" --stats="$tmp/scratch.stats" -O1 -o "$tmp/scratch"
grep -q '^reused 0$' "$tmp/scratch.stats"
"$tmp/scratch"
if cmp -s "$tmp/cold" "$tmp/scratch"; then
    exit 1
fi
