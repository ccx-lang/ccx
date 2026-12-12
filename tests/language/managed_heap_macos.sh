#!/bin/sh
set -eu

ccx=$1
target=$2
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
clang=${CCX_TEST_CLANG:-cc}
case "$target" in
    aarch64-macos-lp64) arch=arm64 ;;
    x86-64-macos-lp64) arch=x86_64 ;;
    *) printf 'expected a macOS target\n' >&2; exit 1 ;;
esac

project()
{
    "$ccx" build "$1" --target-file="targets/$target.target" --emit=host-c -o "$2.c"
    "$clang" -arch "$arch" -std=c11 -O2 -Wall -Wextra -Wpedantic -Werror "$2.c" -o "$2"
}

expect_42()
{
    status=0
    "$1" || status=$?
    if [ "$status" -ne 42 ]; then
        printf 'expected %s to return 42, got %s\n' "$1" "$status" >&2
        exit 1
    fi
}

"$ccx" test tests/language/managed_heap_macos.build --target-file="targets/$target.target"
"$ccx" test tests/language/managed_heap_macos.build --target-file="targets/$target.target" -O1

# Inspect the selected mutation sites as well as the program's result.
"$ccx" test tests/language/managed_heap_macos.build --target-file="targets/$target.target" \
    --filter=tests.heap_language::mutates_source_calls_and_pointer_subscripts --mutate > "$tmp/heap-mutations"
if grep -Eq 'read_heap_and_pointer call @__ccx_heap_' "$tmp/heap-mutations"; then
    cat "$tmp/heap-mutations" >&2
    exit 1
fi
grep -Fq 'read_heap_and_pointer call @ccx.module.tests.heap_language.choose_middle -> skip call, 0' "$tmp/heap-mutations"
grep -Fq 'read_heap_and_pointer call @ccx.module.tests.heap_language.choose_middle -> call, then 0' "$tmp/heap-mutations"
grep -Fq 'read_heap_and_pointer subscript -> index + 1' "$tmp/heap-mutations"
grep -Fq 'read_heap_and_pointer subscript -> index - 1' "$tmp/heap-mutations"

sh tests/language/managed_heap_frontend.sh "$ccx" "$target"

cat > "$tmp/view.ccx" <<'EOF'
module tests.view;
int read_byte(span const unsigned char data) { return data[1]; }
int main(void) {
    unsigned char bytes[3] = {0, 42, 0};
    return read_byte(bytes);
}
EOF
"$ccx" --target="$target" --emit=ir "$tmp/view.ccx" -o "$tmp/view.ir"
if grep -Fq '__ccx_heap_' "$tmp/view.ir"; then
    printf 'array-backed span uses a heap runtime symbol\n' >&2
    exit 1
fi
"$ccx" --target="$target" --emit=exe "$tmp/view.ccx" -o "$tmp/view"
expect_42 "$tmp/view"
cat > "$tmp/view.build" <<EOF
target targets/$target.target
module tests.view $tmp/view.ccx
entry tests.view
EOF
project "$tmp/view.build" "$tmp/projected-view"
expect_42 "$tmp/projected-view"

allocator_manifest=tests/language/managed_heap_allocator.build
"$ccx" build "$allocator_manifest" --target-file="targets/$target.target" -o "$tmp/drop_order"
expect_42 "$tmp/drop_order"
project "$allocator_manifest" "$tmp/projected-order"
expect_42 "$tmp/projected-order"

for optimization in -O0 -O1; do
    "$ccx" build tests/language/managed_heap_lifetimes.build \
        --target-file="targets/$target.target" "$optimization" -o "$tmp/long-chain"
    expect_42 "$tmp/long-chain"
done
project tests/language/managed_heap_lifetimes.build "$tmp/projected-chain"
expect_42 "$tmp/projected-chain"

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

loop_manifest=tests/language/heap_loop_hoist_macos.build
for optimization in -O0 -O1; do
    "$ccx" build "$loop_manifest" --target-file="targets/$target.target" \
        "$optimization" -o "$tmp/heap-loop"
    expect_42 "$tmp/heap-loop"
    python3 - "$tmp/heap-loop" <<'PY'
import signal
import subprocess
import sys

for args, expected in ((["past-end"], b"[][]["), (["negative", "index"], b"[")):
    result = subprocess.run([sys.argv[1], *args], capture_output=True)
    if result.returncode not in (-signal.SIGILL, -signal.SIGTRAP) or result.stdout != expected:
        raise SystemExit(f"unexpected heap bounds result for {args}: {result.returncode}, {result.stdout!r}")
PY
done
"$ccx" build "$loop_manifest" --target-file="targets/$target.target" -O1 \
    --cache-dir="$tmp/loop-cache" -o "$tmp/heap-cold"
"$ccx" build "$loop_manifest" --target-file="targets/$target.target" -O1 \
    --cache-dir="$tmp/loop-cache" --stats="$tmp/heap-warm.stats" -o "$tmp/heap-warm"
grep -Fxq 'reused 4' "$tmp/heap-warm.stats"
cmp "$tmp/heap-cold" "$tmp/heap-warm"
expect_42 "$tmp/heap-warm"
project "$loop_manifest" "$tmp/heap-projected"
expect_42 "$tmp/heap-projected"

cat > "$tmp/cache.ccx" <<'EOF'
module tests.cached_owner;
import tests.heap_owner as owner;

int main(void)
{
    struct owner::Box box = owner::create_box(2);
    weak heap int first = box.inner.data;
    box = owner::create_box(1);
    int sum = 0;
    foreach (value in box.inner.data)
        sum += value;
    return !first && sum == 42 ? sum : 1;
}
EOF
cat > "$tmp/cache.build" <<EOF
target targets/$target.target
module runtime.managed_heap runtime/managed_heap.ccx
module runtime.heap_clear runtime/heap_clear_darwin.ccx
module runtime.heap_abi runtime/heap_abi.ccx
module runtime.heap_hosted runtime/heap_hosted.ccx
module tests.heap_owner tests/language/heap_owner.ccx
module tests.cached_owner $tmp/cache.ccx
link runtime.heap_abi
link runtime.heap_hosted
entry tests.cached_owner
EOF
"$ccx" build "$tmp/cache.build" --cache-dir="$tmp/cache" -o "$tmp/cold"
"$ccx" build "$tmp/cache.build" --cache-dir="$tmp/cache" --stats="$tmp/warm.stats" -o "$tmp/warm"
grep -Fxq 'reused 6' "$tmp/warm.stats"
cmp "$tmp/cold" "$tmp/warm"
expect_42 "$tmp/warm"
project "$tmp/cache.build" "$tmp/projected-cache"
expect_42 "$tmp/projected-cache"

CCX_TEST_CLANG="$clang" sh tests/language/managed_heap_abi.sh "$ccx" "$target"

cat > "$tmp/trap.build" <<EOF
target targets/$target.target
module runtime.managed_heap runtime/managed_heap.ccx
module runtime.heap_clear runtime/heap_clear_darwin.ccx
module runtime.heap_abi runtime/heap_abi.ccx
module runtime.heap_hosted runtime/heap_hosted.ccx
module tests.trap $tmp/trap.ccx
link runtime.heap_abi
link runtime.heap_hosted
entry tests.trap
EOF

run_trap()
{
    printf 'module tests.trap;\n%s\n' "$1" > "$tmp/trap.ccx"
    "$ccx" build "$tmp/trap.build" -o "$tmp/trap"
    project "$tmp/trap.build" "$tmp/projected-trap"
    python3 - "$tmp/trap" "$tmp/projected-trap" <<'PY'
import signal
import subprocess
import sys

for program in sys.argv[1:]:
    result = subprocess.run([program]).returncode
    if result not in (-signal.SIGILL, -signal.SIGTRAP):
        raise SystemExit(f"expected a bounds or size trap from {program}, got {result}")
PY
}

run_trap 'int main(int argc, char **argv) { heap int data[1]; return data[argc]; }'
run_trap 'int main(int argc, char **argv) { heap int data[1]; foreach (i, item in data) { return data[i + argc]; } return 0; }'
run_trap 'int main(int argc, char **argv) { int data[1] = {0}; span int view = data; foreach (i, item in view) { return view[i + argc]; } return 0; }'
run_trap 'int main(int argc, char **argv) { heap char data[-argc]; return 1; }'
run_trap 'int main(int argc, char **argv) { int a[1] = {0}; span int view = a; return view[argc]; }'
run_trap 'int main(int argc, char **argv) { int a[1] = {0}; span int view = span_sub(a, argc, 1); return 0; }'

for optimization in -O0 -O1; do
    "$ccx" --target="$target" --emit=exe "$optimization" tests/language/span_guard.ccx -o "$tmp/span-guard-$optimization"
    expect_42 "$tmp/span-guard-$optimization"
    python3 - "$tmp/span-guard-$optimization" <<'PY'
import signal
import subprocess
import sys

for arguments in (["bypass"], ["different", "span"], ["oversized", "span", "subrange"]):
    result = subprocess.run([sys.argv[1], *arguments]).returncode
    if result not in (-signal.SIGILL, -signal.SIGTRAP):
        raise SystemExit(f"expected a span bounds trap for {arguments}, got {result}")
PY
done
