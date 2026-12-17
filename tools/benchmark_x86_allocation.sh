#!/bin/sh
# Compare the two preserved-register candidates with the same compiler and source tree.
set -eu

if [ "$#" -ne 2 ]; then
    echo "usage on native x86-64 Linux or macOS: $0 CCX OUTPUT_DIRECTORY" >&2
    exit 2
fi
case "$(uname -s):$(uname -m)" in
    Linux:x86_64)
        target=x86-64-linux-lp64
        benchmark=benchmarks/integer_linux.build
        manifest=bootstrap.ccx
        ;;
    Darwin:x86_64)
        if [ "$(/usr/sbin/sysctl -in sysctl.proc_translated)" = 1 ]; then
            echo "native x86-64 measurements require an Intel macOS host" >&2
            exit 2
        fi
        target=x86-64-macos-lp64
        benchmark=benchmarks/integer_macos.build
        manifest=bootstrap-macos.ccx
        ;;
    *)
        echo "native x86-64 measurements require an x86-64 Linux or Intel macOS host" >&2
        exit 2
        ;;
esac
compiler=$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve(strict=True))' "$1")
commit=$(git rev-parse --verify HEAD)
mkdir -p "$2"
output=$(cd "$2" && pwd -P)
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
case "$target" in
    x86-64-linux-lp64) lscpu > "$output/cpu.txt" ;;
    x86-64-macos-lp64)
        {
            uname -srv
            /usr/sbin/sysctl machdep.cpu.brand_string hw.model hw.physicalcpu hw.logicalcpu
        } > "$output/cpu.txt"
        ;;
esac

clang=${CCX_TEST_CLANG:-clang}
probe=tests/interop/x86_sysv_call_probe.S
fixture=tests/ir/x86_sysv_call_registers.ir
run_probe()
{
    status=0
    "$1" || status=$?
    if [ "$status" -ne 42 ]; then
        echo "$1 exited with status $status, expected 42" >&2
        exit 1
    fi
    printf '%s SysV call probe passed\n' "$1"
}

for profile in default preserved move; do
    path="$output/$profile"
    mkdir "$path/source"
    git archive "$commit" | tar -xf - -C "$path/source"
    cp "$path/$target.target" "$path/source/$description"
    (
        cd "$path/source"
        input=$fixture
        case "$target" in
            x86-64-linux-lp64)
                "$clang" -c "$probe" -o "$path/call-probe.o"
                ;;
            x86-64-macos-lp64)
                "$clang" -target x86_64-apple-macos11.0 -c "$probe" -o "$path/call-probe.o"
                input="$path/calls.ir"
                sed 's/^target x86-64-linux-lp64$/target x86-64-macos-lp64/' "$fixture" > "$input"
                ;;
        esac
        "$compiler" --target-file="$description" -O1 --emit=obj "$input" \
            -o "$path/calls.o"
        "$compiler" --target-file="$description" --emit=exe "$path/call-probe.o" "$path/calls.o" \
            -o "$path/call-probe"
        run_probe "$path/call-probe"
        "$compiler" build "$benchmark" --target-file="$description" -O1 -o "$path/bench"
        "$compiler" build "$manifest" --target-file="$description" -O1 --stats="$path/seed.stats" -o "$path/seed"
        case "$target" in
            x86-64-linux-lp64)
                python3 tools/bootstrap_linux.py "$path/seed" "$path/bootstrap" \
                    --target "$target" -O1 --compare-with "$path/seed"
                size -A "$path/bench" "$path/bootstrap/ccx-stage3" > "$path/size.txt"
                ;;
            x86-64-macos-lp64)
                "$compiler" build "$benchmark" --target-file="$description" -O0 -o "$path/bench-O0"
                cmp "$output/default/bench-O0" "$path/bench-O0"
                if [ "$profile" != default ]; then
                    "$compiler" --target-file="$description" --emit=exe "$path/call-probe.o" \
                        "$output/default/calls.o" -o "$path/mixed-from-default"
                    run_probe "$path/mixed-from-default"
                    "$compiler" --target-file="$output/default/source/$description" --emit=exe "$path/call-probe.o" \
                        "$path/calls.o" -o "$path/mixed-to-default"
                    run_probe "$path/mixed-to-default"
                fi
                python3 tools/bootstrap_macos.py "$path/seed" "$path/bootstrap" \
                    --target "$target" -O1 --examples-only
                cmp "$path/seed" "$path/bootstrap/ccx-stage3"
                for binary in "$path/bench" "$path/bootstrap/ccx-stage3"; do
                    printf '%s\n' "$binary"
                    /usr/bin/size -m "$binary"
                done > "$path/size.txt"
                ;;
        esac
    ) > "$path/validation.log" 2>&1
    cat "$path/validation.log" "$path/size.txt"
done

compare()
{
    python3 "$output/default/source/tools/benchmark_pair.py" \
        "$output/$1/bench" "$output/$2/bench" "$output/$2/$3" \
        --input "$compiler" --input "$output/$1/$target.target" --input "$output/$2/$target.target" \
        --thread-cpu --runs 7 --min-sample-ms 80 \
        --case fib=31 --case sieve=10000000 --case matmul=256 --case collatz=250000 \
        --case sort=100000 --case hashmap=100000 --case mandelbrot=512 --case particles=512 --case vm=1000000
}

compare default preserved timing
compare preserved move timing
if [ "$target" = x86-64-macos-lp64 ]; then
    compare default move timing-from-default
fi
