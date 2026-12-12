#!/bin/sh
set -eu

ccx=$1
target=aarch64-macos-lp64
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

cat > "$tmp/lib.ccx" <<'SOURCE'
module test.cross_inline_lib;
static unsigned counter = 3;
static unsigned adjust(unsigned value) { return value + 9; }
export unsigned public_counter = 17;
export unsigned step(unsigned value) { return value + 2; }
export unsigned read_cell(const volatile unsigned char *cell) { return *cell; }
export void write_cell(volatile unsigned char *cell, unsigned value) { *cell = (unsigned char)value; }
export unsigned long long mix(unsigned long long left, unsigned long long right)
{
    return (left - right) ^ 0x8000000000000000ULL;
}
export unsigned read_counter(void) { return counter; }
export extern "C" unsigned cross_foreign(unsigned value) { return value + 6; }
export unsigned wrapped(unsigned value) { return adjust(value); }
SOURCE
cat > "$tmp/main.ccx" <<'SOURCE'
module test.cross_inline_main;
import test.cross_inline_lib as lib;
static const struct {
    unsigned *counter;
    unsigned (*step)(unsigned);
} imported = {&lib::public_counter, lib::step};

int main(int argc, char **argv)
{
    volatile unsigned char cell = 0;
    unsigned seed = (unsigned)argc + 10;
    lib::write_cell(&cell, 261);
    lib::read_cell(&cell);
    if (*imported.counter != 17 || imported.step(1) != lib::step(1))
        return 3;
    if (lib::mix(seed + 5, seed + 1) != 0x8000000000000004ULL)
        return 2;
    return (int)(lib::step(seed) + lib::read_cell(&cell) + lib::read_counter() +
                 lib::cross_foreign(seed) + lib::wrapped(seed));
}
SOURCE
printf 'target targets/%s.target\nmodule test.cross_inline_lib %s\nmodule test.cross_inline_main %s\nentry test.cross_inline_main\n' \
    "$target" "$tmp/lib.ccx" "$tmp/main.ccx" > "$tmp/program.build"

run_result()
{
    status=0
    "$1" || status=$?
    if [ "$status" -ne "$2" ]; then
        printf 'Expected %s to exit with %s, got %s\n' "$1" "$2" "$status" >&2
        exit 1
    fi
}

check_codegen()
{
    otool -rv "$1" > "$tmp/relocations"
    grep -Eq 'UNSIGND[[:space:]].*_ccx\.module\.test\.cross_inline_lib\.public_counter$' "$tmp/relocations"
    grep -Eq 'UNSIGND[[:space:]].*_ccx\.module\.test\.cross_inline_lib\.step$' "$tmp/relocations"
    if [ "$2" = inlined ]; then
        if grep -Eq 'BR26[[:space:]].*\.step$' "$tmp/relocations"; then
            printf 'Unexpected call to step in %s\n' "$1" >&2
            exit 1
        fi
    else
        grep -Eq 'BR26[[:space:]].*\.step$' "$tmp/relocations"
    fi
    if grep -Eq 'BR26[[:space:]].*\.(read_cell|write_cell|mix)$' "$tmp/relocations"; then exit 1; fi
    grep -Eq 'BR26[[:space:]].*\.read_counter$' "$tmp/relocations"
    grep -Eq 'BR26[[:space:]].*_cross_foreign$' "$tmp/relocations"
    grep -Eq 'BR26[[:space:]].*\.wrapped$' "$tmp/relocations"
    nm -gU "$1" | grep -Fq ' _ccx.module.test.cross_inline_lib.step'
    # One byte load produces an unused result, and both writes are observable.
    otool -tvV "$1" | awk '
        /^_main:$/ { main = 1; next }
        /^[^[:space:]]+:$/ { main = 0 }
        main && $2 == "ldrb" { loads++ }
        main && $2 == "strb" { stores++ }
        END { exit loads == 2 && stores == 2 ? 0 : 1 }
    '
}

build_check()
{
    name=$1
    "$ccx" build "$tmp/program.build" -O1 --cache-dir="$tmp/cache" \
        --stats="$tmp/stats" -o "$tmp/$name"
    grep -Fxq "module test.cross_inline_lib $2" "$tmp/stats"
    grep -Fxq "module test.cross_inline_main $3" "$tmp/stats"
    "$ccx" build "$tmp/program.build" -O1 -o "$tmp/$name.clean"
    cmp "$tmp/$name" "$tmp/$name.clean"
    run_result "$tmp/$name" "$4"
    "$ccx" build "$tmp/program.build" -O1 --emit=obj -o "$tmp/$name.o"
    check_codegen "$tmp/$name.o" "$5"
}

build_check cold generated generated 58 inlined
build_check warm reused reused 58 inlined
cmp "$tmp/cold" "$tmp/warm"
"$ccx" build "$tmp/program.build" -O0 --emit=obj -o "$tmp/no_inline.o"
otool -rv "$tmp/no_inline.o" | grep -Eq 'BR26[[:space:]].*\.step$'
"$ccx" --target="$target" --emit=exe "$tmp/no_inline.o" -o "$tmp/no_inline"
run_result "$tmp/no_inline" 58
"$ccx" --target="$target" --emit=exe "$tmp/cold.o" -o "$tmp/from_object"
run_result "$tmp/from_object" 58

sed 's/argc + 10/argc + 11/' "$tmp/main.ccx" > "$tmp/edit.ccx"
mv "$tmp/edit.ccx" "$tmp/main.ccx"
build_check caller_edit reused generated 61 inlined

sed 's/value + 2/value + 4/' "$tmp/lib.ccx" > "$tmp/edit.ccx"
mv "$tmp/edit.ccx" "$tmp/lib.ccx"
build_check callee_edit generated generated 63 inlined

sed 's/value + 9/value + 10/' "$tmp/lib.ccx" > "$tmp/edit.ccx"
mv "$tmp/edit.ccx" "$tmp/lib.ccx"
build_check private_edit generated reused 64 inlined

sed 's/return value + 4/return adjust(value) + 4/' "$tmp/lib.ccx" > "$tmp/edit.ccx"
mv "$tmp/edit.ccx" "$tmp/lib.ccx"
build_check no_longer_eligible generated generated 74 call

sed 's/return adjust(value) + 4/return value + 5/' "$tmp/lib.ccx" > "$tmp/edit.ccx"
mv "$tmp/edit.ccx" "$tmp/lib.ccx"
build_check eligible_again generated generated 65 inlined
