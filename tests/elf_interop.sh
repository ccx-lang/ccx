#!/bin/sh
set -eu

ccx=$1
clang=${CCX_TEST_CLANG:-}
if [ -z "$clang" ]; then
    clang=$(command -v clang || true)
    if [ -z "$clang" ] || ! "$clang" --print-targets | grep -q riscv64; then
        exit 0
    fi
fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

run_elf()
{
    runner=
    if [ "$1" != Linux ] || [ "$2" != "$4" ]; then
        runner=$3
        if [ -z "$runner" ]; then
            return
        fi
    fi
    status=0
    if [ -n "$runner" ]; then
        "$runner" "$5" || status=$?
    else
        "$5" || status=$?
    fi
    test "$status" -eq 42
}

host_os=$(uname -s)
host_arch=$(uname -m)
if [ "$host_arch" = arm64 ]; then host_arch=aarch64; fi
for arch in riscv64 aarch64 x86_64; do
    set --
    case "$arch" in
        riscv64)
            profile=riscv64-linux-lp64
            set -- -march=rv64im -mabi=lp64 -mno-relax -mcmodel=medany
            runner=${QEMU_RISCV64:-$(command -v qemu-riscv64 || true)}
            ;;
        aarch64)
            profile=aarch64-linux-lp64
            runner=${QEMU_AARCH64:-$(command -v qemu-aarch64 || true)}
            ;;
        x86_64)
            profile=x86-64-linux-lp64
            runner=${QEMU_X86_64:-$(command -v qemu-x86_64 || true)}
            ;;
    esac
    "$ccx" --target="$profile" --emit=obj tests/elf_abi.c -o "$tmp/ccx.o"
    for opt in 0 2; do
        "$clang" --target="$arch-linux-gnu" -O"$opt" -g -fno-pic -fno-pie -fno-stack-protector \
            -ffunction-sections -fdata-sections "$@" -c tests/elf_reference.c -o "$tmp/reference.o"
        "$ccx" --target="$profile" --emit=exe "$tmp/ccx.o" "$tmp/reference.o" -o "$tmp/mixed"
        run_elf "$host_os" "$arch" "$runner" "$host_arch" "$tmp/mixed"
        "$ccx" --target="$profile" --emit=exe "$tmp/reference.o" "$tmp/ccx.o" -o "$tmp/reversed"
        run_elf "$host_os" "$arch" "$runner" "$host_arch" "$tmp/reversed"
    done

    printf 'int main(int argc, char **argv) { return argc == 1 && argv[0] ? 42 : 1; }\n' > "$tmp/main.c"
    "$clang" --target="$arch-linux-gnu" -O2 -fno-pic -fno-pie "$@" -c "$tmp/main.c" -o "$tmp/main.o"
    "$ccx" --target="$profile" --emit=exe "$tmp/main.o" -o "$tmp/standalone"
    run_elf "$host_os" "$arch" "$runner" "$host_arch" "$tmp/standalone"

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
