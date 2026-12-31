#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

clang=${CCX_TEST_CLANG:-$(command -v clang || true)}
gcc=$(command -v gcc-15 || true)
target=
case "$(uname -s):$(uname -m)" in
    Darwin:arm64) target=aarch64-macos-lp64 ;;
    Darwin:x86_64) target=x86-64-macos-lp64 ;;
    Linux:aarch64) target=aarch64-linux-lp64 ;;
    Linux:x86_64) target=x86-64-linux-lp64 ;;
    Linux:riscv64) target=riscv64-linux-lp64 ;;
esac

for view in union record array padding tail_padding nested_padding union_padding literal \
    union_zero nested_zero array_zero literal_zero omitted_field bulk_zero late_zero full_first_field omitted_elements; do
    object=value
    setup=
    check_value=
    check_calls=
    case "$view" in
        union) declaration='union Word value = {};' ;;
        record) declaration='struct Holder value = {};' ;;
        array) declaration='union Word value[2] = {};' ;;
        padding) declaration='struct Padded value = {};' ;;
        tail_padding) declaration='struct Tail value = {};' ;;
        nested_padding) declaration='struct Nested value = {};' ;;
        union_padding) declaration='union PaddedFirst value = {};' ;;
        literal) declaration='union Word *value = &(union Word){};'; object='*value' ;;
        union_zero) declaration='union Word value = {0};' ;;
        nested_zero)
            setup='static volatile int calls;
static int next(void) { return ++calls; }'
            declaration='struct Holder value = {next(), {0}};'
            object=value.word
            check_value='bad |= value.number != calls;'
            check_calls='if (calls != 2) return 4;'
            ;;
        array_zero) declaration='union Word value[1] = {{0}};' ;;
        literal_zero) declaration='union Word *value = &(union Word){0};'; object='*value' ;;
        omitted_field) declaration='struct Holder value = {1};'; object=value.word ;;
        bulk_zero) declaration='struct Bulk value = {0};'; object=value.words ;;
        late_zero) declaration='struct Late value = {0};'; object=value.words ;;
        full_first_field) declaration='union Envelope value = {0};'; object=value.bulk.words ;;
        omitted_elements)
            setup='static union Word ready = {0};'
            declaration='union Word value[4] = {ready};'
            ;;
    esac
    # One automatic aggregate initializer per module, so each must select its own IR path.
    cat > "$tmp/$view.ccx" <<SOURCE
module tests.host_empty;
union Word { unsigned char tag; unsigned long long words[4]; };
struct Holder { int number; union Word word; };
struct Padded { char tag; int value; };
struct Tail { int value; char tag; };
struct Nested { int number; struct Tail entries[2]; };
union PaddedFirst { struct Tail first; unsigned long long word; };
struct Bulk { union Word words[2]; };
struct Late { int number; union Word words[2]; };
union Envelope { struct Bulk bulk; unsigned long long words[8]; };
$setup

static int round_trip(void)
{
    $declaration
    volatile unsigned char *bytes = (volatile unsigned char *)&$object;
    int bad = 0;
    $check_value
    for (unsigned i = 0; i < sizeof($object); ++i)
        bad |= bytes[i] != 0;
    for (unsigned i = 0; i < sizeof($object); ++i)
        bytes[i] = 0xa5;
    return bad;
}

int main(void)
{
    int first = round_trip();
    int second = round_trip();
    $check_calls
    return 2 * first + second;
}
SOURCE
    printf 'target targets/%s.target\nmodule tests.host_empty %s/%s.ccx\nentry tests.host_empty\n' \
        "${target:-riscv64-linux-lp64}" "$tmp" "$view" > "$tmp/empty.build"
    "$ccx" build "$tmp/empty.build" --emit=host-c -o "$tmp/$view.c"
    # Reverting to {0} must fail even on hosts whose Clang happens to clear every byte.
    if ! grep -Fxq '#define CCX_MEMORY __attribute__((may_alias, aligned(1)))' "$tmp/$view.c"; then
        printf '%s: expected host C with explicit storage operations for %s\n' "$0" "$view" >&2
        exit 1
    fi
    for compiler in "$clang" "$gcc"; do
        [ -n "$compiler" ] || continue
        for opt in -O0 -O2; do
            "$compiler" -std=c11 -pedantic-errors "$opt" "$tmp/$view.c" -o "$tmp/host"
            "$tmp/host"
        done
    done
    if [ -n "$target" ]; then
        for opt in -O0 -O1; do
            "$ccx" build "$tmp/empty.build" "$opt" -o "$tmp/native"
            "$tmp/native"
        done
    fi
done
