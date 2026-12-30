#!/bin/sh
set -eu

ccx=$1
. tests/runner.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM
source=tests/language/aggregate_temporaries.ccx

check_slots()
{
    awk -v name="$1" -v expected="$2" '
        index($0, "func @" name "(") == 1 || index($0, "local func @" name "(") == 1 {
            in_function = 1
            found = 1
        }
        in_function && / = alloc 64, 8$/ { ++slots }
        in_function && /^}/ { in_function = 0 }
        END {
            if (!found || slots != expected) {
                printf "%s: expected %d aggregate result slots, got %d\n", name, expected, slots > "/dev/stderr"
                exit 1
            }
        }
    ' "$work/reuse.ir"
}

for opt in O0 O1; do
    "$ccx" --target=riscv64-linux-lp64 "-$opt" --emit=ir "$source" -o "$work/reuse.ir"
    check_slots reuse_across_expressions 1
    check_slots reuse_across_blocks 1
    # The call inside sizeof must not leave its discarded slot in the pool.
    check_slots probe_unevaluated_object 1
done

for target in riscv64-linux-lp64 aarch64-linux-lp64 x86-64-linux-lp64 aarch64-macos-lp64 x86-64-macos-lp64; do
    run=0
    case $target in
        *-linux-*)
            machine=$(printf '%s\n' "$target" | sed 's/-linux-.*//;s/-/_/')
            if find_linux_runner "$machine"; then run=1; fi
            if [ -n "$linux_runner" ]; then set -- "$linux_runner"; else set --; fi
            ;;
        *-macos-*)
            arch=arm64
            if [ "$target" = x86-64-macos-lp64 ]; then arch=x86_64; fi
            if find_macos_runner "$arch"; then run=1; fi
            set -- /usr/bin/arch "-$arch"
            ;;
    esac
    for opt in O0 O1; do
        "$ccx" --target="$target" "-$opt" --emit=exe "$source" -o "$work/evaluate"
        "$ccx" --target="$target" "-$opt" --emit=exe "$source" -o "$work/traced" \
            --meta-map="$work/evaluate.map"
        test -s "$work/evaluate.map"
        if ! cmp -s "$work/evaluate" "$work/traced"; then
            printf '%s -%s: source map changed the executable\n' "$target" "$opt" >&2
            exit 1
        fi
        if [ "$run" -eq 1 ]; then
            result=0
            "$@" "$work/evaluate" || result=$?
            if [ "$result" -ne 42 ]; then
                printf '%s -%s: expected 42, got %s\n' "$target" "$opt" "$result" >&2
                exit 1
            fi
        fi
    done
done

# Both ways of obtaining a pointer fail in the front end on every target.
cat > "$work/reject-header.ccx" <<'SOURCE'
module t.temporary_pointer;

struct Leaf { int value; };
struct Data { int data[2]; int matrix[2][2]; struct Leaf leaves[2]; int field; };

static struct Data make_data(void)
{
    struct Data named = {0};
    return named;
}
SOURCE

while IFS='|' read -r name body; do
    cat "$work/reject-header.ccx" > "$work/$name.ccx"
    printf '%s\n' "$body" >> "$work/$name.ccx"
    rm -f "$work/expected"
    for target in riscv64-linux-lp64 aarch64-linux-lp64 x86-64-linux-lp64 aarch64-macos-lp64 \
                  x86-64-macos-lp64 x86-64-windows-llp64 riscv64-none-lp64 wasm32-none; do
        for opt in -O0 -O1; do
            result=0
            "$ccx" --target="$target" "$opt" --emit=ir "$work/$name.ccx" -o "$work/rejected.ir" \
                2> "$work/error" || result=$?
            if [ "$result" -ne 1 ] || [ -e "$work/rejected.ir" ] ||
               ! grep -Fq 'cannot obtain a pointer into an unnamed temporary (store it in a named variable first)' \
                   "$work/error"; then
                printf '%s %s %s: expected the unnamed temporary pointer diagnostic\n' "$name" "$target" "$opt" >&2
                cat "$work/error" >&2
                exit 1
            fi
            if [ -f "$work/expected" ]; then
                cmp "$work/expected" "$work/error"
            else
                cp "$work/error" "$work/expected"
            fi
        done
    done
done <<'CASES'
initializer|export int *use(void) { int *p = make_data().data; return p; }
assignment|export int *use(void) { int *p = nullptr; p = make_data().data; return p; }
returned|export int *use(void) { return make_data().data; }
argument|int *keep(int *p); export int *use(void) { return keep(make_data().data); }
pointer_offset|export int *use(void) { return make_data().data + 1; }
member_address|export int *use(void) { return &make_data().field; }
element_address|export int *use(void) { return &make_data().data[1]; }
reversed_subscript|export int *use(void) { return &1[make_data().data]; }
row_decay|export int *use(void) { return make_data().matrix[0]; }
nested_element_address|export int *use(void) { return &make_data().leaves[1].value; }
conditional|export int *use(int which) { struct Data named = {0}; return (which ? make_data() : named).data; }
comma|export int *use(void) { return (0, make_data()).data; }
aggregate_assignment|export int *use(void) { struct Data named; return (named = make_data()).data; }
CASES
