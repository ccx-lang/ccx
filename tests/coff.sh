#!/bin/sh
set -eu

ccx=$1
. tests/runner.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
profile=x86-64-windows-llp64
target="targets/$profile.target"

"$ccx" target check "$target"
"$ccx" --target="$profile" --emit=obj tests/interop/coff/coff_abi.ccx -o "$tmp/ccx.obj"
"$ccx" --emit=obj tests/interop/coff/coff_bss.ir -o "$tmp/bss.obj"
"$ccx" --target="$profile" --emit=ir tests/interop/coff/coff_abi.ccx -o "$tmp/ccx.ir"
"$ccx" --emit=obj "$tmp/ccx.ir" -o "$tmp/ccx-from-ir.obj"
cmp "$tmp/ccx.obj" "$tmp/ccx-from-ir.obj"
"$ccx" build tests/modules/build.ccx --target-file="$target" --emit=obj -o "$tmp/modules.obj"
for input in tests/interop/coff/coff_abi.ccx "$tmp/ccx.obj"; do
    if "$ccx" --target="$profile" --emit=exe "$input" -o "$tmp/rejected.exe" 2>"$tmp/error"; then
        exit 1
    fi
    grep -q 'missing COFF main function' "$tmp/error"
    test ! -e "$tmp/rejected.exe"
done

clang=${CCX_TEST_CLANG:-$(command -v clang || true)}
if [ -z "$clang" ]; then
    skip_check clang 'Clang unavailable for Win64 object interoperability'
    exit 0
fi
reader=${CCX_COFF_READOBJ:-$(dirname "$clang")/llvm-readobj}
if [ ! -x "$reader" ]; then
    reader=$(command -v llvm-readobj || true)
fi
if [ -z "$reader" ]; then
    skip_check clang 'llvm-readobj unavailable for COFF structural checks'
    exit 0
fi
"$reader" --file-headers --sections --symbols --relocations --unwind "$tmp/ccx.obj" > "$tmp/object.txt"
grep -q 'Format: COFF-x86-64' "$tmp/object.txt"
grep -q 'IMAGE_REL_AMD64_REL32 reference_pair' "$tmp/object.txt"
grep -q 'IMAGE_REL_AMD64_ADDR64 reference_data' "$tmp/object.txt"
grep -q 'IMAGE_REL_AMD64_ADDR32NB ccx_calls_reference' "$tmp/object.txt"
grep -A2 'Name: ccx_initialized$' "$tmp/object.txt" | grep -q 'Section: .data'
"$reader" --symbols "$tmp/bss.obj" > "$tmp/bss.txt"
grep -A5 'Name: ccx_uninitialized$' "$tmp/bss.txt" | grep -q 'Section: .bss'
grep -A5 'Name: ccx_uninitialized$' "$tmp/bss.txt" | grep -q 'StorageClass: External'
grep -q 'SAVE_NONVOL reg=R12' "$tmp/object.txt"
grep -Eq 'ALLOC_LARGE size=1[2-9][0-9][0-9][0-9]' "$tmp/object.txt"
if grep -q 'Name: unused_reference' "$tmp/object.txt"; then
    exit 1
fi
"$reader" --file-headers --symbols "$tmp/modules.obj" > "$tmp/modules.txt"
grep -q 'Format: COFF-x86-64' "$tmp/modules.txt"
grep -q 'Name: main' "$tmp/modules.txt"

"$clang" --target=x86_64-pc-windows-msvc -ffreestanding -fno-stack-protector \
    -c tests/interop/coff/coff_reference.c -o "$tmp/reference.obj"
if [ -n "${LLD_LINK:-}" ]; then
    "$LLD_LINK" /entry:main /subsystem:console /nodefaultlib "/out:$tmp/mixed.exe" \
        "$tmp/ccx.obj" "$tmp/bss.obj" "$tmp/reference.obj"
    "$reader" --file-headers --unwind "$tmp/mixed.exe" > "$tmp/linked.txt"
    grep -q 'Magic: 0x20B' "$tmp/linked.txt"
    grep -q 'SAVE_NONVOL reg=R12' "$tmp/linked.txt"
fi

# Execute the same integer ABI on an ELF x86-64 host. Clang's ms_abi functions use
# the Windows argument and return rules, while its ordinary main uses the Linux startup ABI.
sed -e 's/^coff 0x8664;/elf 62 0;/; s/^reloc.addr relative 4;/reloc.addr relative 2;/; /^imports\.from /d; /^dll /d' \
    -e '/^abi\.call\.preserved /d; /^opt\.register\.move /d' \
    "$target" > "$tmp/abi.target"
cp targets/x86-64-linux-lp64.target "$tmp/"
cp targets/x86-64-linux-lp64.target.reloc "$tmp/abi.target.reloc"
"$ccx" --target-file="$tmp/abi.target" --emit=obj tests/interop/coff/coff_abi.ccx -o "$tmp/ccx.o"
"$ccx" --target-file="$tmp/abi.target" --emit=obj tests/interop/coff/coff_bss.ir -o "$tmp/bss.o"
if find_linux_runner x86_64; then
    for opt in 0 2; do
        "$clang" --target=x86_64-linux-gnu -O"$opt" -ffreestanding -fno-pic -fno-pie -fno-stack-protector \
            -c tests/interop/coff/coff_reference.c -o "$tmp/reference.o"
        "$ccx" --target-file="$tmp/abi.target" --emit=exe "$tmp/ccx.o" "$tmp/bss.o" "$tmp/reference.o" -o "$tmp/abi"
        status=0
        if [ -n "$linux_runner" ]; then
            "$linux_runner" "$tmp/abi" || status=$?
        else
            "$tmp/abi" || status=$?
        fi
        test "$status" -eq 42
    done
fi
