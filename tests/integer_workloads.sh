#!/bin/sh
set -eu

ccx=$1
target=$2
. tests/runner.sh
case $target in
    aarch64-macos-lp64)
        manifest=benchmarks/integer_macos.build
        find_macos_runner arm64 || exit 0
        set -- /usr/bin/arch -arm64
        ;;
    *-linux-lp64)
        manifest=benchmarks/integer_linux.build
        machine=${target%-linux-lp64}
        if [ "$machine" = x86-64 ]; then machine=x86_64; fi
        find_linux_runner "$machine" || exit 0
        set --
        if [ -n "$linux_runner" ]; then set -- "$linux_runner"; fi
        ;;
    *) exit 2 ;;
esac

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
for optimization in -O0 -O1; do
    "$ccx" build "$manifest" --target-file="targets/$target.target" "$optimization" -o "$tmp/bench"
    while read -r workload size expected; do
        actual=$("$@" "$tmp/bench" "$workload" "$size")
        if [ "$actual" != "$expected" ]; then
            printf '%s %s %s %s: expected %s, got %s\n' \
                "$target" "$optimization" "$workload" "$size" "$expected" "$actual" >&2
            exit 1
        fi
    done <<'CASES'
fib 12 144
sieve 1000 1344
matmul 16 1957861163699437568
collatz 321 1344324778554
sort 541 4586073143506436897
hashmap 233 189429
mandelbrot 37 77334
particles 11 13334401982205286859
vm 966 10970086448919658459
vm 0 0
sieve_heap 1000 1344
matmul_heap 16 1957861163699437568
preheader_const 2 519970816
preheader_var 2 519970816
preheader_flat 2 553517056
rare_inner 2 17319502709513597952
local_mm 2 16588733333040668672
logged 2 17393552725933266944
stored 2 18347989248767711232
mm_ikj 5 16601363831839662594
mm64_ikj 5 8824959106694426298
mm_ijk 5 16601363831839662594
floyd 7 4093505544334718458
conv2d 9 17388668328199391826
mm_five 5 778834468629077447
stencil3d 6 13738933280678103040
multi_acc 3 231
short_inner 3 49006
thin1 2 11587424703514116096
thin2 2 5851651304020307968
thin4 2 11439896611965001728
preheader_foreach 3 779962368
preheader_pre 3 779962368
copy_small 37 1258
copy_large 37 614
copy_by_value 37 1317
CASES
    "$@" "$tmp/bench" fib 25 --thread-cpu > "$tmp/timed"
    awk 'NR == 1 { valid = ($0 == "75025") }
         NR == 2 { valid = (valid && $0 ~ /^[0-9]+$/) }
         END { exit !(NR == 2 && valid) }' "$tmp/timed"
    result=0
    "$@" "$tmp/bench" fib 18446744073709551616 > "$tmp/invalid-argument" || result=$?
    test "$result" -eq 2
    test ! -s "$tmp/invalid-argument"
done

objdump=${CCX_LLVM_OBJDUMP:-$(command -v llvm-objdump || true)}
if [ -n "$objdump" ]; then
    python3 tests/integer_codegen.py "$ccx" "$target" "$objdump"
fi
