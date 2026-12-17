#!/bin/sh
set -eu

ccx=$1
target=riscv64-linux-lp64
fixture=tests/ir/riscv64_registers.ir
. tests/runner.sh
find_linux_runner riscv64 || exit 0
clang=${CCX_TEST_CLANG:-$(command -v clang || true)}
if [ -z "$clang" ] || ! "$clang" --print-targets | grep -q '^[[:space:]]*riscv64[[:space:]]'; then
    skip_check clang "no Clang for RV64 ELF register tests"
    exit 0
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
cat > "$tmp/driver.s" <<'ASM'
.text
.globl main
main:
    addi sp, sp, -32
    sd ra, 24(sp)
    sd s1, 16(sp)
    sd s2, 8(sp)
    li s1, 197
    li s2, 233
    li a0, 13
    li a1, 17
    jal ra, rv_saved
    li t0, 72
    bne a0, t0, .Lbad
    li t0, 197
    bne s1, t0, .Lbad
    li t0, 233
    bne s2, t0, .Lbad
    li a0, 13
    li a1, 17
    jal ra, rv_leaf
    li t0, 64
    bne a0, t0, .Lbad
    li a0, 0
    j .Lexit
.Lbad:
    li a0, 1
.Lexit:
    ld s2, 8(sp)
    ld s1, 16(sp)
    ld ra, 24(sp)
    addi sp, sp, 32
    ret

.globl clobber_temporaries
clobber_temporaries:
    slli a0, a0, 1
    addi a0, a0, 3
    li t3, 21
    li t4, 34
    li t5, 55
    li t6, 89
    ret
ASM

"$clang" --target=riscv64-linux-gnu -march=rv64im -mabi=lp64 -mno-relax -c "$tmp/driver.s" -o "$tmp/driver.o"
sed -e '/^abi\.leaf\.registers /d' -e '/^abi\.call\.preserved /d' "targets/$target.target" > "$tmp/base.target"
cp "targets/$target.target.reloc" "$tmp/base.target.reloc"
cp "$tmp/base.target" "$tmp/candidate.target"
cp "$tmp/base.target.reloc" "$tmp/candidate.target.reloc"
cat >> "$tmp/candidate.target" <<'TARGET'

abi.leaf.registers 28 29 30 31;
abi.call.preserved 9 18 19 20 21 22 23 24 25 26 27;
TARGET
"$ccx" target check "$tmp/candidate.target"
sed 's/^abi.leaf.registers .*/abi.leaf.registers 10;/' "$tmp/candidate.target" > "$tmp/invalid.target"
if "$ccx" target check "$tmp/invalid.target" > "$tmp/check.log" 2>&1; then
    exit 1
fi
grep -q 'invalid or overlapping leaf allocation register' "$tmp/check.log"
sed 's/^abi.call.preserved .*/abi.call.preserved 8;/' "$tmp/candidate.target" > "$tmp/invalid.target"
if "$ccx" target check "$tmp/invalid.target" > "$tmp/check.log" 2>&1; then
    exit 1
fi
grep -q 'invalid or overlapping preserved allocation register' "$tmp/check.log"

for opt in O0 O1; do
    "$ccx" --target-file="$tmp/candidate.target" --emit=obj "-$opt" "$fixture" -o "$tmp/$opt.o"
    "$ccx" --target-file="$tmp/base.target" --emit=exe "$tmp/$opt.o" "$tmp/driver.o" -o "$tmp/probe"
    ${linux_runner:+"$linux_runner"} "$tmp/probe"
done
"$ccx" --target-file="$tmp/base.target" --emit=obj -O0 "$fixture" -o "$tmp/base-O0.o"
cmp "$tmp/base-O0.o" "$tmp/O0.o"

objdump=${CCX_LLVM_OBJDUMP:-$(command -v llvm-objdump || true)}
if [ -n "$objdump" ]; then
    "$objdump" -d --no-show-raw-insn "$tmp/O1.o" > "$tmp/probe.s"
    for reg in s1 s2; do
        grep -Eq "sd[[:space:]]+$reg," "$tmp/probe.s"
        grep -Eq "ld[[:space:]]+$reg," "$tmp/probe.s"
    done
    sed -n '/<rv_leaf>:/,/^$/p' "$tmp/probe.s" > "$tmp/leaf.s"
    grep -Eq '[[:space:]]t[3-6],' "$tmp/leaf.s"
fi

# Both variants share the cache directory and target name. Rebuild objects when
# the pools change, and reuse them on the next build with that same configuration.
for variant in base candidate; do
    for build in cold warm; do
        "$ccx" build benchmarks/integer_linux.build --target-file="$tmp/$variant.target" -O1 \
            --cache-dir="$tmp/cache" --stats="$tmp/$variant-$build.stats" -o "$tmp/$variant-$build"
    done
    grep -Fxq 'reused 0' "$tmp/$variant-cold.stats"
    grep -Eq '^reused [1-9][0-9]*$' "$tmp/$variant-warm.stats"
    cmp "$tmp/$variant-cold" "$tmp/$variant-warm"
    test "$(${linux_runner:+"$linux_runner"} "$tmp/$variant-warm" fib 12)" = 144
done
if cmp -s "$tmp/base-cold" "$tmp/candidate-cold"; then exit 1; fi
