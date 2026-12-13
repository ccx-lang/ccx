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
    "$ccx" --target="$profile" --emit=obj tests/interop/elf/elf_abi.ccx -o "$tmp/ccx.o"
    for opt in 0 2; do
        "$clang" --target="$arch-linux-gnu" -O"$opt" -g -fno-pic -fno-pie -fno-stack-protector \
            -ffunction-sections -fdata-sections "$@" -c tests/interop/elf/elf_reference.c -o "$tmp/reference.o"
        "$ccx" --input=obj --target="$profile" --emit=exe "$tmp/ccx.o" "$tmp/reference.o" -o "$tmp/mixed"
        run_elf "$tmp/mixed"
        "$ccx" --target="$profile" --emit=exe "$tmp/reference.o" "$tmp/ccx.o" -o "$tmp/reversed"
        run_elf "$tmp/reversed"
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
