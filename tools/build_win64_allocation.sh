#!/bin/sh
# Cross-build the same Win64 programs with each register-allocation profile.
set -eu

if [ "$#" -ne 2 ]; then
    echo "usage: $0 CCX OUTPUT_DIRECTORY" >&2
    exit 2
fi

compiler=$1
output=$2
clang=${CCX_TEST_CLANG:-clang}
size=${CCX_LLVM_SIZE:-llvm-size}
readobj=${CCX_LLVM_READOBJ:-llvm-readobj}
mingw=${CCX_MINGW_CC:-x86_64-w64-mingw32-gcc}
target=x86-64-windows-llp64
desc=targets/$target.target
fixture=tests/ir/x86_win64_call_registers.ir
unwind=tests/interop/pe/win64_call_unwind.c

if ! git diff --quiet; then
    echo "cross-build inputs differ from the recorded Git index" >&2
    exit 2
fi
mkdir -p "$output"
git rev-parse --verify HEAD > "$output/commit"
git write-tree > "$output/source.tree"
sha256sum "$compiler" | cut -d ' ' -f 1 > "$output/compiler.sha256"
{
    "$clang" --version
    "$mingw" --version
} > "$output/toolchain.txt"
"$mingw" -Werror -Wall -Wextra -ffreestanding -O2 -c benchmarks/integer_windows.c -o "$output/benchmark-host.obj"
"$clang" --target=x86_64-pc-windows-msvc -c tests/interop/pe/win64_call_probe.S -o "$output/register-probe.obj"
"$clang" --target=x86_64-pc-windows-msvc -ffreestanding -fno-stack-protector -DWIN64_UNALLOCATED \
    -c "$unwind" -o "$output/unwind-default.obj"
"$clang" --target=x86_64-pc-windows-msvc -ffreestanding -fno-stack-protector \
    -c "$unwind" -o "$output/unwind-allocated.obj"

for profile in default preserved move; do
    path="$output/$profile"
    mkdir -p "$path/targets"
    cp targets/x86-64-linux-lp64.target targets/kernel32.imports "$path/targets/"
    description="$path/$desc"
    sed -e '/^abi\.call\.preserved /d' -e '/^opt\.register\.move /d' "$desc" > "$description"
    unwind_object="$output/unwind-default.obj"
    if [ "$profile" != default ]; then
        printf 'abi.call.preserved 13 14;\n' >> "$description"
        unwind_object="$output/unwind-allocated.obj"
    fi
    if [ "$profile" = move ]; then
        printf 'opt.register.move { rule register.move mov ($0, $1); }\n' >> "$description"
    fi
    "$compiler" --target-file="$description" -O0 --emit=obj "$fixture" -o "$path/calls-O0.obj"
    "$compiler" --target-file="$description" -O0 --emit=obj benchmarks/integer.ccx -o "$path/bench-O0.obj"
    cmp "$output/default/calls-O0.obj" "$path/calls-O0.obj"
    cmp "$output/default/bench-O0.obj" "$path/bench-O0.obj"
    if [ "$profile" = default ]; then
        "$mingw" -static -Wl,--no-insert-timestamp "$path/bench-O0.obj" "$output/benchmark-host.obj" \
            -o "$path/bench-O0.exe"
    fi
    "$compiler" --target-file="$description" -O1 --emit=obj "$fixture" -o "$path/calls.obj"
    "$compiler" --target-file="$description" -O1 --emit=obj benchmarks/integer.ccx -o "$path/bench.obj"
    if [ "$profile" != default ] && cmp -s "$output/default/bench.obj" "$path/bench.obj"; then
        echo "$profile produced the default -O1 object" >&2
        exit 1
    fi
    if [ "$profile" = move ] && cmp -s "$output/preserved/bench.obj" "$path/bench.obj"; then
        echo "the direct move rule did not change the -O1 object" >&2
        exit 1
    fi
    "$mingw" -static -Wl,--no-insert-timestamp "$path/bench.obj" "$output/benchmark-host.obj" -o "$path/bench.exe"
    "$compiler" --target-file="$description" --emit=exe --import-library=tests/targets/ntdll_unwind.imports \
        "$path/calls.obj" "$output/register-probe.obj" "$unwind_object" -o "$path/probe.exe"
    if [ "$profile" != default ]; then
        "$compiler" --target-file="$description" --emit=exe --import-library=tests/targets/ntdll_unwind.imports \
            "$output/default/calls.obj" "$output/register-probe.obj" "$output/unwind-default.obj" \
            -o "$path/mixed-from-default.exe"
        "$compiler" --target-file="$output/default/$desc" --emit=exe --import-library=tests/targets/ntdll_unwind.imports \
            "$path/calls.obj" "$output/register-probe.obj" "$unwind_object" -o "$path/mixed-to-default.exe"
    fi
    "$size" -A "$path/calls.obj" "$path/bench.obj" "$path/bench.exe" > "$path/size.txt"
    "$readobj" --unwind --coff-imports "$path/probe.exe" > "$path/unwind.txt"
    cat "$path/size.txt"
done
