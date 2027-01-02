#!/bin/sh
set -eu

ccx=$1
. tests/runner.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

reject()
{
    declaration=$1
    initializer=$2
    token=$3
    message=$4
    cat > "$tmp/rejected.ccx" <<SOURCE
module tests.named_rejected;
typedef int IntArray[2];
struct Point { int x, y; };
struct Item { int x, y; struct Point point; int arr[2]; };
impl Item { int get(void) const { return self->x; } }
union Word { unsigned char tag; unsigned word; };
struct Pointer { int *pointer; };
struct Managed { heap int values[2]; };
int main(void)
{
    const int value = 1;
    $declaration rejected = $initializer;
    return 0;
}
SOURCE
    location=$(awk -v token="$token" '/^    .* rejected = / {
        column = index($0, token)
        if (column) print NR ":" column
    }' "$tmp/rejected.ccx")
    test -n "$location"
    for target in riscv64-linux-lp64 aarch64-linux-lp64 x86-64-linux-lp64 aarch64-macos-lp64 x86-64-macos-lp64; do
        for opt in -O0 -O1; do
            if "$ccx" --target="$target" "$opt" --emit=obj "$tmp/rejected.ccx" -o "$tmp/rejected.o" 2>"$tmp/error"; then
                printf 'accepted %s %s: %s\n' "$target" "$opt" "$initializer" >&2
                exit 1
            fi
            if ! grep -Fq "rejected.ccx:$location: $message" "$tmp/error"; then
                cat "$tmp/error" >&2
                exit 1
            fi
            test ! -e "$tmp/rejected.o"
        done
    done
}

reject 'struct Item' '{1, .y = 2}' 'y = 2' 'cannot mix named and positional initializers'
reject 'struct Item' '{.x = 1, 22}' '22' 'cannot mix named and positional initializers'
reject 'struct Item' '{.y = 1, .x = 2}' 'x = 2' 'named fields must follow declaration order'
reject 'struct Item' '{.x = 1, .y = 2, .x = 3}' 'x = 3' 'duplicate named initializer field'
reject 'struct Item' '{.point.x = 1}' 'point.x' 'nested field designators require separate brace lists'
reject 'struct Item' '{.arr[0] = 1}' 'arr[0]' 'nested field designators require separate brace lists: arr'
reject 'struct Item' '{.missing = 1}' 'missing = 1' 'unknown named initializer field: Item.missing'
reject 'struct Item' '{.get = 1}' 'get = 1' 'named initializer requires a data field: get'
reject 'union Word' '{.tag = 1, .word = 2}' 'word = 2' 'union initializer can name only one field'
reject 'union Word' '{1, .word = 2}' 'word = 2' 'cannot mix named and positional initializers: word'
reject 'struct Point' '{1, 2, .x = 3}' 'x = 3' 'cannot mix named and positional initializers: x'
reject 'static struct Point' '{1, 2, .x = 3}' 'x = 3' 'cannot mix named and positional initializers: x'
reject 'static struct Item' '{1, .y = 2}' 'y = 2' 'cannot mix named and positional initializers'
reject 'static struct Item' '{.missing = 1}' 'missing = 1' 'unknown named initializer field: Item.missing'
reject 'IntArray' '{.x = 1}' 'x = 1' 'named initializer requires a structure or union: x'
reject 'int' '{.x = 1}' 'x = 1' 'named initializer requires a structure or union: x'
reject 'struct Pointer' '{.pointer = &value}' 'pointer = ' 'discarded const qualifier'
reject 'struct Managed' '{.values = {}}' 'values = ' 'omit the fixed heap field to allocate it or use nullptr'
reject 'struct Managed' '{.values = rejected.values}' 'rejected.values' 'managed structure cannot refer to itself'

if [ "${2:-}" = --diagnostics-only ]; then
    exit 0
fi

source=tests/language/named_field_initializers.ccx
effects=tests/language/named_field_effects.ccx
union=tests/language/named_union_initializer.ccx
# The two equal-width members of each union can carry the same bytes.
sed -e 's/{\.middle = 17}/{0, 17}/' -e 's/{\.value = {\.first = 2, \.last = 7}, \.tag = 13}/{{2, 0, 7}, 13}/' \
    -e 's/{\.second = 29}/{29}/' -e 's/{\.second = 53}/{53}/' -e 's/{\.last = 11}/{0, 0, 11}/' \
    -e 's/{\.first = 3, \.last = 5}/{3, 0, 5}/' -e 's/{\.middle = 19}/{0, 19}/' \
    -e 's/{\.first = 23, \.middle = 31}/{23, 31}/' -e 's/{\.last = 37}/{0, 0, 37}/' \
    -e 's/{\.first = 0}/{0}/' -e 's/{\.value = \&pointed}/{0, \&pointed}/' \
    -e 's/{\.middle = runtime_value}/{0, runtime_value}/' \
    "$source" > "$tmp/positional.ccx"

expect_42()
{
    status=0
    "$@" || status=$?
    if [ "$status" -ne 42 ]; then
        printf 'expected %s to return 42, got %s\n' "$*" "$status" >&2
        exit 1
    fi
}

targets="riscv64-linux-lp64 aarch64-linux-lp64 x86-64-linux-lp64 aarch64-macos-lp64 x86-64-macos-lp64"
for target in $targets; do
    case "$target" in
        riscv64-*) runner=riscv64 ;;
        aarch64-linux-*) runner=aarch64 ;;
        x86-64-linux-*) runner=x86_64 ;;
        *-macos-*) runner= ;;
    esac
    for opt in -O0 -O1; do
        "$ccx" --target="$target" "$opt" --emit=exe "$source" -o "$tmp/named"
        "$ccx" --target="$target" "$opt" --emit=exe "$tmp/positional.ccx" -o "$tmp/positional"
        cmp "$tmp/named" "$tmp/positional"
        "$ccx" --target="$target" "$opt" --emit=exe "$effects" -o "$tmp/effects"
        "$ccx" --target="$target" "$opt" --emit=exe "$union" -o "$tmp/union"
        if [ -n "$runner" ] && find_linux_runner "$runner"; then
            expect_42 ${linux_runner:+"$linux_runner"} "$tmp/named"
            expect_42 ${linux_runner:+"$linux_runner"} "$tmp/effects"
            expect_42 ${linux_runner:+"$linux_runner"} "$tmp/union"
        elif [ -z "$runner" ]; then
            case "$target" in
                aarch64-*) arch=arm64 ;;
                x86-64-*) arch=x86_64 ;;
            esac
            if find_macos_runner "$arch"; then
                expect_42 /usr/bin/arch "-$arch" "$tmp/named"
                expect_42 /usr/bin/arch "-$arch" "$tmp/effects"
                expect_42 /usr/bin/arch "-$arch" "$tmp/union"
            fi
        fi
    done
done

clang=${CCX_TEST_CLANG:-$(command -v clang || true)}
gcc=${CCX_TEST_GCC:-$(command -v gcc-15 || true)}
target=
case "$(uname -s):$(uname -m)" in
    Darwin:arm64) target=aarch64-macos-lp64 ;;
    Darwin:x86_64) target=x86-64-macos-lp64 ;;
    Linux:aarch64) target=aarch64-linux-lp64 ;;
    Linux:x86_64) target=x86-64-linux-lp64 ;;
    Linux:riscv64) target=riscv64-linux-lp64 ;;
esac
if [ -z "$clang" ]; then
    skip_check clang 'no Clang to compile the named initializer host views'
fi
if [ -n "$target" ]; then
    printf 'target targets/%s.target\nmodule tests.named_fields %s\nentry tests.named_fields\n' \
        "$target" "$source" > "$tmp/named.build"
    printf 'target targets/%s.target\nmodule tests.named_effects %s\nentry tests.named_effects\n' \
        "$target" "$effects" > "$tmp/effects.build"
    printf 'target targets/%s.target\nmodule tests.named_union %s\nentry tests.named_union\n' \
        "$target" "$union" > "$tmp/union.build"
    "$ccx" build "$tmp/named.build" --emit=host-c -o "$tmp/named.c"
    "$ccx" build "$tmp/effects.build" --emit=host-c -o "$tmp/effects.c"
    "$ccx" build "$tmp/union.build" --emit=host-c -o "$tmp/union.c"
    grep -Fq '.middle = 17' "$tmp/named.c"
    grep -Fq '.middle = runtime_value' "$tmp/named.c"
    grep -Fq '.first = next(1), .last = next(2)' "$tmp/effects.c"
    grep -Fq '#define CCX_MEMORY' "$tmp/union.c"
    for compiler in "$clang" "$gcc"; do
        [ -n "$compiler" ] || continue
        "$compiler" -std=c11 -Wall -Wextra -Wpedantic -Werror "$tmp/named.c" -o "$tmp/host"
        expect_42 "$tmp/host"
        for view in effects union; do
            "$compiler" -std=c11 -Werror "$tmp/$view.c" -o "$tmp/host"
            expect_42 "$tmp/host"
        done
    done
fi
printf 'PASS named field initializers\n'
