#!/bin/sh
set -eu

ccx=$1
profile=${2:-aarch64-macos-lp64}
case "$profile" in
    aarch64-macos-lp64) arch=arm64; linux=aarch64-linux-lp64; cpu=0c000001 ;;
    x86-64-macos-lp64) arch=x86_64; linux=x86-64-linux-lp64; cpu=07000001 ;;
    *) exit 1 ;;
esac
. tests/runner.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

"$ccx" --target="$profile" --emit=obj tests/language/data_relocations.ccx -o "$tmp/data.o"
"$ccx" --target="$profile" --emit=ir tests/language/data_relocations.ccx -o "$tmp/data.ir"
"$ccx" --emit=obj "$tmp/data.ir" -o "$tmp/data_from_ir.o"
cmp "$tmp/data.o" "$tmp/data_from_ir.o"
test "$(od -An -N8 -tx1 "$tmp/data.o" | tr -d ' \n')" = "cffaedfe$cpu"

cat > "$tmp/defs.ccx" <<'SOURCE'
module t.defs;
extern "C" int counter = 40;
extern "C" int increment(int value) { return value + 2; }
SOURCE
"$ccx" --target="$profile" --emit=obj "$tmp/defs.ccx" -o "$tmp/defs.o"
"$ccx" --target="$profile" --emit=obj tests/interop/macho/macho_abi.ccx -o "$tmp/abi.o"
"$ccx" --target="$profile" --emit=ir tests/interop/macho/macho_abi.ccx -o "$tmp/abi.ir"
"$ccx" --emit=obj "$tmp/abi.ir" -o "$tmp/abi_from_ir.o"
cmp "$tmp/abi.o" "$tmp/abi_from_ir.o"

"$ccx" build tests/modules/build.ccx --target-file="targets/$profile.target" --emit=obj -o "$tmp/modules.o"
test "$(od -An -N4 -tx1 "$tmp/modules.o" | tr -d ' \n')" = cffaedfe
"$ccx" build tests/modules/build.ccx --target-file="targets/$profile.target" \
    --cache-dir="$tmp/cache" -o "$tmp/module_native"
"$ccx" build tests/modules/build.ccx --target-file="targets/$profile.target" \
    --cache-dir="$tmp/cache" --stats="$tmp/stats" -o "$tmp/module_warm"
cmp "$tmp/module_native" "$tmp/module_warm"
grep -q '^reused [1-9]' "$tmp/stats"
"$ccx" build tests/modules/build.ccx --cache-dir="$tmp/cache" --stats="$tmp/stats" -o "$tmp/module_elf"
test "$(od -An -N4 -tx1 "$tmp/module_elf" | tr -d ' \n')" = 7f454c46
grep -q '^reused 0$' "$tmp/stats"
cp "targets/$profile.target" "targets/$linux.target" "$tmp/"
cp targets/libsystem.imports "$tmp/"
sed 's@/usr/lib/libSystem.B.dylib@/usr/lib/alternate.dylib@' targets/libsystem.imports > "$tmp/libsystem.imports"
"$ccx" build tests/modules/build.ccx --target-file="$tmp/$profile.target" \
    --cache-dir="$tmp/cache" --stats="$tmp/stats" -o "$tmp/module_new_library"
grep -q '^reused [1-9]' "$tmp/stats"
if cmp -s "$tmp/module_native" "$tmp/module_new_library"; then exit 1; fi
"$ccx" build tests/modules/build.ccx --target-file="$tmp/$profile.target" -o "$tmp/module_new_library_cold"
cmp "$tmp/module_new_library" "$tmp/module_new_library_cold"
if "$ccx" --target-file="$tmp/$profile.target" --emit=exe --coverage-map="$tmp/map" \
    tests/language/compile.ccx -o "$tmp/rejected" 2>"$tmp/error"; then exit 1; fi
grep -q 'Mach-O coverage requires libSystem imports' "$tmp/error"
cp targets/libsystem.imports "$tmp/libsystem.imports"
{ printf '# Imported rules cache invalidation probe.\n'; cat "targets/$linux.target"; } > "$tmp/$linux.target"
"$ccx" build tests/modules/build.ccx --target-file="$tmp/$profile.target" \
    --cache-dir="$tmp/cache" --stats="$tmp/stats" -o "$tmp/module_with_changed_rules"
grep -q '^reused 0$' "$tmp/stats"
cmp "$tmp/module_native" "$tmp/module_with_changed_rules"
cp "targets/$linux.target" "$tmp/$linux.target"

"$ccx" --target="$profile" --emit=exe "$tmp/data.o" "$tmp/defs.o" -o "$tmp/data_native"
"$ccx" --target="$profile" --emit=exe tests/language/compile.ccx -o "$tmp/compile_native"
"$ccx" --target="$profile" --emit=ir tests/language/compile.ccx -o "$tmp/compile.ir"
"$ccx" --emit=exe "$tmp/compile.ir" -o "$tmp/compile_from_ir"
cmp "$tmp/compile_native" "$tmp/compile_from_ir"
test "$(od -An -j12 -N4 -tx1 "$tmp/compile_native" | tr -d ' \n')" = 02000000

cat > "$tmp/imports.ccx" <<'SOURCE'
module t.imports;
extern "C" long write(int fd, const void *bytes, unsigned long size);
static long (*output)(int, const void *, unsigned long) = write;
static char state[65536];
int main(void)
{
    long (*output_again)(int, const void *, unsigned long) = write;
    return output == output_again && output(1, "Mach-O\n", 7) == 7 && state[65535] == 0 ? 42 : 1;
}
SOURCE
"$ccx" --target="$profile" --emit=exe "$tmp/imports.ccx" -o "$tmp/imports"
"$ccx" --target="$profile" --emit=obj "$tmp/imports.ccx" -o "$tmp/imports.o"
sed '/^symbol write;$/d' targets/libsystem.imports > "$tmp/libsystem.imports"
if "$ccx" --target-file="$tmp/$profile.target" --emit=exe "$tmp/imports.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'undefined Mach-O symbol: write' "$tmp/error"
test ! -e "$tmp/rejected"
cp targets/libsystem.imports "$tmp/libsystem.imports"
awk 'FNR == NR { if ($1 == "symbol") names[++n] = $2; next }
    /^imports\.from / { for (i = 1; i <= n; ++i) print "libsystem " names[i]; next }
    { print }' targets/libsystem.imports "targets/$profile.target" > "$tmp/legacy.target"
"$ccx" --target-file="$tmp/legacy.target" --emit=exe "$tmp/imports.o" -o "$tmp/imports_legacy"
cmp "$tmp/imports" "$tmp/imports_legacy"
if "$ccx" --target-file="$tmp/$profile.target" --emit=obj "$tmp/imports.ccx" -o "$tmp/libsystem.imports" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'output path matches input' "$tmp/error"
cmp targets/libsystem.imports "$tmp/libsystem.imports"

cat > "$tmp/addends.ccx" <<'SOURCE'
module t.addends;
extern "C" int values[4];
static int *left = values + 1;
static int *const right = &values[3] - 1;
int main(void) { return *left + *right; }
SOURCE
printf 'module t.values;\nextern "C" int values[4] = {0, 19, 23, 0};\n' > "$tmp/values.ccx"
"$ccx" --target="$profile" --emit=obj "$tmp/addends.ccx" -o "$tmp/addends.o"
"$ccx" --target="$profile" --emit=ir "$tmp/addends.ccx" -o "$tmp/addends.ir"
"$ccx" --emit=obj "$tmp/addends.ir" -o "$tmp/addends_from_ir.o"
cmp "$tmp/addends.o" "$tmp/addends_from_ir.o"
"$ccx" --target="$profile" --emit=obj "$tmp/values.ccx" -o "$tmp/values.o"
"$ccx" --target="$profile" --emit=exe "$tmp/addends.o" "$tmp/values.o" -o "$tmp/addends"

if "$ccx" --target="$profile" --emit=exe "$tmp/data.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'undefined Mach-O symbol: increment' "$tmp/error"
if "$ccx" --target="$profile" --emit=exe "$tmp/data.o" "$tmp/defs.o" "$tmp/defs.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'duplicate Mach-O definition' "$tmp/error"
cp "targets/$linux.target" "$tmp/"
sed 's/char signed/char unsigned/' "targets/$profile.target" > "$tmp/other.target"
"$ccx" --target-file="$tmp/other.target" --emit=obj "$tmp/defs.ccx" -o "$tmp/other.o"
if "$ccx" --target="$profile" --emit=exe "$tmp/data.o" "$tmp/other.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'Mach-O object target profile does not match' "$tmp/error"
cp "$tmp/data.o" "$tmp/bad_relocation.o"
relocation=$(od -An -j160 -N4 -tu4 "$tmp/bad_relocation.o" | tr -d ' \n')
printf '\000' | dd of="$tmp/bad_relocation.o" bs=1 seek="$((relocation + 7))" conv=notrunc 2>/dev/null
if "$ccx" --target="$profile" --emit=exe "$tmp/bad_relocation.o" "$tmp/defs.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'unsupported Mach-O text relocation' "$tmp/error"
test ! -e "$tmp/rejected"
"$ccx" --target="$linux" --emit=obj "$tmp/defs.ccx" -o "$tmp/elf_defs.o"
if "$ccx" --target="$profile" --emit=exe "$tmp/elf_defs.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'expected a Mach-O object for target' "$tmp/error"

if "$ccx" --target="$linux" --emit=exe "$tmp/data.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "expected an ELF64 object for target: $linux" "$tmp/error"
test ! -e "$tmp/rejected"

external_clang=${CCX_MACHO_CLANG:-}
if [ -z "$external_clang" ]; then
    if [ "$(uname -s)" = Darwin ]; then
        external_clang=$(xcrun --find clang)
    else
        external_clang=$(command -v clang || true)
    fi
fi
if [ -z "$external_clang" ]; then
    skip_check clang "no Clang for external Mach-O objects; set CCX_MACHO_CLANG"
else
    # Darwin Clang guards coerced aggregate temporaries; the built-in linker imports no stack guard.
    "$external_clang" -target "$arch"-apple-macos11.0 -O0 -fno-stack-protector -c tests/interop/macho/macho_reference.c \
        -o "$tmp/reference.o"
    "$ccx" --target="$profile" --emit=exe "$tmp/abi.o" "$tmp/reference.o" -o "$tmp/abi_native"
    "$external_clang" -target "$arch"-apple-macos11.0 -O2 -fno-stack-protector -c tests/interop/macho/macho_reference.c \
        -o "$tmp/optimized.o"
    "$ccx" --target="$profile" --emit=exe "$tmp/abi.o" "$tmp/optimized.o" -o "$tmp/abi_optimized"
    if [ "$arch" = arm64 ]; then
        "$ccx" --target="$profile" --emit=obj -O1 tests/interop/macho/macho_abi.ccx -o "$tmp/abi-O1.o"
        "$ccx" --target="$profile" --emit=exe "$tmp/abi-O1.o" "$tmp/optimized.o" -o "$tmp/abi_both_optimized"
    else
        sed -e '/^abi\.call\.preserved /d' -e '/^opt\.register\.move /d' \
            "targets/$profile.target" > "$tmp/call-base.target"
        cp "$tmp/call-base.target" "$tmp/call-allocated.target"
        printf 'abi.call.preserved 13 14;\n' >> "$tmp/call-allocated.target"
        cp "$tmp/call-allocated.target" "$tmp/call-local.target"
        printf 'opt.register.move { rule register.move mov ($0, $1); }\n' >> "$tmp/call-local.target"
        sed "s/^target x86-64-linux-lp64\$/target $profile/" tests/ir/x86_sysv_call_registers.ir > "$tmp/call.ir"
        "$external_clang" -target "$arch"-apple-macos11.0 -c tests/interop/x86_sysv_call_probe.S -o "$tmp/call-probe.o"
        for opt in O0 O1; do
            "$ccx" "-$opt" --target-file="$tmp/call-base.target" --emit=obj "$tmp/call.ir" -o "$tmp/call-base-$opt.o"
            "$ccx" "-$opt" --target-file="$tmp/call-allocated.target" --emit=obj "$tmp/call.ir" -o "$tmp/call-$opt.o"
            "$ccx" --target="$profile" --emit=exe "$tmp/call-probe.o" "$tmp/call-$opt.o" -o "$tmp/call-$opt"
            "$ccx" "-$opt" --target-file="$tmp/call-local.target" --emit=obj "$tmp/call.ir" -o "$tmp/local-$opt.o"
        done
        cmp "$tmp/call-base-O0.o" "$tmp/call-O0.o"
        cmp "$tmp/call-O0.o" "$tmp/local-O0.o"
        if cmp -s "$tmp/call-base-O1.o" "$tmp/call-O1.o"; then exit 1; fi
        if cmp -s "$tmp/call-O1.o" "$tmp/local-O1.o"; then exit 1; fi
        "$ccx" -O1 --target="$profile" --emit=obj "$tmp/call.ir" -o "$tmp/call-stock-O1.o"
        cmp "$tmp/local-O1.o" "$tmp/call-stock-O1.o"
        "$ccx" --target="$profile" --emit=exe "$tmp/call-probe.o" "$tmp/local-O1.o" -o "$tmp/call-local"
        "$ccx" --target="$profile" --emit=exe "$tmp/call-probe.o" "$tmp/call-base-O1.o" -o "$tmp/call-from-old"
        "$ccx" --target-file="$tmp/call-base.target" --emit=exe "$tmp/call-probe.o" "$tmp/call-stock-O1.o" \
            -o "$tmp/call-to-old"
        for configuration in call-base call-allocated call-local; do
            "$ccx" build tests/modules/build.ccx -O1 --target-file="$tmp/$configuration.target" \
                -o "$tmp/$configuration-cold"
            "$ccx" build tests/modules/build.ccx -O1 --target-file="$tmp/$configuration.target" \
                --cache-dir="$tmp/allocation-cache" --stats="$tmp/stats" -o "$tmp/$configuration-first"
            grep -q '^reused 0$' "$tmp/stats"
            cmp "$tmp/$configuration-cold" "$tmp/$configuration-first"
        done
        if cmp -s "$tmp/call-base-cold" "$tmp/call-allocated-cold"; then exit 1; fi
        if cmp -s "$tmp/call-allocated-cold" "$tmp/call-local-cold"; then exit 1; fi
        for configuration in call-base call-allocated call-local; do
            "$ccx" build tests/modules/build.ccx -O1 --target-file="$tmp/$configuration.target" \
                --cache-dir="$tmp/allocation-cache" --stats="$tmp/stats" -o "$tmp/$configuration-warm"
            grep -q '^reused [1-9]' "$tmp/stats"
            cmp "$tmp/$configuration-cold" "$tmp/$configuration-warm"
        done
        "$ccx" build tests/modules/build.ccx -O1 --target-file="$tmp/$profile.target" \
            --cache-dir="$tmp/allocation-cache" --stats="$tmp/stats" -o "$tmp/call-stock-warm"
        grep -q '^reused [1-9]' "$tmp/stats"
        cmp "$tmp/call-local-cold" "$tmp/call-stock-warm"
        "$ccx" -O1 --target-file="$tmp/call-allocated.target" --emit=obj tests/interop/macho/macho_abi.ccx \
            -o "$tmp/abi-allocated.o"
        "$ccx" --target="$profile" --emit=exe "$tmp/abi-allocated.o" "$tmp/reference.o" -o "$tmp/abi-allocated-reference"
        "$ccx" --target="$profile" --emit=exe "$tmp/abi-allocated.o" "$tmp/optimized.o" -o "$tmp/abi-allocated-optimized"
    fi
    cat > "$tmp/external.c" <<'SOURCE'
extern int provided(int);
extern int count;
int counter = 9;
static int saved = 2;
int bss;
int answer(int n);
int (*callback)(int) = answer;
int *pointer = &counter;
int answer(int n)
{
    bss += 2;
    return provided(n) + counter + count + saved + bss;
}
SOURCE
    cat > "$tmp/from_ccx.ccx" <<'SOURCE'
module t.from_ccx;
extern "C" int (*callback)(int);
extern "C" int *pointer;
extern "C" int bss;
extern "C" int count = 3;
extern "C" int provided(int n) { return n + 1; }
int main(void) { return *pointer == 9 && bss == 0 ? callback(25) : 1; }
SOURCE
    "$external_clang" -target "$arch"-apple-macos11.0 -O0 -fcommon -c "$tmp/external.c" -o "$tmp/external.o"
    "$ccx" --target="$profile" --emit=obj "$tmp/from_ccx.ccx" -o "$tmp/from_ccx.o"
    "$ccx" --target="$profile" --emit=exe "$tmp/from_ccx.o" "$tmp/external.o" -o "$tmp/external"
    "$ccx" --target="$profile" --emit=exe "$tmp/external.o" "$tmp/from_ccx.o" -o "$tmp/external_reversed"
    # Keep the entry and its relocations before the padding in both images.
    printf '.text\n.globl _capacity_padding\n_capacity_padding:\n.space %s\n' 4194304 > "$tmp/padding.s"
    "$external_clang" -target "$arch"-apple-macos11.0 -c "$tmp/padding.s" -o "$tmp/padding.o"
    "$ccx" --target="$profile" --emit=exe "$tmp/from_ccx.o" "$tmp/external.o" "$tmp/padding.o" -o "$tmp/large_text"
    printf '.text\n.globl _capacity_padding\n_capacity_padding:\n.space %s\n' 8388608 > "$tmp/padding.s"
    "$external_clang" -target "$arch"-apple-macos11.0 -c "$tmp/padding.s" -o "$tmp/padding.o"
    if "$ccx" --target="$profile" --emit=exe "$tmp/from_ccx.o" "$tmp/external.o" "$tmp/padding.o" \
        -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -q 'linked Mach-O code exceeds limit or is misaligned' "$tmp/error"
    test ! -e "$tmp/rejected"
    # More section-relative pointers than linked symbols: x86-64 Clang emits r_extern=0 relocations
    # into __cstring, and they share one anchor per output section.
    {
        printf 'const char *table[] = {\n'
        i=0
        while [ "$i" -lt 3100 ]; do
            printf '"s%d",\n' "$((i % 50))"
            i=$((i + 1))
        done
        printf '};\n'
        cat <<'SOURCE'
int main(void)
{
    unsigned i;
    for (i = 0; i < sizeof table / sizeof table[0]; ++i) {
        const char *text = table[i];
        unsigned n = (unsigned)(text[1] - '0');
        if (text[2])
            n = n * 10 + (unsigned)(text[2] - '0');
        if (text[0] != 's' || n != i % 50)
            return 1;
    }
    return 42;
}
SOURCE
    } > "$tmp/many_pointers.c"
    "$external_clang" -target "$arch"-apple-macos11.0 -O1 -c "$tmp/many_pointers.c" -o "$tmp/many_pointers.o"
    "$ccx" --target="$profile" --emit=exe "$tmp/many_pointers.o" -o "$tmp/many_pointers"
    "$external_clang" -target "$arch"-apple-macos12.0 -c tests/interop/macho/macho_reference.c -o "$tmp/newer.o"
    if "$ccx" --target="$profile" --emit=exe "$tmp/abi.o" "$tmp/newer.o" -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -q 'deployment version is incompatible' "$tmp/error"
fi

if find_macos_runner "$arch"; then
    python3 tests/macho_symbols.py "$ccx" "$profile" "$arch" "$tmp/symbols" "$external_clang" --run
    sh tests/frontend_capacity.sh "$ccx" "$profile" --run /usr/bin/arch -"$arch"
    python3 tests/fixed_heap_fields.py "$ccx" "$profile" --arch="$arch" --clang="$external_clang"
    if [ "$arch" = arm64 ]; then
        sh tests/integer_workloads.sh "$ccx" "$profile"
        sh tests/leaf_registers.sh "$ccx"
        sh tests/call_registers.sh "$ccx"
        sh tests/vector_sum_i64.sh "$ccx"
        sh tests/compare_branches.sh "$ccx"
        sh tests/fallthrough.sh "$ccx"
        sh tests/wide_immediates.sh "$ccx"
        sh tests/multiply_add.sh "$ccx"
        sh tests/loop_constants.sh "$ccx"
        sh tests/shifted_logical.sh "$ccx"
        sh tests/stack_adjust.sh "$ccx"
        sh tests/edge_results.sh "$ccx"
        sh tests/import_inlining.sh "$ccx"
        sh tests/span_loop_versioning.sh "$ccx"
    fi
    sdk=$(xcrun --show-sdk-path)
    sdk_version=$(xcrun --show-sdk-version)
    xcrun ld -arch "$arch" -platform_version macos 11.0 "$sdk_version" -syslibroot "$sdk" \
        -lSystem -o "$tmp/data" "$tmp/data.o" "$tmp/defs.o"
    xcrun ld -arch "$arch" -platform_version macos 11.0 "$sdk_version" -syslibroot "$sdk" \
        -lSystem -o "$tmp/abi" "$tmp/abi.o" "$tmp/reference.o"
    xcrun ld -arch "$arch" -platform_version macos 11.0 "$sdk_version" -syslibroot "$sdk" \
        -lSystem -o "$tmp/modules" "$tmp/modules.o"
    xcrun ld -arch "$arch" -platform_version macos 11.0 "$sdk_version" -syslibroot "$sdk" \
        -lSystem -o "$tmp/addends_system" "$tmp/addends.o" "$tmp/values.o"
    for fixture in data abi modules data_native module_native compile_native imports addends addends_system \
                   abi_native abi_optimized external external_reversed large_text many_pointers; do
        result=0
        /usr/bin/arch -"$arch" "$tmp/$fixture" || result=$?
        test "$result" -eq 42
    done
    if [ "$arch" = arm64 ]; then
        result=0
        /usr/bin/arch -arm64 "$tmp/abi_both_optimized" || result=$?
        test "$result" -eq 42
    else
        xcrun ld -arch "$arch" -platform_version macos 11.0 "$sdk_version" -syslibroot "$sdk" \
            -lSystem -o "$tmp/call-system" "$tmp/call-probe.o" "$tmp/call-O1.o"
        for fixture in call-O0 call-O1 call-local call-from-old call-to-old call-system abi-allocated-reference abi-allocated-optimized; do
            result=0
            /usr/bin/arch -x86_64 "$tmp/$fixture" || result=$?
            test "$result" -eq 42
        done
    fi
    codesign --verify --strict "$tmp/compile_native"
    codesign --verify --strict "$tmp/imports"
    cp "$tmp/compile_native" "$tmp/modified"
    printf '\001' | dd of="$tmp/modified" bs=1 seek=4096 conv=notrunc 2>/dev/null
    if codesign --verify --strict "$tmp/modified" 2>"$tmp/error"; then
        exit 1
    fi
else
    python3 tests/macho_symbols.py "$ccx" "$profile" "$arch" "$tmp/symbols" "$external_clang"
fi
