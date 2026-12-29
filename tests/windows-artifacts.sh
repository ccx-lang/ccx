#!/bin/sh
set -eu

ccx=$1
out=$2
clang=${3:-}
target=x86-64-windows-llp64
mkdir -p "$out"

"$ccx" --target="$target" --emit=exe --import-library=tests/targets/user32.imports tests/interop/pe/pe.ccx -o "$out/imports.exe"
"$ccx" build tests/modules/build.ccx --target-file="targets/$target.target" -o "$out/modules.exe"
"$ccx" --target="$target" --emit=exe tests/language/boolean.ccx -o "$out/boolean.exe"
"$ccx" --target="$target" --emit=exe tests/language/nullptr.ccx -o "$out/nullptr.exe"
"$ccx" --target="$target" --emit=exe tests/language/empty_initializers.ccx -o "$out/empty_initializers.exe"
"$ccx" --target="$target" --emit=exe tests/language/static_assertions.ccx -o "$out/static_assertions.exe"
"$ccx" --target="$target" -O1 --emit=exe tests/language/unreachable.ccx -o "$out/unreachable.exe"
"$ccx" build tests/language/managed_heap_allocator.build --target-file="targets/$target.target" \
    -O1 -o "$out/managed-heap.exe"
for optimization in 0 1; do
    "$ccx" build tests/language/heap_parameters.build --target-file="targets/$target.target" \
        -O"$optimization" -o "$out/heap-parameters-O$optimization.exe"
done
if [ -n "$clang" ]; then
    "$clang" --target=x86_64-pc-windows-msvc -O1 -ffreestanding -fno-stack-protector \
        -c tests/interop/pe/pdb_probe.c -o "$out/pdb-probe.obj"
    "$ccx" --target="$target" --emit=obj tests/interop/pe/pdb_symbols.ccx -o "$out/pdb-symbols.obj"
    "$ccx" --target="$target" --emit=exe -g --import-library=tests/targets/pdb_probe_kernel32.imports \
        --import-library=tests/targets/dbghelp.imports "$out/pdb-symbols.obj" "$out/pdb-probe.obj" \
        -o "$out/pdb-symbols.exe"
    "$ccx" --target="$target" --emit=obj tests/interop/coff/coff_abi.ccx -o "$out/ccx.obj"
    "$ccx" --emit=obj tests/interop/coff/coff_bss.ir -o "$out/bss.obj"
    "$clang" --target=x86_64-pc-windows-msvc -ffreestanding -fno-stack-protector -g -gcodeview \
        -c tests/interop/coff/coff_reference.c -o "$out/reference.obj"
    "$ccx" --target="$target" --emit=exe "$out/ccx.obj" "$out/bss.obj" "$out/reference.obj" -o "$out/mixed.exe"
    "$clang" --target=x86_64-pc-windows-msvc -ffreestanding -fno-stack-protector \
        -c tests/interop/pe/pe_dllimport.c -o "$out/dllimport.obj"
    "$ccx" --target="$target" --emit=exe "$out/dllimport.obj" -o "$out/dllimport.exe"
    "$ccx" -O1 --target="$target" --emit=obj tests/ir/x86_win64_call_registers.ir \
        -o "$out/registers.obj"
    "$clang" --target=x86_64-pc-windows-msvc -c tests/interop/pe/win64_call_probe.S -o "$out/register-probe.obj"
    "$clang" --target=x86_64-pc-windows-msvc -ffreestanding -fno-stack-protector \
        -c tests/interop/pe/win64_call_unwind.c -o "$out/register-unwind.obj"
    "$ccx" --target="$target" --emit=exe --import-library=tests/targets/ntdll_unwind.imports \
        "$out/registers.obj" "$out/register-probe.obj" "$out/register-unwind.obj" -o "$out/call-registers.exe"
fi
