#!/bin/sh
set -eu

ccx=$1
. tests/runner.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
printf 'module t.increment;\nextern "C" int increment(int value) { return value + 2; }\n' > "$tmp/increment.ccx"

run()
{
    expected=$1
    shift
    status=0
    "$@" || status=$?
    test "$status" -eq "$expected"
}

run_target()
{
    profile=$1
    executable=$2
    case "$profile" in
        riscv64-linux-lp64) machine=riscv64 ;;
        aarch64-linux-lp64) machine=aarch64 ;;
        x86-64-linux-lp64) machine=x86_64 ;;
        aarch64-macos-lp64) machine=macos-arm64 ;;
        x86-64-macos-lp64) machine=macos-x86_64 ;;
        *) printf 'unknown target: %s\n' "$profile" >&2; exit 1 ;;
    esac
    case "$machine" in
        macos-*)
            if find_macos_runner "${machine#macos-}"; then
                run "${3:-42}" /usr/bin/arch -"${machine#macos-}" "$executable"
            fi
            ;;
        *)
            if find_linux_runner "$machine"; then
                run "${3:-42}" ${linux_runner:+"$linux_runner"} "$executable"
            fi
            ;;
    esac
}

for target in riscv64-linux-lp64 aarch64-linux-lp64 x86-64-linux-lp64 aarch64-macos-lp64 x86-64-macos-lp64; do
    sed "s/^target .*/target $target/" tests/ir/optimize.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/optimized.ir"
    grep -q '^  br result(35)$' "$tmp/optimized.ir"
    grep -q '^  br answer(42)$' "$tmp/optimized.ir"
    grep -q '^  %slot = alloc 4, 4$' "$tmp/optimized.ir"
    grep -q '^  %division = div.s.i32 43, 2$' "$tmp/optimized.ir"
    grep -q '^  %saved = load volatile i32 %slot, align 4$' "$tmp/optimized.ir"
    grep -q '^  store volatile i32 %slot, 7, align 4$' "$tmp/optimized.ir"
    if grep -Eq '^dead:|%dead_value|^  cbr' "$tmp/optimized.ir"; then exit 1; fi
    "$ccx" --emit=ir -O1 "$tmp/optimized.ir" -o "$tmp/optimized_again.ir"
    cmp "$tmp/optimized.ir" "$tmp/optimized_again.ir"
    "$ccx" --emit=bin -O0 "$tmp/input.ir" -o "$tmp/old.bin"
    "$ccx" --emit=bin -O1 "$tmp/input.ir" -o "$tmp/new.bin"
    old_size=$(wc -c < "$tmp/old.bin")
    new_size=$(wc -c < "$tmp/new.bin")
    test "$new_size" -lt "$old_size"

    sed "s/^target .*/target $target/" tests/ir/promote.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/promoted.ir"
    sed -n '/^func @pointer_merge(/,/^}/p' "$tmp/promoted.ir" > "$tmp/pointer_merge.ir"
    grep -Fxq '  ret %input' "$tmp/pointer_merge.ir"
    grep -Fxq '  store volatile i32 %trace, 11' "$tmp/pointer_merge.ir"
    grep -Fxq '  store volatile i32 %trace, 17' "$tmp/pointer_merge.ir"
    if grep -Eq 'alloc |load ptr|store ptr|^join\(' "$tmp/pointer_merge.ir"; then exit 1; fi

    sed "s/^target .*/target $target/" tests/ir/constant_normalization.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/constant_normalization.ir"
    grep -Fxq '  %tripled = mul.wrap.i64 %x, 3' "$tmp/constant_normalization.ir"
    grep -Fxq '  %difference = sub.wrap.i64 %tripled, -9223372036854775808' "$tmp/constant_normalization.ir"
    grep -Fxq '  %next = add.wrap.i32 %n, 1' "$tmp/constant_normalization.ir"
    grep -Fxq '  %wide_matches = cmp eq i64 %difference, -9223372036854775802' "$tmp/constant_normalization.ir"
    grep -Fxq '  %fifteen = mul.wrap.i64 %x, 15' "$tmp/constant_normalization.ir"
    grep -Fxq '  %sixteen = shl.i32 %n, 4' "$tmp/constant_normalization.ir"
    grep -Fxq '  %combined_scale = mul.wrap.i64 %input, 15' "$tmp/constant_normalization.ir"
    grep -Fxq '  %signed_more = cmp gt.s i64 %input, 1' "$tmp/constant_normalization.ir"
    grep -Fxq '  %unsigned_more = cmp gt.u i64 %input, 1' "$tmp/constant_normalization.ir"
    if grep -Eq '^  %(triple|twice|s31|s32) =' "$tmp/constant_normalization.ir"; then exit 1; fi
    "$ccx" --emit=ir -O1 "$tmp/constant_normalization.ir" -o "$tmp/constant_normalization_again.ir"
    cmp "$tmp/constant_normalization.ir" "$tmp/constant_normalization_again.ir"

    sed "s/^target .*/target $target/" tests/ir/local_redundancy.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/reused.ir"
    if grep -Eq '^  %(same|matches_again) =' "$tmp/reused.ir"; then exit 1; fi
    "$ccx" --emit=ir -O1 "$tmp/reused.ir" -o "$tmp/reused_again.ir"
    cmp "$tmp/reused.ir" "$tmp/reused_again.ir"

    sed "s/^target .*/target $target/" tests/ir/value_ranges.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/ranges.ir"
    if grep -Eq '^  %(mask_bound|below_min|fits) =' "$tmp/ranges.ir"; then exit 1; fi
    grep -q '^  %crossing = cmp lt.u i32 %byte, 256$' "$tmp/ranges.ir"
    "$ccx" --emit=ir -O1 "$tmp/ranges.ir" -o "$tmp/ranges_again.ir"
    cmp "$tmp/ranges.ir" "$tmp/ranges_again.ir"
    "$ccx" --target="$target" --emit=ir -O1 tests/language/value_ranges.ccx -o "$tmp/ranges_module.ir"
    if grep -Eq '^  %[^ ]+ = cmp lt\.[su] i64 .* (256|-2147483648|4294967296)$' "$tmp/ranges_module.ir"; then exit 1; fi

    sed "s/^target .*/target $target/" tests/ir/aggregate_scalarization.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/aggregate.ir"
    sed -n '/^func @choose(/,/^}/p' "$tmp/aggregate.ir" > "$tmp/choose.ir"
    if grep -Eq ' alloc | store | load ptr ' "$tmp/choose.ir"; then exit 1; fi
    test "$(grep -c ' = load i64 ' "$tmp/choose.ir")" -eq 1
    "$ccx" --emit=ir -O1 "$tmp/aggregate.ir" -o "$tmp/aggregate_again.ir"
    cmp "$tmp/aggregate.ir" "$tmp/aggregate_again.ir"
    "$ccx" --target="$target" --emit=ir -O1 tests/language/aggregate_scalarization.ccx -o "$tmp/aggregate_module.ir"
    sed -n '/^local func @ccx\.module\.tests\.aggregate_scalarization\.sum(/,/^}/p' "$tmp/aggregate_module.ir" > "$tmp/sum.ir"
    if grep -Eq ' alloc | store | load ptr | load i32 ' "$tmp/sum.ir"; then exit 1; fi
    test "$(grep -c ' = load i64 ' "$tmp/sum.ir")" -eq 1

    sed "s/^target .*/target $target/" tests/ir/loop_normalization.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/loops.ir"
    test "$(grep -c '^ccx\.preheader\.1' "$tmp/loops.ir")" -eq 2
    "$ccx" --emit=ir -O1 "$tmp/loops.ir" -o "$tmp/loops_again.ir"
    cmp "$tmp/loops.ir" "$tmp/loops_again.ir"
    "$ccx" --target="$target" --emit=ir -O1 tests/language/loop_normalization.ccx -o "$tmp/loops_module.ir"
    grep -q '^ccx\.preheader\.1' "$tmp/loops_module.ir"

    sed "s/^target .*/target $target/" tests/ir/loop_parameters.ir > "$tmp/input.ir"
    "$ccx" --emit=ir --ir-meta=none -O1 "$tmp/input.ir" -o "$tmp/loop_parameters.ir"
    sed -n '/^func @row_product(/,/^head(/p' "$tmp/loop_parameters.ir" > "$tmp/row_entry.ir"
    grep -Fxq '  %seed = load volatile i64 %address' "$tmp/row_entry.ir"
    grep -Fxq '  %offset = mul.wrap.i64 %row, %width' "$tmp/row_entry.ir"
    grep -Fxq 'head(%index: i64, %sum: i64):' "$tmp/row_entry.ir"

    sed "s/^target .*/target $target/" tests/ir/loop_parameter_merges.ir > "$tmp/input.ir"
    "$ccx" --emit=ir --ir-meta=none -O1 "$tmp/input.ir" -o "$tmp/loop_merges.ir"
    sed -n '/^func @joined(/,/^}/p' "$tmp/loop_merges.ir" > "$tmp/joined.ir"
    grep -Fxq 'head(%index: i64, %total: i64):' "$tmp/joined.ir"
    grep -Fxq 'join(%updated: i64):' "$tmp/joined.ir"

    sed "s/^target .*/target $target/" tests/ir/trivial_parameters.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/trivial_parameters.ir"
    grep -Fxq 'merge(%distinct: i64):' "$tmp/trivial_parameters.ir"
    grep -Fxq '  %scaled = mul.wrap.i64 %input, 7' "$tmp/trivial_parameters.ir"
    grep -Fxq '  br merge(3)' "$tmp/trivial_parameters.ir"
    grep -Fxq '  br merge(5)' "$tmp/trivial_parameters.ir"
    sed -n '/^func @licm_passthrough(/,/^head(/p' "$tmp/trivial_parameters.ir" > "$tmp/licm_entry.ir"
    grep -Fxq '  %invariant = mul.wrap.i64 %base, %width' "$tmp/licm_entry.ir"

    sed "s/^target .*/target $target/" tests/ir/dead_parameters.ir > "$tmp/input.ir"
    "$ccx" --emit=ir --ir-meta=none -O1 "$tmp/input.ir" -o "$tmp/dead_parameters.ir"
    grep -Fxq 'head(%index: i64, %keep: i64):' "$tmp/dead_parameters.ir"
    grep -Fxq '  cbr i32 %more, latch(%keep), done(%keep)' "$tmp/dead_parameters.ir"
    grep -Fxq 'latch(%forward: i64):' "$tmp/dead_parameters.ir"
    grep -Fxq '  %called = call i64 @record(%trace, 11)' "$tmp/dead_parameters.ir"
    grep -Fxq '  %loaded = load volatile i64 %trace, align 8' "$tmp/dead_parameters.ir"
    grep -Fxq '  %first = call i64 @record(%trace, 15)' "$tmp/dead_parameters.ir"
    grep -Fxq '  %second = call i64 @record(%trace, 21)' "$tmp/dead_parameters.ir"
    grep -Fxq '  %unused_division = div.s.i64 42, %divisor' "$tmp/dead_parameters.ir"
    if grep -Eq '%dead_(x|y|next)|%unused_(quotient|result)|%unused =|cbr i32 %pick' "$tmp/dead_parameters.ir"; then exit 1; fi
    "$ccx" --emit=ir --ir-meta=none -O1 "$tmp/dead_parameters.ir" -o "$tmp/dead_parameters_again.ir"
    cmp "$tmp/dead_parameters.ir" "$tmp/dead_parameters_again.ir"

    sed "s/^target .*/target $target/" tests/ir/duplicate_hoists.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/duplicate_hoists.ir"
    test "$(grep -Fc ' = mul.wrap.i64 %a, %b' "$tmp/duplicate_hoists.ir")" -eq 1
    grep -Fxq '  %biased = add.wrap.i64 %left_product, 3' "$tmp/duplicate_hoists.ir"
    "$ccx" --emit=ir -O1 "$tmp/duplicate_hoists.ir" -o "$tmp/duplicate_hoists_again.ir"
    cmp "$tmp/duplicate_hoists.ir" "$tmp/duplicate_hoists_again.ir"

    sed "s/^target .*/target $target/" tests/ir/linear_blocks.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/linear_blocks.ir"
    grep -Fxq '  %sum = add.wrap.i64 %before, %current' "$tmp/linear_blocks.ir"
    if grep -Eq '^(middle|tail)\(' "$tmp/linear_blocks.ir"; then exit 1; fi
    "$ccx" --emit=ir -O1 "$tmp/linear_blocks.ir" -o "$tmp/linear_blocks_again.ir"
    cmp "$tmp/linear_blocks.ir" "$tmp/linear_blocks_again.ir"

    sed "s/^target .*/target $target/" tests/ir/loop_invariants.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/invariants.ir"
    sed -n '/^func @reduce(/,/^}/p' "$tmp/invariants.ir" > "$tmp/reduce.ir"
    sed -n '/^entry:$/,/^head(/p' "$tmp/reduce.ir" > "$tmp/preheader.ir"
    grep -q '^  %product = mul.wrap.i64 %a, %b$' "$tmp/preheader.ir"
    grep -q '^  %biased = add.wrap.i64 %product, 7$' "$tmp/preheader.ir"
    sed -n '/^body:$/,/^next(/p' "$tmp/reduce.ir" > "$tmp/body.ir"
    grep -q '^  %part = div.u.i64 %biased, %divisor$' "$tmp/body.ir"
    grep -q '^  %byte = load volatile i64 %base' "$tmp/body.ir"
    "$ccx" --emit=ir -O1 "$tmp/invariants.ir" -o "$tmp/invariants_again.ir"
    cmp "$tmp/invariants.ir" "$tmp/invariants_again.ir"
    "$ccx" --target="$target" --emit=ir -O1 tests/language/loop_invariants.ccx -o "$tmp/source_invariants.ir"
    sed -n '/^local func @ccx\.module\.tests\.loop_invariants\.reduce(/,/^b1(/p' \
        "$tmp/source_invariants.ir" > "$tmp/source_preheader.ir"
    grep -Eq '^  %v[0-9]+ = mul.wrap.i64 %a1, %a2$' "$tmp/source_preheader.ir"

    sed "s/^target .*/target $target/" tests/ir/address_recurrence.ir > "$tmp/input.ir"
    "$ccx" --emit=ir --ir-meta=none -O1 "$tmp/input.ir" -o "$tmp/addresses.ir"
    grep -q '^head(%iteration: i64, %cursor: ptr):$' "$tmp/addresses.ir"
    grep -Eq '^  %ccx\.stride\.[0-9]+ = ptradd %cursor, 8$' "$tmp/addresses.ir"
    grep -Eq '^  %ccx\.stride\.[0-9]+ = ptradd %cursor, 24$' "$tmp/addresses.ir"
    "$ccx" --emit=ir --ir-meta=none -O1 "$tmp/addresses.ir" -o "$tmp/addresses_again.ir"
    cmp "$tmp/addresses.ir" "$tmp/addresses_again.ir"
    "$ccx" --target="$target" --emit=ir -O1 tests/language/address_recurrence.ccx -o "$tmp/source_addresses.ir"
    case "$target" in
        aarch64-*)
            grep -Eq '^  %v[0-9]+ = mul.wrap.i64 %ccx\.ssa\.[0-9]+, 8$' "$tmp/source_addresses.ir"
            grep -Eq '^  %v[0-9]+ = ptradd %a0, %v[0-9]+$' "$tmp/source_addresses.ir"
            if grep -Fq '%ccx.stride.' "$tmp/source_addresses.ir"; then exit 1; fi
            ;;
        *)
            grep -Eq '^  %ccx\.stride\.[0-9]+ = ptradd %v[0-9]+, 8$' "$tmp/source_addresses.ir"
            ;;
    esac

    sed "s/^target .*/target $target/" tests/ir/biased_address_recurrence.ir > "$tmp/input.ir"
    "$ccx" --emit=ir --ir-meta=none -O1 "$tmp/input.ir" -o "$tmp/biased_addresses.ir"
    sed -n '/^func @biased(/,/^}/p' "$tmp/biased_addresses.ir" > "$tmp/biased.ir"
    grep -Fxq 'head(%iteration: i64, %cursor: ptr):' "$tmp/biased.ir"
    grep -Eq '^  %ccx\.stride\.[0-9]+ = ptradd %cursor, 8$' "$tmp/biased.ir"
    grep -Eq '^  %ccx\.stride\.[0-9]+ = ptradd %cursor, 24$' "$tmp/biased.ir"
    "$ccx" --emit=ir --ir-meta=none -O1 "$tmp/biased_addresses.ir" -o "$tmp/biased_again.ir"
    cmp "$tmp/biased_addresses.ir" "$tmp/biased_again.ir"

    sed "s/^target .*/target $target/" tests/ir/loop_exits.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/loop_exits.ir"
    if grep -Eq '^ccx\.exit\.[0-9]' "$tmp/loop_exits.ir"; then exit 1; fi
    "$ccx" --emit=ir -O1 "$tmp/loop_exits.ir" -o "$tmp/loop_exits_again.ir"
    cmp "$tmp/loop_exits.ir" "$tmp/loop_exits_again.ir"
    "$ccx" --target="$target" --emit=ir -O1 tests/language/loop_exits.ccx -o "$tmp/source_exits.ir"
    if grep -Eq '^ccx\.exit\.[0-9]' "$tmp/source_exits.ir"; then exit 1; fi

    sed "s/^target .*/target $target/" tests/ir/guard_facts.ir > "$tmp/input.ir"
    "$ccx" --emit=ir -O1 "$tmp/input.ir" -o "$tmp/guard_facts.ir"
    if grep -Eq '^trap:|%(inside|outside) =' "$tmp/guard_facts.ir"; then exit 1; fi
    "$ccx" --emit=ir -O1 "$tmp/guard_facts.ir" -o "$tmp/guard_facts_again.ir"
    cmp "$tmp/guard_facts.ir" "$tmp/guard_facts_again.ir"
    "$ccx" --target="$target" --emit=ir -O1 tests/language/span_guard.ccx -o "$tmp/span_guard.ir"
    sed -n '/^local func @ccx\.module\.tests\.span_guard\.sum(/,/^}/p' "$tmp/span_guard.ir" > "$tmp/span_sum.ir"
    test "$(grep -c '^  unreachable$' "$tmp/span_sum.ir")" -eq 1

    "$ccx" --target="$target" --emit=ir -O1 tests/language/module_local_inline.ccx -o "$tmp/inlined.ir"
    sed -n '/^func @main(/,/^}/p' "$tmp/inlined.ir" > "$tmp/inlined_main.ir"
    grep -q 'call i32 @ccx.module.tests.module_local_inline.narrow(9)' "$tmp/inlined_main.ir"
    if grep -Eq 'call .*@ccx\.module\.tests\.module_local_inline\.(pick|set|address|bigger)\(' "$tmp/inlined_main.ir"; then exit 1; fi
    sed -n '/^local func @ccx\.module\.tests\.module_local_inline\.optional_read(/,/^}/p' "$tmp/inlined.ir" > "$tmp/inlined_read.ir"
    grep -q 'load volatile i32' "$tmp/inlined_read.ir"
    if grep -q 'call i32 @ccx.module.tests.module_local_inline.read_slot' "$tmp/inlined_read.ir"; then exit 1; fi

    sed "s/^target .*/target $target/" tests/ir/unroll_fixed.ir > "$tmp/unroll_input.ir"
    "$ccx" --emit=ir -O1 "$tmp/unroll_input.ir" -o "$tmp/unrolled.ir"
    sed -n '/^func @fixed(/,/^}/p' "$tmp/unrolled.ir" > "$tmp/unrolled_fixed.ir"
    test "$(grep -c ' = call i32 @tick' "$tmp/unrolled_fixed.ir")" -eq 7
    if grep -Eq '^body:|^latch:|^  cbr ' "$tmp/unrolled_fixed.ir"; then exit 1; fi
    grep -Fxq '  %answer = add.wrap.i32 %checked, 42' "$tmp/unrolled_fixed.ir"
    "$ccx" --emit=ir -O1 "$tmp/unrolled.ir" -o "$tmp/unrolled_again.ir"
    cmp "$tmp/unrolled.ir" "$tmp/unrolled_again.ir"
    "$ccx" --target="$target" --emit=ir -O1 tests/language/unroll_fixed.ccx -o "$tmp/unrolled_source.ir"
    sed -n '/^local func @ccx\.module\.tests\.unroll_fixed\.reduce4(/,/^}/p' "$tmp/unrolled_source.ir" > "$tmp/reduce4.ir"
    test "$(grep -c ' = load i32 ' "$tmp/reduce4.ir")" -eq 4
    if grep -q '^  cbr ' "$tmp/reduce4.ir"; then exit 1; fi

    for fixture in tests/ir/optimize.ir tests/ir/ir_operations.ir tests/ir/promote.ir \
                   tests/ir/control_flow.ir tests/ir/scalar_values.ir tests/ir/local_redundancy.ir \
                   tests/ir/value_ranges.ir tests/ir/aggregate_scalarization.ir \
                   tests/ir/loop_normalization.ir tests/ir/loop_invariants.ir tests/ir/loop_parameters.ir \
                   tests/ir/loop_parameter_merges.ir tests/ir/trivial_parameters.ir tests/ir/dead_parameters.ir \
                   tests/ir/address_recurrence.ir tests/ir/biased_address_recurrence.ir \
                   tests/ir/loop_exits.ir tests/ir/guard_facts.ir tests/ir/unroll_fixed.ir \
                   tests/ir/duplicate_hoists.ir tests/ir/linear_blocks.ir \
                   tests/ir/constant_normalization.ir; do
        sed "s/^target .*/target $target/" "$fixture" > "$tmp/input.ir"
        for opt in -O0 -O1; do
            "$ccx" --emit=exe "$opt" "$tmp/input.ir" -o "$tmp/test"
            run_target "$target" "$tmp/test"
        done
    done
    for fixture in tests/language/promote.ccx tests/language/value_ranges.ccx \
                   tests/language/aggregate_scalarization.ccx tests/language/loop_normalization.ccx \
                   tests/language/loop_invariants.ccx tests/language/address_recurrence.ccx \
                   tests/language/loop_exits.ccx tests/language/span_guard.ccx tests/language/module_local_inline.ccx \
                   tests/language/unroll_fixed.ccx; do
        for opt in -O0 -O1; do
            "$ccx" --target="$target" --emit=exe "$opt" "$fixture" -o "$tmp/test"
            run_target "$target" "$tmp/test"
        done
    done
    for fixture in tests/language/aggregate_returns.ccx tests/language/volatile.ccx; do
        "$ccx" --target="$target" --emit=exe -O1 "$fixture" -o "$tmp/test"
        run_target "$target" "$tmp/test"
    done
    "$ccx" --target="$target" --emit=obj -O1 tests/language/callbacks.ccx -o "$tmp/callbacks.o"
    "$ccx" --target="$target" --emit=obj -O1 "$tmp/increment.ccx" -o "$tmp/increment.o"
    "$ccx" --target="$target" --emit=exe "$tmp/callbacks.o" "$tmp/increment.o" -o "$tmp/test"
    run_target "$target" "$tmp/test"

    cat > "$tmp/inline_lib.ccx" <<'SOURCE'
module test.inline_lib;
static int increment(int value) { return value + 2; }
export int answer(int value) { return increment(value); }
SOURCE
    cat > "$tmp/inline_main.ccx" <<'SOURCE'
module test.inline_main;
import test.inline_lib as lib;
int main(void) { return lib::answer(40); }
SOURCE
    printf 'target targets/%s.target\nmodule test.inline_lib %s\nmodule test.inline_main %s\nentry test.inline_main\n' \
        "$target" "$tmp/inline_lib.ccx" "$tmp/inline_main.ccx" > "$tmp/inline.build"
    "$ccx" build "$tmp/inline.build" -O1 --cache-dir="$tmp/inline-cache" --stats="$tmp/inline_stats" -o "$tmp/inline_cold"
    grep -Eq '^source_analysis_ns [0-9]+$' "$tmp/inline_stats"
    grep -Eq '^pass module inline_module_calls 1 [0-9]+$' "$tmp/inline_stats"
    grep -Eq '^pass after-inline promote_locals [1-9][0-9]* [0-9]+$' "$tmp/inline_stats"
    grep -Eq '^pass loop normalize [1-9][0-9]* [0-9]+$' "$tmp/inline_stats"
    grep -Eq '^pass after-inline-loop normalize [1-9][0-9]* [0-9]+$' "$tmp/inline_stats"
    "$ccx" build "$tmp/inline.build" -O1 --cache-dir="$tmp/inline-cache" --stats="$tmp/inline_stats" -o "$tmp/inline_warm"
    cmp "$tmp/inline_cold" "$tmp/inline_warm"
    grep -Fxq 'reused 2' "$tmp/inline_stats"
    if grep -Eq '^pass (function|after-inline|loop|after-inline-loop) ' "$tmp/inline_stats"; then exit 1; fi
    run_target "$target" "$tmp/inline_warm"
    "$ccx" build "$tmp/inline.build" -O1 --emit=obj -o "$tmp/inline.o"
    "$ccx" --target="$target" --emit=exe "$tmp/inline.o" -o "$tmp/inline_from_object"
    run_target "$target" "$tmp/inline_from_object"
    sed 's/value + 2/value + 3/' "$tmp/inline_lib.ccx" > "$tmp/inline_edit.ccx"
    mv "$tmp/inline_edit.ccx" "$tmp/inline_lib.ccx"
    "$ccx" build "$tmp/inline.build" -O1 --cache-dir="$tmp/inline-cache" --stats="$tmp/inline_stats" -o "$tmp/inline_changed"
    grep -Fxq 'module test.inline_lib generated' "$tmp/inline_stats"
    grep -Fxq 'module test.inline_main reused' "$tmp/inline_stats"
    "$ccx" build "$tmp/inline.build" -O1 -o "$tmp/inline_clean"
    cmp "$tmp/inline_changed" "$tmp/inline_clean"
    run_target "$target" "$tmp/inline_changed" 43
done

"$ccx" --emit=ir -O1 tests/ir/promote.ir -o "$tmp/promoted.ir"
grep -q '^join(%existing: i32, %ccx.ssa.0: i32):$' "$tmp/promoted.ir"
grep -q '^  cbr i32 %flag, join(9, 33), join(10, 32)$' "$tmp/promoted.ir"
if grep -q '^unreachable_predecessor:' "$tmp/promoted.ir"; then exit 1; fi
for symbol in maybe_uninitialized narrow_access overlapping_type_access; do
    sed -n "/^func @$symbol(/,/^}/p" "$tmp/promoted.ir" > "$tmp/guarded.ir"
    grep -q '^  %slot = alloc ' "$tmp/guarded.ir"
    grep -q ' = load ' "$tmp/guarded.ir"
done
sed -n '/^func @pointer_value(/,/^}/p' "$tmp/promoted.ir" | grep -q '^  ret %input$'
"$ccx" --emit=ir -O1 "$tmp/promoted.ir" -o "$tmp/promoted_again.ir"
cmp "$tmp/promoted.ir" "$tmp/promoted_again.ir"

"$ccx" --emit=ir --ir-meta=none -O1 tests/language/promote.ccx -o "$tmp/promoted_c.ir"
sed -n '/^local func @ccx\.module\.tests\.promote\.loop_accumulate(/,/^}/p' "$tmp/promoted_c.ir" > "$tmp/promoted_loop.ir"
grep -Eq '^b[0-9]+\(%ccx\.ssa\.0: i32, %ccx\.ssa\.1: i32\):$' "$tmp/promoted_loop.ir"
if grep -Eq ' alloc | load | store ' "$tmp/promoted_loop.ir"; then exit 1; fi
sed -n '/^local func @ccx\.module\.tests\.promote\.escaped_local(/,/^}/p' "$tmp/promoted_c.ir" | grep -q ' = alloc '
sed -n '/^local func @ccx\.module\.tests\.promote\.volatile_local(/,/^}/p' "$tmp/promoted_c.ir" | grep -q 'load volatile'

# A join that already has the maximum number of arguments retains the slot.
args=0
params='%p0: i32'
i=1
while [ "$i" -lt 32 ]; do
    args="$args, 0"
    params="$params, %p$i: i32"
    i=$((i + 1))
done
cat > "$tmp/full_join.ir" <<SOURCE
ir 1
target riscv64-linux-lp64
func @full_join(%flag: i32) -> i32 {
entry:
  %slot = alloc 4, 4
  cbr i32 %flag, left, right
left:
  store i32 %slot, 42
  br join($args)
right:
  store i32 %slot, 19
  br join($args)
join($params):
  %value = load i32 %slot
  ret %value
}
SOURCE
"$ccx" --emit=ir -O1 "$tmp/full_join.ir" -o "$tmp/join.ir"
grep -q '^  %slot = alloc 4, 4$' "$tmp/join.ir"
"$ccx" --emit=obj "$tmp/join.ir" -o "$tmp/join.o"

printf 'module t.constant;\nint main(void) { return 6 * 7; }\n' > "$tmp/constant.ccx"
"$ccx" --emit=ir -O1 "$tmp/constant.ccx" -o "$tmp/c.ir"
grep -q '^  ret 42$' "$tmp/c.ir"
"$ccx" --emit=exe -O1 "$tmp/constant.ccx" -o "$tmp/constant"
run_target riscv64-linux-lp64 "$tmp/constant"

cat > "$tmp/module.ccx" <<'SOURCE'
module test.optimize;
int main(void) { return 6 * 7; }
SOURCE
printf 'target targets/riscv64-linux-lp64.target\nmodule test.optimize %s\nentry test.optimize\n' "$tmp/module.ccx" > "$tmp/build.ccx"
"$ccx" build "$tmp/build.ccx" --cache-dir="$tmp/cache" -o "$tmp/default"
"$ccx" build "$tmp/build.ccx" -O0 --cache-dir="$tmp/cache" --stats="$tmp/stats" -o "$tmp/explicit"
cmp "$tmp/default" "$tmp/explicit"
grep -q '^reused 1$' "$tmp/stats"
grep -Eq '^pass validation input 1 [0-9]+$' "$tmp/stats"
test "$(grep -c '^pass ' "$tmp/stats")" -eq 1
"$ccx" build "$tmp/build.ccx" -O1 --cache-dir="$tmp/cache" --stats="$tmp/stats" -o "$tmp/first"
grep -q '^generated 1$' "$tmp/stats"
grep -q '^reused 0$' "$tmp/stats"
grep -qx 'analysis reachability 2 1' "$tmp/stats"
sed -En '/^pass([[:space:]]|$)/ {
    s/^pass //
    s/ [0-9]+$//
    p
}' "$tmp/stats" > "$tmp/native-passes"
cat > "$tmp/expected-passes" <<'EOF'
validation input 1
function promote_locals 1
function propagate_values 1
function simplify_branches 1
function simplify_control_flow 1
function fold_guarded_branches 1
function optimize_loop_regions 1
function merge_linear_blocks 1
function normalize_integer_constants 1
loop normalize 1
module inline_module_calls 1
validation output 1
EOF
cmp "$tmp/expected-passes" "$tmp/native-passes"
"$ccx" build "$tmp/build.ccx" -O1 --cache-dir="$tmp/cache" --stats="$tmp/stats" -o "$tmp/warm"
cmp "$tmp/first" "$tmp/warm"
grep -q '^reused 1$' "$tmp/stats"
if grep -q '^analysis ' "$tmp/stats"; then exit 1; fi
if cmp -s "$tmp/default" "$tmp/first"; then exit 1; fi
run_target riscv64-linux-lp64 "$tmp/warm"
"$ccx" build "$tmp/build.ccx" -O1 --emit=obj -o "$tmp/module.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/module.o" -o "$tmp/from_object"
run_target riscv64-linux-lp64 "$tmp/from_object"

reject()
{
    expected=$1
    shift
    if "$ccx" "$@" -o "$tmp/rejected" 2>"$tmp/error"; then exit 1; fi
    grep -q "$expected" "$tmp/error"
    test ! -e "$tmp/rejected"
}
reject 'unsupported optimization option' --emit=exe -O2 "$tmp/constant.ccx"
reject 'duplicate optimization option' build "$tmp/build.ccx" -O0 -O1
reject 'optimization requires machine code' build "$tmp/build.ccx" --emit=host-c -O1
reject 'optimization requires module or IR input' --target=riscv64-linux-lp64 --emit=exe -O1 "$tmp/module.o"
cat > "$tmp/signed_pointer_order.ir" <<'EOF'
ir 1
target riscv64-linux-lp64
func @compare(%left: ptr, %right: ptr) -> i32 {
entry:
  %result = cmp gt.s ptr %left, %right
  ret %result
}
EOF
reject 'unsupported comparison: gt.s' --emit=ir -O1 "$tmp/signed_pointer_order.ir"
sed 's/%dead_value = mul.wrap.i32/%dead_value = unknown.i32/' tests/ir/optimize.ir > "$tmp/bad.ir"
reject 'target lacks arithmetic rule: unknown.i32' --emit=ir -O1 "$tmp/bad.ir"
sed 's/store i32 %slot, 123/store i32 %undefined, 123/' tests/ir/optimize.ir > "$tmp/bad.ir"
reject 'undefined SSA value: undefined' --emit=ir -O1 "$tmp/bad.ir"

refuse()
{
    expected=$1
    shift
    if "$ccx" "$@" 2>"$tmp/error"; then exit 1; fi
    grep -q "$expected" "$tmp/error"
}

# Outputs replace the destination through a sibling temporary file. macOS keeps code
# signatures per file, so rewriting an executable that already ran can kill its next launch.
printf 'module t.large;\nint table[65536] = {42};\nint main(void) { return table[0]; }\n' > "$tmp/large.ccx"
previous=
for target in aarch64-macos-lp64 x86-64-macos-lp64 riscv64-linux-lp64; do
    for round in 1 2 3; do
        for fixture in "$tmp/large.ccx" "$tmp/constant.ccx"; do
            "$ccx" --target="$target" --emit=exe "$fixture" -o "$tmp/replaced"
            run_target "$target" "$tmp/replaced"
            inode=$(ls -i "$tmp/replaced" | awk '{print $1}')
            test "$inode" != "$previous"
            previous=$inode
        done
    done
done
(umask 022; "$ccx" --emit=ir "$tmp/constant.ccx" -o "$tmp/mode.ir")
(umask 077; "$ccx" --emit=obj "$tmp/constant.ccx" -o "$tmp/mode.o"; "$ccx" --emit=exe "$tmp/constant.ccx" -o "$tmp/replaced")
test "$(ls -ld "$tmp/mode.ir" | cut -c1-10)" = -rw-r--r--
test "$(ls -ld "$tmp/mode.o" | cut -c1-10)" = -rw-------
test "$(ls -ld "$tmp/replaced" | cut -c1-10)" = -rwxr-xr-x
mkdir "$tmp/directory_output"
refuse 'cannot write output' --emit=exe "$tmp/constant.ccx" -o "$tmp/directory_output"
if [ "$(id -u)" -ne 0 ]; then
    mkdir "$tmp/read_only"
    chmod 555 "$tmp/read_only"
    refuse 'cannot open output' --emit=exe "$tmp/constant.ccx" -o "$tmp/read_only/test"
    test -z "$(ls -A "$tmp/read_only")"
    chmod 755 "$tmp/read_only"
fi
"$ccx" --emit=exe "$tmp/constant.ccx" -o /dev/null
test -c /dev/null

# Outputs may not name an input or another output, compared after lexical normalization.
cp "$tmp/constant.ccx" "$tmp/victim.ccx"
for output in "$tmp/victim.ccx" "$tmp/./victim.ccx" "$tmp//victim.ccx" "$tmp/directory_output/../victim.ccx"; do
    refuse 'output path matches input' --emit=exe "$tmp/victim.ccx" -o "$output"
done
cmp "$tmp/constant.ccx" "$tmp/victim.ccx"
cp targets/riscv64-linux-lp64.target "$tmp/rv64.target"
refuse 'output path matches input' --target-file="$tmp/rv64.target" --emit=exe "$tmp/constant.ccx" -o "$tmp/./rv64.target"
cmp targets/riscv64-linux-lp64.target "$tmp/rv64.target"
refuse 'output path matches input' --emit=exe --coverage-map="$tmp/./victim.ccx" "$tmp/victim.ccx" -o "$tmp/covered"
refuse 'coverage map path matches executable output' --emit=exe --coverage-map="$tmp//covered" "$tmp/victim.ccx" -o "$tmp/covered"
refuse 'unsupported or duplicate argument' --emit=exe --emit=ir "$tmp/constant.ccx" -o "$tmp/twice"
test ! -e "$tmp/covered" && test ! -e "$tmp/twice"
cp "$tmp/module.ccx" "$tmp/module.orig"
refuse 'statistics path matches output' build "$tmp/build.ccx" -o "$tmp/./aliased" --stats="$tmp/aliased"
refuse 'coverage map path matches another output' build "$tmp/build.ccx" --coverage-map="$tmp//aliased" -o "$tmp/aliased"
refuse 'output path matches input' build "$tmp/build.ccx" -o "$tmp/./module.ccx"
refuse 'output path matches input' build "$tmp/build.ccx" -o "$tmp/build.ccx"
refuse 'output path matches input' build "$tmp/build.ccx" --emit=host-c -o "$tmp/module.ccx"
refuse 'output path matches input' build "$tmp/build.ccx" --stats="$tmp/module.ccx" -o "$tmp/aliased"
test ! -e "$tmp/aliased"
cmp "$tmp/module.ccx" "$tmp/module.orig"

# A cache directory is created with its parents, and a path that cannot be one fails.
"$ccx" build "$tmp/build.ccx" --cache-dir="$tmp/nested/cache/dir" --stats="$tmp/stats" -o "$tmp/nested_cold"
grep -q '^generated 1$' "$tmp/stats"
"$ccx" build "$tmp/build.ccx" --cache-dir="$tmp/nested/cache/dir/" --stats="$tmp/stats" -o "$tmp/nested_warm"
grep -q '^reused 1$' "$tmp/stats"
cmp "$tmp/nested_cold" "$tmp/nested_warm"
test "$(ls -ld "$tmp/nested/cache/dir" | cut -c1-10)" = drwx------
for cache in "$tmp/victim.ccx" "$tmp/victim.ccx/below"; do
    refuse 'cannot create directory' build "$tmp/build.ccx" --cache-dir="$cache" -o "$tmp/uncached"
    test ! -e "$tmp/uncached"
done
test -z "$(find "$tmp" -name '*.tmp.*')"
