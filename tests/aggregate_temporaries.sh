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
    # The call parsed inside sizeof cannot pin the slot shared across blocks.
    check_slots reuse_across_blocks 1
    # The two branch results, the view copy and the later call need separate slots.
    check_slots ccx.module.t.aggregate_tmp.conditional_path 4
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
