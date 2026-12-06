#!/bin/sh
set -eu

ccx=$1
mode=${2:---run}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
output=${3:-$tmp}
mkdir -p "$output"

core() {
    "$ccx" --emit=exe --wasm-export=sum=sum --wasm-export=wide=wide --wasm-export=truncate_pointer=truncate_pointer \
        --wasm-export=widen_pointer=widen_pointer --wasm-export=offsets=offsets "$@"
}
core --target=wasm32-none tests/wasm/core.c -o "$output/core.wasm"
core --target=wasm32-none -O1 tests/wasm/core.c -o "$output/optimized.wasm"
"$ccx" --target=wasm32-none --emit=ir tests/wasm/core.c -o "$tmp/core.ir"
core "$tmp/core.ir" -o "$output/roundtrip.wasm"
cmp "$output/core.wasm" "$output/roundtrip.wasm"
"$ccx" --emit=exe --wasm-export=exchange=exchange --wasm-export=wide_condition=wide_condition \
    --wasm-export=trap=trap tests/wasm/flow.ir -o "$output/flow.wasm"
"$ccx" build tests/wasm/module.build -o "$output/module.wasm"
"$ccx" build tests/wasm/module.build -o "$tmp/repeated.wasm"
cmp "$output/module.wasm" "$tmp/repeated.wasm"
"$ccx" --emit=exe --wasm-export=compute=app.math::compute --wasm-export=alias=app.math::compute \
    tests/wasm/encoding.ir -o "$output/encoding.wasm"

"$ccx" --target=wasm32-none --emit=ir tests/wasm/layout.c -o "$tmp/layout.ir"
grep -Fq 'global @marker data 4, 4 = {120, 86, 52, 18};' "$tmp/layout.ir"
grep -Fq 'global @record data 24, 8 = {1, 0, 0, 0, 0, 0, 0, 0, 254, 255, 255, 255, 0, 0, 0, 0, 253, 255, 255, 255, 255, 255, 255, 255};' "$tmp/layout.ir"
grep -Fq 'reloc @record, 4, @marker;' "$tmp/layout.ir"
grep -Fq 'reloc @first, 0, @marker;' "$tmp/layout.ir"
"$ccx" --emit=ir "$tmp/layout.ir" -o "$tmp/layout-roundtrip.ir"
cmp "$tmp/layout.ir" "$tmp/layout-roundtrip.ir"

reject() {
    diagnostic=$1
    shift
    if "$ccx" "$@" -o "$tmp/rejected" 2>"$tmp/error"; then
        printf 'unexpected success: %s\n' "$*" >&2
        exit 1
    fi
    if ! grep -Fq "$diagnostic" "$tmp/error"; then
        cat "$tmp/error" >&2
        exit 1
    fi
    test ! -e "$tmp/rejected"
}
reject 'WebAssembly requires at least one explicit export' --target=wasm32-none --emit=exe tests/wasm/core.c
reject 'missing WebAssembly export definition: nonexistent' --target=wasm32-none --emit=exe --wasm-export=missing=nonexistent tests/wasm/core.c
reject 'duplicate WebAssembly export: sum' --target=wasm32-none --emit=exe --wasm-export=sum=sum --wasm-export=sum=wide tests/wasm/core.c
reject 'WebAssembly target supports executable and IR output' --target=wasm32-none --emit=obj tests/wasm/core.c
reject 'WebAssembly global storage requires linear memory' --target=wasm32-none --emit=exe --wasm-export=marker=marker tests/wasm/layout.c
printf 'extern int missing(int x); int caller(int x) { return missing(x); }\n' > "$tmp/missing.c"
reject 'unsupported WebAssembly lowering: wasm32-none/caller: missing' --target=wasm32-none --emit=exe --wasm-export=caller=caller "$tmp/missing.c"
printf 'int load(int *p) { return *p; }\n' > "$tmp/load.c"
reject 'linear memory, addresses and indirect calls require further lowering' --target=wasm32-none --emit=exe --wasm-export=load=load "$tmp/load.c"
sed 's/^layout .*/layout 264200/' "$tmp/core.ir" > "$tmp/wrong-layout.ir"
reject 'IR data layout does not match target' --emit=exe --wasm-export=sum=sum "$tmp/wrong-layout.ir"

if [ "$mode" = '--compile-only' ]; then
    exit 0
fi
validator=${CCX_WASM_VALIDATOR:-$(command -v wasm-tools || command -v wasm-validate)}
runner=${CCX_WASM_NODE:-node}
version=$("$validator" --version)
printf '%s\n' "$version"
"$runner" --version
"${CCX_TEST_CLANG:-clang}" --target=wasm32-unknown-unknown -ffreestanding -fsyntax-only tests/wasm/layout.c
for name in core optimized roundtrip flow module encoding; do
    case "$version" in
        wasm-tools*) "$validator" validate --features=mvp "$output/$name.wasm" ;;
        *) "$validator" "$output/$name.wasm" ;;
    esac
done
"$runner" tests/wasm/run.js "$output/core.wasm" "$output/optimized.wasm" "$output/roundtrip.wasm" \
    "$output/flow.wasm" "$output/module.wasm" "$output/encoding.wasm"
