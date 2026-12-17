#!/bin/sh
set -eu

ccx=$1
. tests/runner.sh
clang=${CCX_TEST_CLANG:-$(command -v clang || true)}
if [ -z "$clang" ]; then
    skip_check clang "no Clang for external ELF objects; set CCX_TEST_CLANG"
    exit 0
fi
clang_targets=$("$clang" --print-targets)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

run_elf()
{
    if [ "$runnable" = 0 ]; then
        return
    fi
    status=0
    if [ -n "$runner" ]; then
        "$runner" "$1" || status=$?
    else
        "$1" || status=$?
    fi
    test "$status" -eq 42
}

verify_x86_leaf_allocation()
{
    sed '/^opt\.register\.move /d' "targets/$profile.target" > "$tmp/leaf.target"
    sed '/^abi\.call\.preserved /d' "$tmp/leaf.target" > "$tmp/leaf-base.target"
    for leaf_profile in leaf leaf-base; do
        cp "targets/$profile.target.reloc" "$tmp/$leaf_profile.target.reloc"
    done
    cat > "$tmp/leaf-wrapper.ir" <<'SOURCE'
ir 1
target x86-64-linux-lp64
extern @mix(%value: i64, %shift: i64, %divisor: i64, %extra: i64) -> i64;
func @wrap(%value: i64, %shift: i64, %divisor: i64, %extra: i64) -> i64 {
entry:
  %ret = call i64 @mix(%value, %shift, %divisor, %extra)
  ret %ret
}
SOURCE
    "$ccx" -O1 --target-file="$tmp/leaf-base.target" --emit=obj "$tmp/leaf-wrapper.ir" -o "$tmp/wrapper-base.o"
    "$ccx" -O1 --target="$profile" --emit=obj "$tmp/leaf-wrapper.ir" -o "$tmp/wrapper.o"
    if cmp -s "$tmp/wrapper-base.o" "$tmp/wrapper.o"; then exit 1; fi
    "$clang" --target=x86_64-linux-gnu -c tests/interop/elf/x86_sysv_leaf_probe.s -o "$tmp/leaf-probe.o"
    for profile_opt in O0 O1; do
        "$ccx" "-$profile_opt" --target-file="$tmp/leaf-base.target" --emit=obj tests/ir/x86_sysv_leaf_registers.ir \
            -o "$tmp/leaf-base-$profile_opt.o"
        "$ccx" "-$profile_opt" --target-file="$tmp/leaf.target" --emit=obj tests/ir/x86_sysv_leaf_registers.ir \
            -o "$tmp/leaf-preserved-$profile_opt.o"
        "$ccx" --target="$profile" --emit=exe "$tmp/leaf-probe.o" "$tmp/wrapper.o" "$tmp/leaf-preserved-$profile_opt.o" \
            -o "$tmp/leaf-exe"
        run_elf "$tmp/leaf-exe"
    done
    cmp "$tmp/leaf-base-O0.o" "$tmp/leaf-preserved-O0.o"
    if cmp -s "$tmp/leaf-base-O1.o" "$tmp/leaf-preserved-O1.o"; then exit 1; fi

    awk '/^abi\.call\.preserved / { print "rule register.move mov ($0, $1);" } { print }' \
        "$tmp/leaf.target" > "$tmp/leaf-move.target"
    cp "targets/$profile.target.reloc" "$tmp/leaf-move.target.reloc"
    "$ccx" -O1 --target-file="$tmp/leaf-move.target" --emit=obj tests/ir/x86_sysv_leaf_registers.ir \
        -o "$tmp/leaf-move.o"
    "$ccx" --target="$profile" --emit=exe "$tmp/leaf-probe.o" "$tmp/wrapper.o" "$tmp/leaf-move.o" \
        -o "$tmp/leaf-exe"
    run_elf "$tmp/leaf-exe"

    sed '/^abi\.call\.preserved /d' "$tmp/leaf-move.target" > "$tmp/x86-64-linux-lp64.target"
    sed '/^regclass /,$d' "targets/$profile.target" > "$tmp/leaf-import.target"
    printf '\nrules.from x86-64-linux-lp64;\nabi.call.preserved 13 14;\n' >> "$tmp/leaf-import.target"
    cp "targets/$profile.target.reloc" "$tmp/leaf-import.target.reloc"
    "$ccx" -O1 --target-file="$tmp/leaf-import.target" --emit=obj tests/ir/x86_sysv_leaf_registers.ir \
        -o "$tmp/leaf-import.o"
    cmp "$tmp/leaf-move.o" "$tmp/leaf-import.o"

    cp "$tmp/leaf.target" "$tmp/leaf-local.target"
    cp "targets/$profile.target.reloc" "$tmp/leaf-local.target.reloc"
    printf 'opt.register.move { rule register.move mov ($0, $1); }\n' >> "$tmp/leaf-local.target"
    for profile_opt in O0 O1; do
        "$ccx" "-$profile_opt" --target-file="$tmp/leaf-local.target" --emit=obj tests/ir/x86_sysv_leaf_registers.ir \
            -o "$tmp/leaf-local-$profile_opt.o"
    done
    cmp "$tmp/leaf-preserved-O0.o" "$tmp/leaf-local-O0.o"
    cmp "$tmp/leaf-move.o" "$tmp/leaf-local-O1.o"
    cp "$tmp/leaf-local.target" "$tmp/x86-64-linux-lp64.target"
    "$ccx" -O1 --target-file="$tmp/leaf-import.target" --emit=obj tests/ir/x86_sysv_leaf_registers.ir \
        -o "$tmp/leaf-import-with-local-source.o"
    cmp "$tmp/leaf-preserved-O1.o" "$tmp/leaf-import-with-local-source.o"

    awk '/^insn mov / { print "insn mov.low 0xc08948 size 3 (u 3 0, u 3 0) { 16 3 0 0; 19 3 1 0; }" }
         /^abi\.call\.preserved / { print "rule register.move mov.low ($0, $1);" }
         { print }' "$tmp/leaf.target" > "$tmp/leaf-move-low.target"
    cp "targets/$profile.target.reloc" "$tmp/leaf-move-low.target.reloc"
    "$ccx" -O1 --target-file="$tmp/leaf-move-low.target" --emit=obj tests/ir/x86_sysv_leaf_registers.ir \
        -o "$tmp/leaf-move-low.o"
    cmp "$tmp/leaf-preserved-O1.o" "$tmp/leaf-move-low.o"

    sed '/^insn shl\.cl /s/implicit.use(1)/implicit.use(1, 13, 14)/' "$tmp/leaf.target" > "$tmp/leaf-filtered.target"
    grep -q '^insn shl\.cl .*implicit.use(1, 13, 14)' "$tmp/leaf-filtered.target"
    sed '/^abi\.call\.preserved /d' "$tmp/leaf-filtered.target" > "$tmp/leaf-filtered-base.target"
    for leaf_profile in leaf-filtered leaf-filtered-base; do
        cp "targets/$profile.target.reloc" "$tmp/$leaf_profile.target.reloc"
        "$ccx" -O1 --target-file="$tmp/$leaf_profile.target" --emit=obj tests/ir/x86_sysv_leaf_registers.ir \
            -o "$tmp/$leaf_profile.o"
    done
    cmp "$tmp/leaf-filtered.o" "$tmp/leaf-filtered-base.o"

    for invalid_regs in '13 13' '12' '8'; do
        sed "s/^abi\.call\.preserved 13 14;/abi.call.preserved $invalid_regs;/" "$tmp/leaf.target" > "$tmp/invalid-leaf.target"
        if "$ccx" target check "$tmp/invalid-leaf.target" > "$tmp/invalid-leaf.log" 2>&1; then exit 1; fi
        grep -q 'invalid or overlapping preserved allocation register' "$tmp/invalid-leaf.log"
    done
}

verify_x86_call_allocation()
{
    call_target=$1
    call_fixture=tests/ir/x86_sysv_call_registers.ir
    "$clang" --target=x86_64-linux-gnu -c tests/interop/x86_sysv_call_probe.S -o "$tmp/call-probe.o"
    for call_opt in O0 O1; do
        "$ccx" "-$call_opt" --target-file="$tmp/leaf-base.target" --emit=obj "$call_fixture" -o "$tmp/call-base-$call_opt.o"
        "$ccx" "-$call_opt" --target="$profile" --emit=obj "$call_fixture" -o "$tmp/call-$call_opt.o"
        "$ccx" "-$call_opt" --target-file="$call_target" --emit=obj "$call_fixture" -o "$tmp/call-move-$call_opt.o"
        "$ccx" "-$call_opt" --target-file="$tmp/leaf-local.target" --emit=obj "$call_fixture" -o "$tmp/call-local-$call_opt.o"
        for call_mode in call call-move call-local; do
            "$ccx" --target="$profile" --emit=exe "$tmp/call-probe.o" "$tmp/$call_mode-$call_opt.o" -o "$tmp/call-exe"
            run_elf "$tmp/call-exe"
        done
    done
    for call_mode in call call-move call-local; do
        cmp "$tmp/call-base-O0.o" "$tmp/$call_mode-O0.o"
        if cmp -s "$tmp/call-base-O1.o" "$tmp/$call_mode-O1.o"; then exit 1; fi
    done
    cmp "$tmp/call-move-O1.o" "$tmp/call-local-O1.o"
    cmp "$tmp/call-O1.o" "$tmp/call-local-O1.o"
    for call_profile in leaf-filtered leaf-filtered-base; do
        "$ccx" -O1 --target-file="$tmp/$call_profile.target" --emit=obj "$call_fixture" -o "$tmp/call-$call_profile.o"
    done
    cmp "$tmp/call-leaf-filtered.o" "$tmp/call-leaf-filtered-base.o"
}

for arch in riscv64 aarch64 x86_64; do
    set --
    case "$arch" in
        riscv64)
            profile=riscv64-linux-lp64
            backend=riscv64
            set -- -march=rv64im -mabi=lp64 -mno-relax -mcmodel=medany
            ;;
        aarch64)
            profile=aarch64-linux-lp64
            backend=aarch64
            ;;
        x86_64)
            profile=x86-64-linux-lp64
            backend=x86-64
            ;;
    esac
    if ! printf '%s\n' "$clang_targets" | grep -Eq "^[[:space:]]+$backend[[:space:]]"; then
        skip_check clang "$clang cannot emit $arch objects; set CCX_TEST_CLANG to a Clang that can"
        continue
    fi
    runnable=1
    runner=
    if find_linux_runner "$arch"; then runner=$linux_runner; else runnable=0; fi
    if [ "$arch" = x86_64 ]; then
        verify_x86_leaf_allocation
        verify_x86_call_allocation "$tmp/leaf-move.target"
        "$ccx" -O1 --target="$profile" --emit=obj tests/interop/elf/elf_abi.ccx -o "$tmp/ccx-default-O1.o"
        "$ccx" -O1 --target-file="$tmp/leaf-move.target" --emit=obj tests/interop/elf/elf_abi.ccx -o "$tmp/ccx-allocated.o"
    fi
    "$ccx" --target="$profile" --emit=obj tests/interop/elf/elf_abi.ccx -o "$tmp/ccx.o"
    for opt in 0 2; do
        "$clang" --target="$arch-linux-gnu" -O"$opt" -g -fno-pic -fno-pie -fno-stack-protector \
            -ffunction-sections -fdata-sections "$@" -c tests/interop/elf/elf_reference.c -o "$tmp/reference.o"
        "$ccx" --input=obj --target="$profile" --emit=exe "$tmp/ccx.o" "$tmp/reference.o" -o "$tmp/mixed"
        run_elf "$tmp/mixed"
        "$ccx" --target="$profile" --emit=exe "$tmp/reference.o" "$tmp/ccx.o" -o "$tmp/reversed"
        run_elf "$tmp/reversed"
        if [ "$arch" = x86_64 ]; then
            for object in ccx-default-O1 ccx-allocated; do
                "$ccx" --target="$profile" --emit=exe "$tmp/$object.o" "$tmp/reference.o" -o "$tmp/allocated"
                run_elf "$tmp/allocated"
            done
        fi
    done

    printf 'int main(int argc, char **argv) { return argc == 1 && argv[0] ? 42 : 1; }\n' > "$tmp/main.c"
    "$clang" --target="$arch-linux-gnu" -O2 -fno-pic -fno-pie "$@" -c "$tmp/main.c" -o "$tmp/main.o"
    "$ccx" --target="$profile" --emit=exe "$tmp/main.o" -o "$tmp/standalone"
    run_elf "$tmp/standalone"

    printf '.text\n.globl capacity_padding\ncapacity_padding:\n.space %s\n' 4194304 > "$tmp/padding.s"
    "$clang" --target="$arch-linux-gnu" "$@" -c "$tmp/padding.s" -o "$tmp/padding.o"
    "$ccx" --target="$profile" --emit=exe "$tmp/main.o" "$tmp/padding.o" -o "$tmp/large_text"
    run_elf "$tmp/large_text"
    printf '.text\n.globl capacity_padding\ncapacity_padding:\n.space %s\n' 8388608 > "$tmp/padding.s"
    "$clang" --target="$arch-linux-gnu" "$@" -c "$tmp/padding.s" -o "$tmp/padding.o"
    if "$ccx" --target="$profile" --emit=exe "$tmp/main.o" "$tmp/padding.o" -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -q 'external ELF text exceeds size or alignment limit' "$tmp/error"
    test ! -e "$tmp/rejected"

    if "$ccx" --target="$profile" --emit=exe "$tmp/reference.o" "$tmp/main.o" -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -q 'undefined linked symbol: ccx_' "$tmp/error"
    if "$ccx" --target="$profile" --emit=exe "$tmp/reference.o" "$tmp/reference.o" "$tmp/ccx.o" \
        -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -q 'duplicate linked symbol: elf_' "$tmp/error"
    test ! -e "$tmp/rejected"
done

# An assembler-provided RV64 entry uses the same section addresses as CCX objects.
if printf '%s\n' "$clang_targets" | grep -Eq '^[[:space:]]+riscv64[[:space:]]'; then
    cat > "$tmp/entry.s" <<'ASM'
.text
.balign 64
.global _start
.type _start,@function
_start:
    lla sp, __stack_top
    tail boot
.size _start, .-_start
ASM
    printf 'module t.boot;\nextern "C" int boot(void) { return 42; }\n' > "$tmp/boot.ccx"
    "$clang" --target=riscv64-none-elf -march=rv64im -mabi=lp64 -mno-relax -c "$tmp/entry.s" -o "$tmp/entry.o"
    "$ccx" --target=riscv64-none-lp64 --emit=obj "$tmp/boot.ccx" -o "$tmp/boot.o"
    "$ccx" --target=riscv64-none-lp64 --emit=exe --runtime=none --startup=none \
        --entry-symbol=_start --memory-layout=tests/targets/bare_elf.layout "$tmp/boot.o" "$tmp/entry.o" -o "$tmp/board"
    python3 - "$tmp/board" <<'PY'
import struct
import sys

image = open(sys.argv[1], "rb").read()
entry, phoff = struct.unpack_from("<QQ", image, 24)
_, _, offset, address = struct.unpack_from("<IIQQ", image, phoff)
assert address == 0x80000000 and entry == address + 64
stack_hi, stack_lo, boot_hi, boot_lo = struct.unpack_from("<4i", image, offset + entry - address)
assert stack_hi & 0x7f == 0x17 and stack_lo & 0x7f == 0x13
assert entry + (stack_hi & ~0xfff) + (stack_lo >> 20) == 0x80100000
assert boot_hi & 0x7f == 0x17 and boot_lo & 0x7f == 0x67
assert entry + 8 + (boot_hi & ~0xfff) + (boot_lo >> 20) == address
PY
    cat > "$tmp/unaligned-entry.s" <<'ASM'
.text
.byte 0
.global _start
.type _start,@function
_start:
    .byte 0, 0, 0
.size _start, .-_start
ASM
    "$clang" --target=riscv64-none-elf -march=rv64im -mabi=lp64 -mno-relax -c "$tmp/unaligned-entry.s" -o "$tmp/unaligned-entry.o"
    if "$ccx" --target=riscv64-none-lp64 --emit=exe --runtime=none --startup=none \
        --entry-symbol=_start --memory-layout=tests/targets/bare_elf.layout "$tmp/unaligned-entry.o" \
        -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -Fq 'bare ELF entry must lie in aligned text: _start' "$tmp/error"
    test ! -e "$tmp/rejected"
fi
