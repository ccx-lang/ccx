#!/bin/sh
set -eu

ccx=$1
target=$2
. tests/runner.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
runnable=1
runner=
case "$target" in
    riscv64-linux-lp64) machine=riscv64 ;;
    aarch64-linux-lp64) machine=aarch64 ;;
    x86-64-linux-lp64) machine=x86_64 ;;
    aarch64-macos-lp64|x86-64-macos-lp64) machine= ;;
    *) exit 2 ;;
esac

if [ -n "$machine" ]; then
    find_linux_runner "$machine" || runnable=0
    runner=$linux_runner
    cat > "$tmp/platform.ccx" <<'SOURCE'
module tests.heap_loop_platform;
import target.linux as linux;

extern "C" void *host_resize(void *address, unsigned long size);
extern "C" long __ccx_syscall6(long a0, long a1, long a2, long a3, long a4, long a5, long number);

export extern "C" void *realloc(void *address, unsigned long size)
{
    return host_resize(address, size);
}

export extern "C" void free(void *address)
{
    host_resize(address, 0);
}

export extern "C" long write(int descriptor, const void *data, unsigned long size)
{
    return __ccx_syscall6(descriptor, (long)data, (long)size, 0, 0, 0, linux::SYS_WRITE);
}

export extern "C" int getpid(void)
{
    return (int)__ccx_syscall6(0, 0, 0, 0, 0, 0, linux::SYS_GETPID);
}
SOURCE
    cat > "$tmp/heap.build" <<MANIFEST
target targets/$target.target
module runtime.managed_heap runtime/managed_heap.ccx
module runtime.heap_clear runtime/heap_clear.ccx
module runtime.heap_abi runtime/heap_abi.ccx
module runtime.linux runtime/linux.ccx
module runtime.string runtime/string.ccx
module runtime.bytes runtime/bytes.ccx
module ccx.location src/location.ccx
module tests.heap_loop_hoist tests/language/heap_loop_hoist.ccx
module tests.heap_loop_platform $tmp/platform.ccx
link runtime.heap_abi
link runtime.linux
link runtime.string
link runtime.bytes
link tests.heap_loop_platform
entry tests.heap_loop_hoist
MANIFEST
    loop_manifest="$tmp/heap.build"
    # The location module supplies types and emits no object.
    expected_objects=8
else
    loop_manifest=tests/language/heap_loop_hoist_macos.build
    expected_objects=4
fi

expect_42()
{
    if [ "$runnable" = 0 ]; then
        return
    fi
    status=0
    if [ -n "$runner" ]; then
        "$runner" "$1" || status=$?
    else
        "$1" || status=$?
    fi
    if [ "$status" -ne 42 ]; then
        printf 'expected %s to return 42, got %s\n' "$1" "$status" >&2
        exit 1
    fi
}

case "$target" in
    aarch64-*)
        source=tests/language/heap_loop_hoist.ccx
        "$ccx" --target="$target" -O1 --emit=obj --meta-map="$tmp/heap.map" "$source" -o "$tmp/heap.o"
        python3 tests/heap_loop_stack.py "$tmp/heap.o" "$tmp/heap.map" "$target" "$source"
        python3 tests/heap_address_recurrence.py --indexed "$tmp/heap.o" "$tmp/heap.map" "$target" "$source"
        mkdir "$tmp/without-indexed"
        cp targets/aarch64-linux-lp64.target targets/aarch64-linux-lp64.target.reloc targets/libsystem.imports "$tmp/without-indexed/"
        sed '/^opt\.memory\.index {/,/^}/d' "targets/$target.target" > "$tmp/without-indexed/$target.target"
        "$ccx" --target-file="$tmp/without-indexed/$target.target" -O1 --emit=ir --ir-meta=code \
            "$source" -o "$tmp/without-indexed.ir"
        python3 tests/heap_address_recurrence.py "$tmp/without-indexed.ir" --without-indexed
        trap_source=benchmarks/trap_paths.ccx
        "$ccx" --target="$target" -O1 --emit=obj --meta-map="$tmp/trap-accesses.map" "$trap_source" -o "$tmp/trap-accesses.o"
        python3 tests/heap_address_recurrence.py --trap-accesses "$tmp/trap-accesses.o" "$tmp/trap-accesses.map" "$target" "$trap_source"
        objdump=${CCX_LLVM_OBJDUMP:-$(command -v llvm-objdump || true)}
        if [ -n "$objdump" ]; then
            "$objdump" -dr "$tmp/heap.o" > "$tmp/heap.dis"
            awk '/^[[:xdigit:]]+[[:space:]]+</ {
                     checked = /\.(adjacent_headers|after_loop_exit)>:$/
                     found += checked
                 }
                 checked && /__ccx_heap_at/ { print; has_call = 1 }
                 END { exit (found != 2 || has_call) }' "$tmp/heap.dis"
        fi
        python3 tests/trap_loop_layout.py "$ccx" "$target" "$tmp"
        if [ "$runnable" = 1 ]; then
            sed -e 's/tests\.heap_loop_hoist/tests.trap_loop_layout/g' \
                -e 's|tests/language/heap_loop_hoist.ccx|tests/language/trap_loop_layout.ccx|' \
                "$loop_manifest" > "$tmp/trap-loop.build"
            printf '%s\n' 'module runtime.heap_hosted runtime/heap_hosted.ccx' 'link runtime.heap_hosted' \
                >> "$tmp/trap-loop.build"
            "$ccx" build "$tmp/trap-loop.build" -O0 -o "$tmp/trap-loop-O0"
            "$ccx" build "$tmp/trap-loop.build" -O1 -o "$tmp/trap-loop-O1"
            python3 tests/trap_loop_layout.py --execute "$tmp/trap-loop-O1" "$tmp/trap-loop-O0" ${runner:+"$runner"}
            sed 's/trap_loop_layout/single_loop_trap_layout/g' "$tmp/trap-loop.build" > "$tmp/single-trap.build"
            "$ccx" build "$tmp/single-trap.build" -O0 -o "$tmp/single-trap-O0"
            "$ccx" build "$tmp/single-trap.build" -O1 -o "$tmp/single-trap-O1"
            python3 tests/trap_loop_layout.py --execute-single "$tmp/single-trap-O1" "$tmp/single-trap-O0" ${runner:+"$runner"}
        fi
        python3 tests/rare_inner_spills.py "$ccx" "$target" "$tmp"
        if [ "$runnable" = 1 ]; then
            expect_42 "$tmp/rare-target-limits"
            sed -e 's/tests\.heap_loop_hoist/tests.rare_inner_spills/g' \
                -e 's|tests/language/heap_loop_hoist.ccx|tests/language/rare_inner_spills.ccx|' \
                "$loop_manifest" > "$tmp/rare-inner.build"
            printf '%s\n' 'module runtime.heap_hosted runtime/heap_hosted.ccx' 'link runtime.heap_hosted' \
                >> "$tmp/rare-inner.build"
            sed "s|tests/language/rare_inner_spills.ccx|$tmp/rare-inner-short.ccx|" \
                "$tmp/rare-inner.build" > "$tmp/rare-inner-short.build"
            for opt in -O0 -O1; do
                "$ccx" build "$tmp/rare-inner.build" "$opt" -o "$tmp/rare-inner"
                expect_42 "$tmp/rare-inner"
                "$ccx" build "$tmp/rare-inner-short.build" "$opt" -o "$tmp/rare-short$opt"
            done
            python3 tests/rare_inner_spills.py --execute-trap "$tmp/rare-short-O0" "$tmp/rare-short-O1" ${runner:+"$runner"}
            "$ccx" build "$tmp/rare-inner.build" -O1 --profile="$tmp/rare-inner.profile" -o "$tmp/rare-inner"
            expect_42 "$tmp/rare-inner"
            sed "s/^target aarch64-macos-lp64$/target $target/" tests/ir/rare_inner_rotation.ir > "$tmp/rare-rotation.ir"
            "$ccx" --input=ir -O1 --emit=exe "$tmp/rare-rotation.ir" -o "$tmp/rare-rotation"
            expect_42 "$tmp/rare-rotation"
        fi
        ;;
esac

"$ccx" --target="$target" --emit=ir --ir-meta=code -O1 tests/language/heap_loop_hoist.ccx -o "$tmp/heap_loop.ir"
python3 tests/heap_address_recurrence.py "$tmp/heap_loop.ir"
for name in adjacent_headers after_loop_exit three_loops while_then; do
    sed -n "/^local func @ccx\.module\.tests\.heap_loop_hoist\.$name(/,/^}/p" "$tmp/heap_loop.ir" > "$tmp/function.ir"
    test -s "$tmp/function.ir"
    if grep -q ' = heap.at ' "$tmp/function.ir"; then
        printf 'unexpected per-access heap query in %s\n' "$name" >&2
        exit 1
    fi
done
for name in stable_after_call maybe_access later_preheader trap_at_access; do
    sed -n "/^local func @ccx\.module\.tests\.heap_loop_hoist\.$name(/,/^}/p" "$tmp/heap_loop.ir" > "$tmp/function.ir"
    test "$(grep -c ' = heap.length ' "$tmp/function.ir")" -eq 1
    test "$(grep -c 'call .* @__ccx_heap_data(' "$tmp/function.ir")" -eq 1
    test "$(grep -c '^  unreachable$' "$tmp/function.ir")" -eq 1
    awk '/^ccx\.heap\.checked\.[0-9]+ !hint\.cold\(true\):$/ && getline { found += $0 == "  unreachable" }
         END { exit found != 1 }' "$tmp/function.ir"
    if grep -q ' = heap.at ' "$tmp/function.ir"; then exit 1; fi
    if [ "$name" = stable_after_call ]; then
        # An allocation of Cell gives the snapshot its constant 12-byte stride.
        if grep -Fq '@__ccx_heap_stride(' "$tmp/function.ir"; then exit 1; fi
        # Calls in the loop can invalidate a previously snapshotted generation.
        test "$(grep -c 'call i32 @__ccx_heap_alive(' "$tmp/function.ir")" -eq 4
    fi
    if [ "$name" = later_preheader ]; then
        # The owner comes from another function and uses the runtime's actual stride.
        test "$(grep -c 'call .* @__ccx_heap_stride(' "$tmp/function.ir")" -eq 1
        if grep -Fq '@__ccx_heap_alive(' "$tmp/function.ir"; then exit 1; fi
        awk '/ = cmp .*%ccx\.heap\.value\./ { check = NR }
             / = heap.length / { query = NR }
             END { exit !(check && query && check < query) }' "$tmp/function.ir"
    fi
done
sed -n '/^local func @ccx\.module\.tests\.heap_loop_hoist\.rebound(/,/^}/p' "$tmp/heap_loop.ir" > "$tmp/function.ir"
test "$(grep -c ' = heap.at ' "$tmp/function.ir")" -eq 2
sed -n '/^local func @ccx\.module\.tests\.heap_loop_hoist\.returned_owner_after_call(/,/^}/p' "$tmp/heap_loop.ir" > "$tmp/function.ir"
test "$(grep -c ' = heap.at ' "$tmp/function.ir")" -eq 1
"$ccx" --target="$target" --emit=ir --ir-meta=none -O0 tests/language/heap_loop_hoist.ccx -o "$tmp/heap_unoptimized.ir"
"$ccx" --target="$target" --emit=ir --ir-meta=code -O0 tests/language/heap_loop_hoist.ccx -o "$tmp/heap_unoptimized_code.ir"
"$ccx" --emit=ir --ir-meta=code -O1 "$tmp/heap_unoptimized_code.ir" -o "$tmp/heap_text.ir"
cmp "$tmp/heap_loop.ir" "$tmp/heap_text.ir"
"$ccx" --target="$target" --emit=ir --ir-meta=origin -O1 tests/language/heap_loop_hoist.ccx -o "$tmp/heap_origin.ir"
"$ccx" --emit=ir --ir-meta=code -O0 "$tmp/heap_origin.ir" -o "$tmp/heap_code.ir"
cmp "$tmp/heap_text.ir" "$tmp/heap_code.ir"
"$ccx" --emit=ir --ir-meta=none -O0 "$tmp/heap_text.ir" -o "$tmp/heap_core.ir"
"$ccx" --emit=ir --ir-meta=none -O0 "$tmp/heap_origin.ir" -o "$tmp/heap_stripped.ir"
cmp "$tmp/heap_core.ir" "$tmp/heap_stripped.ir"
"$ccx" --emit=ir --ir-meta=none -O1 "$tmp/heap_unoptimized.ir" -o "$tmp/heap_unoptimized_core.ir"
cmp "$tmp/heap_core.ir" "$tmp/heap_unoptimized_core.ir"
case "$target" in
    x86-64-*)
        # Marking a bare trap agrees with the static estimate. It should not
        # switch a preserved-only register pool away from its static allocator.
        sed 's/ !hint.cold(true)//g' "$tmp/heap_text.ir" > "$tmp/heap_no_cold.ir"
        "$ccx" --emit=obj -O1 "$tmp/heap_text.ir" -o "$tmp/heap_with_cold.o"
        "$ccx" --emit=obj -O1 "$tmp/heap_no_cold.ir" -o "$tmp/heap_no_cold.o"
        cmp "$tmp/heap_with_cold.o" "$tmp/heap_no_cold.o"
        ;;
esac
"$ccx" --emit=ir --ir-meta=none -O1 "$tmp/heap_text.ir" -o "$tmp/heap_reoptimized.ir"
if grep -q '^ccx\.bound\.fast\.' "$tmp/heap_reoptimized.ir"; then exit 1; fi

# Calling the same ABI name cannot make a plain call eligible for heap hoisting.
sed -E 's/= heap\.at ([^,]+), (.+)$/= call ptr @__ccx_heap_at(\1, \2)/' "$tmp/heap_unoptimized.ir" > "$tmp/heap_calls.ir"
"$ccx" --emit=ir -O1 "$tmp/heap_calls.ir" -o "$tmp/heap_calls_optimized.ir"
sed -n '/^local func @ccx\.module\.tests\.heap_loop_hoist\.stable_after_call(/,/^}/p' "$tmp/heap_calls_optimized.ir" > "$tmp/function.ir"
test "$(grep -c 'call .* @__ccx_heap_at(' "$tmp/function.ir")" -eq 4

cat > "$tmp/invalid-load.ir" <<IR
ir 1
target $target
func @load_handle(%address: ptr) -> i64 {
entry:
  %handle = heap.load %address, align 8
  ret %handle
}
IR
if "$ccx" --emit=ir "$tmp/invalid-load.ir" -o "$tmp/rejected" 2>"$tmp/error"; then exit 1; fi
grep -Fq 'heap.load requires an aligned eight-byte frame slot' "$tmp/error"
cat > "$tmp/invalid-signature.ir" <<IR
ir 1
target $target
extern @__ccx_heap_at(%handle: i64, %index: i32) -> ptr;
func @subscript(%handle: i64) -> ptr {
entry:
  %item = heap.at %handle, 0
  ret %item
}
IR
if "$ccx" --emit=ir "$tmp/invalid-signature.ir" -o "$tmp/rejected" 2>"$tmp/error"; then exit 1; fi
grep -Fq 'invalid managed runtime signature: __ccx_heap_at' "$tmp/error"

expect_behavior()
{
    expect_42 "$1"
    if [ "$runnable" = 1 ]; then
        python3 - "$1" "$runner" <<'PY'
import signal
import subprocess
import sys

image, runner = sys.argv[1:]
prefix = [runner] if runner else []

for args, expected in ((["past-end"], b"[][]["), (["negative", "index"], b"[")):
    result = subprocess.run([*prefix, image, *args], capture_output=True)
    if result.returncode not in (-signal.SIGILL, -signal.SIGTRAP) or result.stdout != expected:
        raise SystemExit(f"unexpected heap bounds result for {args}: {result.returncode}, {result.stdout!r}")
PY
    fi
}

for optimization in -O0 -O1; do
    "$ccx" build "$loop_manifest" --target-file="targets/$target.target" \
        "$optimization" -o "$tmp/heap-loop"
    expect_behavior "$tmp/heap-loop"
done

# Exercise the parsed IR with the same runtime and allocator as the source build.
sed '/^module tests\.heap_loop_hoist /d; /^entry /d' "$loop_manifest" > "$tmp/heap_runtime.build"
"$ccx" build "$tmp/heap_runtime.build" --target-file="targets/$target.target" --emit=obj -o "$tmp/heap_runtime.o"
for image in heap_text heap_reoptimized; do
    "$ccx" --emit=obj "$tmp/$image.ir" -o "$tmp/$image.o"
    "$ccx" --input=obj --emit=exe --target="$target" "$tmp/$image.o" "$tmp/heap_runtime.o" -o "$tmp/$image"
    expect_behavior "$tmp/$image"
done

"$ccx" build "$loop_manifest" --target-file="targets/$target.target" -O1 \
    --cache-dir="$tmp/loop-cache" -o "$tmp/heap-cold"
"$ccx" build "$loop_manifest" --target-file="targets/$target.target" -O1 \
    --cache-dir="$tmp/loop-cache" --stats="$tmp/heap-warm.stats" -o "$tmp/heap-warm"
grep -Fxq "generated 0" "$tmp/heap-warm.stats"
grep -Fxq "reused $expected_objects" "$tmp/heap-warm.stats" || { sed -n '1,12p' "$tmp/heap-warm.stats" >&2; exit 1; }
cmp "$tmp/heap-cold" "$tmp/heap-warm"
expect_42 "$tmp/heap-warm"
