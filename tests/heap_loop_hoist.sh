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

"$ccx" --target="$target" --emit=ir -O1 tests/language/heap_loop_hoist.ccx -o "$tmp/heap_loop.ir"
for name in stable_after_call maybe_access later_preheader trap_at_access; do
    sed -n "/^local func @ccx\.module\.tests\.heap_loop_hoist\.$name(/,/^}/p" "$tmp/heap_loop.ir" > "$tmp/function.ir"
    test "$(grep -c 'call .* @__ccx_heap_length(' "$tmp/function.ir")" -eq 1
    test "$(grep -c 'call .* @__ccx_heap_data(' "$tmp/function.ir")" -eq 1
    test "$(grep -c '^  unreachable$' "$tmp/function.ir")" -eq 1
    if grep -q 'call .* @__ccx_heap_at(' "$tmp/function.ir"; then exit 1; fi
    if [ "$name" = later_preheader ]; then
        awk '/ = cmp .*%ccx\.heap\.value\./ { check = NR }
             /call i64 @__ccx_heap_length/ { query = NR }
             END { exit !(check && query && check < query) }' "$tmp/function.ir"
    fi
done
sed -n '/^local func @ccx\.module\.tests\.heap_loop_hoist\.rebound(/,/^}/p' "$tmp/heap_loop.ir" > "$tmp/function.ir"
test "$(grep -c 'call .* @__ccx_heap_at(' "$tmp/function.ir")" -eq 2
"$ccx" --target="$target" --emit=ir -O0 tests/language/heap_loop_hoist.ccx -o "$tmp/heap_unoptimized.ir"
"$ccx" --emit=ir -O1 "$tmp/heap_unoptimized.ir" -o "$tmp/heap_text.ir"
sed -n '/^local func @ccx\.module\.tests\.heap_loop_hoist\.stable_after_call(/,/^}/p' "$tmp/heap_text.ir" > "$tmp/function.ir"
test "$(grep -c 'call .* @__ccx_heap_at(' "$tmp/function.ir")" -eq 4

for optimization in -O0 -O1; do
    "$ccx" build "$loop_manifest" --target-file="targets/$target.target" \
        "$optimization" -o "$tmp/heap-loop"
    expect_42 "$tmp/heap-loop"
    if [ "$runnable" = 1 ]; then
        python3 - "$tmp/heap-loop" "$runner" <<'PY'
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
done
"$ccx" build "$loop_manifest" --target-file="targets/$target.target" -O1 \
    --cache-dir="$tmp/loop-cache" -o "$tmp/heap-cold"
"$ccx" build "$loop_manifest" --target-file="targets/$target.target" -O1 \
    --cache-dir="$tmp/loop-cache" --stats="$tmp/heap-warm.stats" -o "$tmp/heap-warm"
grep -Fxq "generated 0" "$tmp/heap-warm.stats"
grep -Fxq "reused $expected_objects" "$tmp/heap-warm.stats" || { sed -n '1,12p' "$tmp/heap-warm.stats" >&2; exit 1; }
cmp "$tmp/heap-cold" "$tmp/heap-warm"
expect_42 "$tmp/heap-warm"
