#!/bin/sh
# Compare the two preserved-register candidates with the same compiler and source tree.
set -eu

if [ "$#" -ne 2 ] || [ "$(uname -s):$(uname -m)" != Linux:x86_64 ]; then
    echo "usage on native x86-64 Linux: $0 CCX OUTPUT_DIRECTORY" >&2
    exit 2
fi
compiler=$(realpath "$1")
commit=$(git rev-parse --verify HEAD)
mkdir -p "$2"
output=$(cd "$2" && pwd -P)
target=x86-64-linux-lp64
description=targets/$target.target

mkdir "$output/default" "$output/preserved" "$output/move"
git show "$commit:$description" > "$output/stock.target"
sed -e '/^abi\.call\.preserved /d' -e '/^rule register\.move /d' -e '/^opt\.register\.move /d' \
    "$output/stock.target" > "$output/default/$target.target"
for profile in preserved move; do
    cp "$output/default/$target.target" "$output/$profile/$target.target"
    printf 'abi.call.preserved 13 14;\n' >> "$output/$profile/$target.target"
    if [ "$profile" = move ]; then
        printf 'opt.register.move { rule register.move mov ($0, $1); }\n' >> "$output/$profile/$target.target"
    fi
done

printf '%s\n' "$commit" > "$output/commit"
lscpu > "$output/cpu.txt"
for profile in default preserved move; do
    path="$output/$profile"
    mkdir "$path/source"
    git archive "$commit" | tar -xf - -C "$path/source"
    cp "$path/$target.target" "$path/source/$description"
    (
        cd "$path/source"
        "${CCX_TEST_CLANG:-clang}" -c tests/interop/x86_sysv_call_probe.S -o "$path/call-probe.o"
        "$compiler" --target-file="$description" -O1 --emit=obj tests/ir/x86_sysv_call_registers.ir \
            -o "$path/calls.o"
        "$compiler" --target-file="$description" --emit=exe "$path/call-probe.o" "$path/calls.o" \
            -o "$path/call-probe"
        status=0
        "$path/call-probe" || status=$?
        if [ "$status" -ne 42 ]; then
            echo "$profile SysV call probe exited with status $status" >&2
            exit 1
        fi
        printf '%s SysV call probe passed\n' "$profile"
        "$compiler" build benchmarks/integer_linux.build --target-file="$description" -O1 -o "$path/bench"
        "$compiler" build bootstrap.ccx --target-file="$description" -O1 -o "$path/seed"
        python3 tools/bootstrap_linux.py "$path/seed" "$path/bootstrap" \
            --target "$target" -O1 --compare-with "$path/seed"
    )
    size -A "$path/bench" "$path/bootstrap/ccx-stage3" > "$path/size.txt"
    cat "$path/size.txt"
done

before=default
for profile in preserved move; do
    python3 "$output/default/source/tools/benchmark_pair.py" \
        "$output/$before/bench" "$output/$profile/bench" "$output/$profile/timing" \
        --input "$compiler" --input "$output/$before/$target.target" --input "$output/$profile/$target.target" \
        --thread-cpu --runs 7 --min-sample-ms 80 \
        --case fib=31 --case sieve=10000000 --case matmul=256 --case collatz=250000 \
        --case sort=100000 --case hashmap=100000 --case mandelbrot=512 --case particles=512 --case vm=1000000
    before=$profile
done
