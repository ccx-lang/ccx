#!/bin/sh
set -eu

ccx=$1
out=$2
clang=${3:-}
target=x86-64-windows-llp64
mkdir -p "$out"

"$ccx" --target="$target" --emit=exe --import-library=tests/targets/user32.imports tests/pe.ccx -o "$out/imports.exe"
"$ccx" build tests/modules/build.ccx --target-file="targets/$target.target" -o "$out/modules.exe"
if [ -n "$clang" ]; then
    "$ccx" --target="$target" --emit=obj tests/coff_abi.ccx -o "$out/ccx.obj"
    "$ccx" --emit=obj tests/coff_bss.ir -o "$out/bss.obj"
    "$clang" --target=x86_64-pc-windows-msvc -ffreestanding -fno-stack-protector -g -gcodeview \
        -c tests/coff_reference.c -o "$out/reference.obj"
    "$ccx" --target="$target" --emit=exe "$out/ccx.obj" "$out/bss.obj" "$out/reference.obj" -o "$out/mixed.exe"
    "$clang" --target=x86_64-pc-windows-msvc -ffreestanding -fno-stack-protector \
        -c tests/pe_dllimport.c -o "$out/dllimport.obj"
    "$ccx" --target="$target" --emit=exe "$out/dllimport.obj" -o "$out/dllimport.exe"
fi
