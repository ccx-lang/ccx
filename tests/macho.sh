#!/bin/sh
set -eu

ccx=$1
profile=aarch64-macos-lp64
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

"$ccx" --target="$profile" --emit=obj tests/data_relocations.c -o "$tmp/data.o"
"$ccx" --target="$profile" --emit=ir tests/data_relocations.c -o "$tmp/data.ir"
"$ccx" --emit=obj "$tmp/data.ir" -o "$tmp/data_from_ir.o"
cmp "$tmp/data.o" "$tmp/data_from_ir.o"
test "$(od -An -N4 -tx1 "$tmp/data.o" | tr -d ' \n')" = cffaedfe

cat > "$tmp/defs.c" <<'SOURCE'
int counter = 40;
int increment(int value) { return value + 2; }
SOURCE
"$ccx" --target="$profile" --emit=obj "$tmp/defs.c" -o "$tmp/defs.o"
"$ccx" --target="$profile" --emit=obj tests/macho_abi.c -o "$tmp/abi.o"
"$ccx" --target="$profile" --emit=ir tests/macho_abi.c -o "$tmp/abi.ir"
"$ccx" --emit=obj "$tmp/abi.ir" -o "$tmp/abi_from_ir.o"
cmp "$tmp/abi.o" "$tmp/abi_from_ir.o"

"$ccx" build tests/modules/build.ccx --target-file="targets/$profile.target" --emit=obj -o "$tmp/modules.o"
test "$(od -An -N4 -tx1 "$tmp/modules.o" | tr -d ' \n')" = cffaedfe

if "$ccx" --target=aarch64-linux-lp64 --emit=exe "$tmp/data.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'expected a ccx ELF64 object for target: aarch64-linux-lp64' "$tmp/error"
test ! -e "$tmp/rejected"

if [ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ]; then
    sdk=$(xcrun --show-sdk-path)
    sdk_version=$(xcrun --show-sdk-version)
    xcrun clang -arch arm64 -mmacosx-version-min=11.0 -c tests/macho_reference.c -o "$tmp/reference.o"
    xcrun ld -arch arm64 -platform_version macos 11.0 "$sdk_version" -syslibroot "$sdk" \
        -lSystem -o "$tmp/data" "$tmp/data.o" "$tmp/defs.o"
    xcrun ld -arch arm64 -platform_version macos 11.0 "$sdk_version" -syslibroot "$sdk" \
        -lSystem -o "$tmp/abi" "$tmp/abi.o" "$tmp/reference.o"
    xcrun ld -arch arm64 -platform_version macos 11.0 "$sdk_version" -syslibroot "$sdk" \
        -lSystem -o "$tmp/modules" "$tmp/modules.o"
    for fixture in data abi modules; do
        result=0
        "$tmp/$fixture" || result=$?
        test "$result" -eq 42
    done
fi
