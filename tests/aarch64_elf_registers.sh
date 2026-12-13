# Shared ELF driver for the AArch64 leaf and call register tests.
. tests/runner.sh

run_aarch64_registers()
{
    ${linux_runner:+"$linux_runner"} "$1"
}

build_aarch64_elf_registers()
{
    compiler=$1
    ir_fixture=$2
    probe=$3
    directory=$4
    find_linux_runner aarch64 || exit 0
    clang=${CCX_TEST_CLANG:-$(command -v clang || true)}
    if [ -z "$clang" ]; then
        skip_check clang "no Clang for AArch64 ELF register tests"
        exit 0
    fi

    sed 's/^target .*/target aarch64-linux-lp64/' "$ir_fixture" > "$directory/registers.ir"
    sed -E -e 's/(^|[^[:alnum:]_])_([[:alpha:]])/\1\2/g' \
        -e 's/([[:alnum:]_]+)@PAGEOFF$/:lo12:\1/' -e 's/@PAGE$//' "$probe" > "$directory/elf-probe.s"
    sed 's/^#include <assert.h>$/#define assert(test) ((test) ? (void)0 : __builtin_trap())/' \
        "$directory/driver.c" > "$directory/elf-driver.c"
    "$clang" --target=aarch64-linux-gnu -c "$directory/elf-probe.s" -o "$directory/probe.o"
    "$clang" --target=aarch64-linux-gnu -O2 -ffreestanding -fno-pic -fno-stack-protector \
        -c "$directory/elf-driver.c" -o "$directory/driver.o"
    for opt in O0 O1; do
        "$compiler" --emit=obj "-$opt" "$directory/registers.ir" -o "$directory/registers-$opt.o"
        "$compiler" --target=aarch64-linux-lp64 --input=obj --emit=exe \
            "$directory/driver.o" "$directory/probe.o" "$directory/registers-$opt.o" -o "$directory/registers"
        run_aarch64_registers "$directory/registers"
    done
}
