#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=aarch64-macos-lp64
fixture=tests/ir/edge_results.ir

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>
#include <stdint.h>

extern uint64_t fused_edge_result(uint64_t, uint64_t, uint64_t);
extern uint64_t self_edge_result(uint64_t *, uint64_t, uint64_t);
extern uint64_t edge_live_on_exit(uint64_t, uint64_t);
extern uint64_t edge_live_as_argument(uint64_t, uint64_t, int32_t);
extern uint64_t edge_conflicting_results(uint64_t, uint64_t, uint64_t, int32_t);
extern uint64_t edge_multiple_predecessors(uint64_t, uint64_t, int32_t);
extern uint64_t edge_result_across_blocks(uint64_t *, uint64_t, uint64_t);
extern uint64_t edge_result_across_call(uint64_t, uint64_t);

static unsigned calls;

void clobber_edges(void)
{
    ++calls;
    __asm__ volatile("mov x12, xzr; mov x13, xzr; mov x14, xzr; mov x15, xzr; mov x16, xzr; mov x17, xzr"
                     ::: "x12", "x13", "x14", "x15", "x16", "x17");
}

int main(void)
{
    const uint64_t values[] = {0, 1, 29, UINT64_C(0x800000000000001d), UINT64_MAX};
    const uint64_t factor = UINT64_C(0x9e3779b185ebca87);
    for (unsigned i = 0; i < sizeof values / sizeof values[0]; ++i) {
        uint64_t value = values[i];
        for (unsigned n = 0; n <= 9; ++n) {
            uint64_t fused = value;
            for (unsigned left = n; left; --left)
                fused = fused * factor + left;
            assert(fused_edge_result(value, n, factor) == fused);

            uint64_t iterations_before_last = n ? n - 1 : 0;
            uint64_t old = value + iterations_before_last * 7;
            assert(edge_live_on_exit(value, n) == old);
            uint64_t out = factor;
            if (n)
                assert(self_edge_result(&out, value, n) == 0 && out == old);
            out = factor;
            uint64_t next = value + n * 7;
            assert(edge_result_across_blocks(&out, value, n) == next && out == (n ? 1 : factor));
            calls = 0;
            assert(edge_result_across_call(value, n) == next && calls == n);

            for (int32_t flag = 0; flag < 2; ++flag) {
                uint64_t different_edges = value;
                for (unsigned step = 0; step < n; ++step)
                    different_edges = (different_edges ^ factor) + (flag ? 7 : 29);
                assert(edge_conflicting_results(value, n, factor, flag) == different_edges);
                assert(edge_live_as_argument(value, n, flag) == (flag ? next : value));
                assert(edge_multiple_predecessors(value, n, flag) == (flag ? next : value ^ (n & 1 ? 29 : 0)));
            }
        }
    }
}
SOURCE

run_object() {
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$1" -o "$tmp/run"
    "$tmp/run"
}

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/$opt.o"
    run_object "$tmp/$opt.o"
done

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed 's/^abi\.leaf\.registers .*/abi.leaf.registers 12;/' "targets/$target.target" > "$tmp/spill.target"
"$ccx" --target-file="$tmp/spill.target" --emit=obj -O1 "$fixture" -o "$tmp/spill.o"
run_object "$tmp/spill.o"
