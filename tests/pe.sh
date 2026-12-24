#!/bin/sh
set -eu

ccx=$1
. tests/runner.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
profile=x86-64-windows-llp64
clang=${CCX_TEST_CLANG:-$(command -v clang || true)}

sh tests/windows-artifacts.sh "$ccx" "$tmp" "$clang"

# Win64's optional register rules share the ABI but participate in the optimized cache key.
target="targets/$profile.target"
cp targets/x86-64-linux-lp64.target targets/kernel32.imports "$tmp/"
sed '/^opt\.register\.move /d' "$target" > "$tmp/preserved.target"
sed '/^abi\.call\.preserved /d' "$tmp/preserved.target" > "$tmp/legacy.target"
calls=tests/ir/x86_win64_call_registers.ir
"$ccx" --target="$profile" -O0 --emit=obj "$calls" -o "$tmp/stock-O0.obj"
"$ccx" --target-file="$tmp/legacy.target" -O0 --emit=obj "$calls" -o "$tmp/legacy-O0.obj"
cmp "$tmp/stock-O0.obj" "$tmp/legacy-O0.obj"
"$ccx" --target="$profile" -O1 --emit=obj "$calls" -o "$tmp/stock-O1.obj"
"$ccx" --target-file="$tmp/preserved.target" -O1 --emit=obj "$calls" -o "$tmp/preserved-O1.obj"
if cmp -s "$tmp/stock-O1.obj" "$tmp/preserved-O1.obj"; then
    echo 'Win64 stock target did not emit direct register copies' >&2
    exit 1
fi
manifest=tests/language/managed_heap_allocator.build
for opt in 0 1; do
    for configuration in legacy preserved stock; do
        description="$tmp/$configuration.target"
        if [ "$configuration" = stock ]; then description="$target"; fi
        "$ccx" build "$manifest" --target-file="$description" -O"$opt" -o "$tmp/$configuration-O$opt.exe"
        "$ccx" build "$manifest" --target-file="$description" -O"$opt" --cache-dir="$tmp/register-cache" \
            --stats="$tmp/$configuration-O$opt.stats" -o "$tmp/cached.exe"
        cmp "$tmp/$configuration-O$opt.exe" "$tmp/cached.exe"
        "$ccx" build "$manifest" --target-file="$description" -O"$opt" --cache-dir="$tmp/register-cache" \
            --stats="$tmp/warm.stats" -o "$tmp/warm.exe"
        cmp "$tmp/$configuration-O$opt.exe" "$tmp/warm.exe"
        grep -Fxq 'module tests.heap_allocator reused' "$tmp/warm.stats"
    done
done
cmp "$tmp/legacy-O0.exe" "$tmp/stock-O0.exe"
grep -Fxq 'module tests.heap_allocator reused' "$tmp/stock-O0.stats"
if grep -Fxq 'module tests.heap_allocator reused' "$tmp/preserved-O1.stats" ||
   grep -Fxq 'module tests.heap_allocator reused' "$tmp/stock-O1.stats"; then
    echo 'Win64 optimization profiles reused the same cached module' >&2
    exit 1
fi

"$ccx" --target="$profile" --emit=ir tests/interop/pe/pe.ccx -o "$tmp/imports.ir"
"$ccx" --emit=exe --import-library=tests/targets/user32.imports "$tmp/imports.ir" -o "$tmp/roundtrip.exe"
cmp "$tmp/imports.exe" "$tmp/roundtrip.exe"

reject()
{
    diagnostic=$1
    shift
    if "$ccx" --target="$profile" --emit=exe "$@" -o "$tmp/rejected.exe" 2>"$tmp/error"; then
        exit 1
    fi
    grep -Fq "$diagnostic" "$tmp/error"
    test ! -e "$tmp/rejected.exe"
}

printf 'module t.bad_main;\nint main(int count) { return count; }\n' > "$tmp/bad-main.ccx"
reject 'PE entry must be int main(void)' "$tmp/bad-main.ccx"
printf 'module t.undefined;\nextern "C" int absent(void);\nint main(void) { return absent(); }\n' > "$tmp/undefined.ccx"
reject 'undefined COFF symbol: absent' "$tmp/undefined.ccx"
"$ccx" --target="$profile" --emit=obj tests/interop/pe/pe.ccx -o "$tmp/imports.obj"
reject 'undefined COFF symbol: IsWindow' "$tmp/imports.obj"
"$ccx" --target="$profile" --emit=exe --import-library=tests/targets/user32.imports \
    "$tmp/imports.obj" -o "$tmp/imports_relinked.exe"
cmp "$tmp/imports.exe" "$tmp/imports_relinked.exe"
printf 'target targets/%s.target\nimport-library tests/targets/user32.imports\nmodule tests.pe tests/interop/pe/pe.ccx\nentry tests.pe\n' \
    "$profile" > "$tmp/imports.build"
"$ccx" build "$tmp/imports.build" -o "$tmp/imports_manifest.exe"
cmp "$tmp/imports.exe" "$tmp/imports_manifest.exe"
pdbutil=${CCX_PDBUTIL:-$(dirname "${clang:-clang}")/llvm-pdbutil}
if [ ! -x "$pdbutil" ]; then
    pdbutil=$(command -v llvm-pdbutil || true)
fi
if [ -z "$pdbutil" ]; then
    skip_check clang 'llvm-pdbutil unavailable for PDB symbol checks'
fi
"${PYTHON:-python3}" tests/pe_symbols.py "$ccx" "$tmp" "$pdbutil"
reject 'duplicate library import: ExitProcess' --import-library=targets/kernel32.imports "$tmp/imports.obj"
reject 'duplicate COFF symbol: main' "$tmp/imports.obj" "$tmp/imports.obj"
dd if="$tmp/imports.obj" of="$tmp/truncated.obj" bs=1 count=19 2>/dev/null
reject 'COFF object range exceeds input' "$tmp/truncated.obj"
# File header (20 bytes) followed by the .text section's relocation pointer at field 24.
reloc=$(od -An -tu4 -j 44 -N 4 "$tmp/imports.obj" | tr -d '[:space:]')
test "$reloc" -ge 20
cp "$tmp/imports.obj" "$tmp/past-end.obj"
printf '\377\377\377\377' | dd of="$tmp/past-end.obj" bs=1 seek="$reloc" conv=notrunc 2>/dev/null
reject 'COFF relocation exceeds section' --import-library=tests/targets/user32.imports "$tmp/past-end.obj"

if [ -n "$clang" ]; then
    printf 'const char *volatile text = "literal"; int main(void) { return *text; }\n' > "$tmp/string.c"
    "$clang" --target=x86_64-pc-windows-msvc -O2 -ffreestanding -c "$tmp/string.c" -o "$tmp/string.obj"
    reject 'COFF COMDAT section selection is unsupported: .rdata' "$tmp/string.obj"
fi

reader=${CCX_COFF_READOBJ:-$(dirname "${clang:-clang}")/llvm-readobj}
if [ ! -x "$reader" ]; then
    reader=$(command -v llvm-readobj || true)
fi
if [ -z "$reader" ]; then
    skip_check clang 'llvm-readobj unavailable for PE structural checks'
    exit 0
fi
"$reader" --file-headers --coff-imports --coff-basereloc --unwind "$tmp/imports.exe" > "$tmp/pe.txt"
grep -q 'Magic: 0x20B' "$tmp/pe.txt"
grep -q 'Name: KERNEL32.dll' "$tmp/pe.txt"
grep -q 'Name: USER32.dll' "$tmp/pe.txt"
grep -q 'Symbol: ExitProcess' "$tmp/pe.txt"
grep -q 'Symbol: RtlLookupFunctionEntry' "$tmp/pe.txt"
grep -q 'Type: DIR64' "$tmp/pe.txt"
grep -q 'SAVE_NONVOL reg=R12' "$tmp/pe.txt"
"$reader" --coff-imports "$tmp/modules.exe" > "$tmp/modules.txt"
grep -q 'Symbol: ExitProcess' "$tmp/modules.txt"
if grep -q 'Name: USER32.dll' "$tmp/modules.txt"; then exit 1; fi
if [ -n "$clang" ]; then
    "$reader" --coff-imports "$tmp/dllimport.exe" > "$tmp/dllimport.txt"
    grep -q 'Symbol: GetCurrentThreadId' "$tmp/dllimport.txt"
    "$reader" --file-headers --unwind "$tmp/mixed.exe" > "$tmp/mixed.txt"
    grep -q 'Magic: 0x20B' "$tmp/mixed.txt"
    grep -Eq 'ALLOC_LARGE size=1[2-9][0-9][0-9][0-9]' "$tmp/mixed.txt"
    "$reader" --unwind "$tmp/registers.obj" > "$tmp/register-unwind.txt"
    grep -q 'SAVE_NONVOL reg=R13' "$tmp/register-unwind.txt"
    grep -q 'SAVE_NONVOL reg=R14' "$tmp/register-unwind.txt"
    grep -q 'SAVE_NONVOL reg=R12' "$tmp/register-unwind.txt"
    "$reader" --coff-imports --unwind "$tmp/call-registers.exe" > "$tmp/register-image.txt"
    grep -q 'Symbol: RtlVirtualUnwind' "$tmp/register-image.txt"
    grep -q 'SAVE_NONVOL reg=R13' "$tmp/register-image.txt"
    grep -q 'SAVE_NONVOL reg=R14' "$tmp/register-image.txt"
fi
