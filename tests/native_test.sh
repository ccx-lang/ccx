#!/bin/sh
set -eu

ccx=$1
. tests/runner.sh
runner=
runnable=1
# CCX_NATIVE_TARGET selects a Linux target instead of the host's own. A matching Linux host runs
# its programs directly; other hosts use the runner from tests/runner.sh.
case "${CCX_NATIVE_TARGET:-}" in
    '') native_machine= ;;
    riscv64-linux-lp64) native_machine=riscv64 ;;
    aarch64-linux-lp64) native_machine=aarch64 ;;
    x86-64-linux-lp64) native_machine=x86_64 ;;
    *)
        printf 'native_test.sh: unsupported CCX_NATIVE_TARGET: %s\n' "$CCX_NATIVE_TARGET" >&2
        exit 1
        ;;
esac
if [ -n "$native_machine" ]; then
    target=targets/$CCX_NATIVE_TARGET.target
    if find_linux_runner "$native_machine"; then runner=$linux_runner; else runnable=0; fi
else
    case "$(uname -s):$(uname -m)" in
        Darwin:arm64) target=targets/aarch64-macos-lp64.target ;;
        Darwin:x86_64) target=targets/x86-64-macos-lp64.target ;;
        Linux:aarch64) target=targets/aarch64-linux-lp64.target ;;
        Linux:x86_64) target=targets/x86-64-linux-lp64.target ;;
        *)
            target=targets/riscv64-linux-lp64.target
            if find_linux_runner riscv64; then runner=$linux_runner; else runnable=0; fi
            ;;
    esac
fi

fail() {
    printf 'native_test.sh: %s\n' "$1" >&2
    if [ -n "${result:-}" ]; then
        printf '%s\n' "$result" >&2
    fi
    exit 1
}

# Runs `ccx test` with the given arguments and requires exit status $1. The output is in $result.
expect_status() {
    want=$1
    shift
    status=0
    result=$("$ccx" test "$@" 2>&1) || status=$?
    [ "$status" -eq "$want" ] || fail "expected status $want, got $status: ccx test $*"
}

expect_text() {
    case "$result" in
        *"$1"*) ;;
        *) fail "missing: $1" ;;
    esac
}

# A process that has exited but is not yet reaped counts as gone.
alive() {
    kill -0 "$1" 2>/dev/null || return 1
    case "$(ps -o stat= -p "$1" 2>/dev/null || true)" in
        Z*) return 1 ;;
    esac
    return 0
}

reject_text() {
    case "$result" in
        *"$1"*) fail "unexpected: $1" ;;
    esac
}

# Filters match the full test name. Without wildcards the pattern must equal the name.
expect_status 0 tests/native/bytes.build --list --filter='*compar*'
[ "$result" = tests.bytes::compares_bytes ] || fail "wildcard filter"
expect_status 0 tests/native/bytes.build --list --filter=tests.bytes::moves_overlapping_bytes
[ "$result" = tests.bytes::moves_overlapping_bytes ] || fail "exact filter"
expect_status 0 tests/native/bytes.build --list --filter='tests.bytes::?ompares_*'
[ "$result" = tests.bytes::compares_bytes ] || fail "single-character wildcard"
expect_status 2 tests/native/bytes.build --list --filter=compar
expect_text "no tests match the filter: compar"
expect_status 2 tests/native/bytes.build --list --unknown-option
expect_text "unsupported or duplicate test option"
expect_status 2 tests/native/bytes.build --timeout-multiplier=2
expect_text "mutation controls require --mutate execution"
expect_status 2 tests/native/bytes.build --mutate --timeout-multiplier=1001
expect_text "integer outside permitted range"
# --jobs sets how many test processes run at the same time, from 1 to 64.
expect_status 0 tests/native/bytes.build --list --jobs=64 --filter=tests.bytes::compares_bytes
expect_status 2 tests/native/bytes.build --list --jobs=0
expect_text "invalid number of test jobs: --jobs=0"
expect_status 2 tests/native/bytes.build --list --jobs=65
expect_text "integer outside permitted range"
expect_status 2 tests/native/bytes.build --list --jobs=2 --jobs=2
expect_text "unsupported or duplicate test option: --jobs=2"
expect_status 2 tests/native/bytes.build --mutate -O1
expect_text "-O1 requires ordinary test execution"
expect_status 2 tests/native/bytes.build --coverage-map=unused.map -O1
expect_text "-O1 requires ordinary test execution"
expect_status 2 tests/native/bytes.build --list -O1
expect_text "-O1 requires ordinary test execution"
expect_status 2 tests/native/bytes.build -O0 -O1
expect_text "duplicate optimization option"
if [ "$runnable" = 0 ]; then
    exit 0
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

run_tests() {
    if [ -n "$runner" ]; then
        "$ccx" test "$@" --target-file="$target" --runner="$runner"
    else
        "$ccx" test "$@" --target-file="$target"
    fi
}

# Like expect_status, with the target and runner of this host.
expect_run() {
    want=$1
    shift
    if [ -n "$runner" ]; then
        expect_status "$want" "$@" --target-file="$target" --runner="$runner"
    else
        expect_status "$want" "$@" --target-file="$target"
    fi
}

expect_same_optimized_results() {
    expected_status=$1
    shift
    expect_run "$expected_status" "$@" -O0
    unoptimized=$(printf '%s\n' "$result" | grep -E '^(PASS |FAIL |ERROR |Result:)')
    expect_run "$expected_status" "$@" -O1
    optimized=$(printf '%s\n' "$result" | grep -E '^(PASS |FAIL |ERROR |Result:)')
    [ "$optimized" = "$unoptimized" ] || fail "optimized test results differ: $*"
}

# In this fixture -O1 promotes the locals and folds the addition. Test results alone
# would also match if the driver silently compiled the suite at -O0.
cat > "$work/optimization.ccx" <<'SOURCE'
module tests.optimization;

static int sum(void)
{
    int left = 7;
    int right = 5;
    return left + right;
}

#test
void folds_addition(void)
{
    assert(sum() == 12);
}
SOURCE
cat > "$work/optimization.build" <<MANIFEST
module tests.optimization $work/optimization.ccx
test tests.optimization
MANIFEST

expect_run 0 "$work/optimization.build" -O0
report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
cp "$report/suite" "$work/unoptimized-suite"
expect_run 0 "$work/optimization.build" -O0
report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
cmp -s "$work/unoptimized-suite" "$report/suite" || fail "-O0 must produce identical test binaries"
expect_run 0 "$work/optimization.build" -O1
expect_text "PASS tests.optimization::folds_addition"
report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
comparison=0
cmp -s "$work/unoptimized-suite" "$report/suite" || comparison=$?
[ "$comparison" -eq 1 ] || fail "-O1 must change the optimization fixture's test binary"

for manifest in tests/native/*.build tests/native/ir/*.build tests/native/support/*.build; do
    expect_same_optimized_results 0 "$manifest"
done
sh tests/test_source.sh "$ccx" "$target" "$runner"

expect_run 0 tests/native/lexer.build
expect_text "PASS tests.lexer::rejects_unterminated_comment"
expect_text "PASS tests.lexer::selects_integer_literals_for_target_long_size"
expect_text "Result: 4 passed, 0 failed, 0 errors"
run_tests tests/native/lexer.build --mutate --min-mutation-score=100
result=$(run_tests tests/native/bytes.build --mutate --min-mutation-score=75)
case "$result" in
    *"Mutation binaries: 1"*"Mutation score: 75% (3 killed, 1 survived, 0 uncovered, 0 errors)"*) ;;
    *) fail "bytes mutation score" ;;
esac
result=$(run_tests tests/native/bytes.build --mutate --mutation-batch-size=2 --min-mutation-score=75)
case "$result" in
    *"Mutation binaries: 2"*"Mutation score: 75% (3 killed, 1 survived, 0 uncovered, 0 errors)"*) ;;
    *) fail "split bytes mutation score" ;;
esac
report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
test -f "$report/mutation.log"
test -x "$report/batch-1/suite"
test -x "$report/batch-2/suite"

run_program() {
    if [ -n "$runner" ]; then
        "$runner" "$@"
    else
        "$@"
    fi
}

mutation_rows() {
    printf '%s\n' "$1" | grep -E '^(KILLED|SURVIVED|UNCOVERED|ERROR) [0-9]' || true
}

# A mutation.log without the times of its rows and its Time: line, which vary between runs.
untimed() {
    sed -e 's/ \[[0-9]* ms\]$//' -e 's/^Time: .*//' "$1"
}

expect_rows() {
    for expected in "$@"; do
        if ! printf '%s\n' "$result" | grep -Eq "$expected"; then
            printf 'missing mutation row: %s\n%s\n' "$expected" "$result" >&2
            exit 1
        fi
    done
}

# Each new operator group kills its mutants; the survivors show what the assertions miss.
result=$(run_tests tests/native/operators.build --mutate)
case "$result" in
    *"Mutation binaries: 1"*"Mutation score: 90% (28 killed, 3 survived, 0 uncovered, 0 errors)"*) ;;
    *) printf '%s\n' "$result" >&2; exit 1 ;;
esac
expect_rows '::scale shl\.i32 -> shr\.u\.i32 by ' '::halve shr\.s\.i32 -> shl\.i32 by ' \
    '^SURVIVED [0-9]+ .*::half shr\.u\.i32 -> shr\.s\.i32$' '::wrap3 rem\.s\.i32 -> div\.s\.i32 by ' \
    '::wrap4 rem\.u\.i32 -> div\.u\.i32 by ' '::negate negate -> drop negation by ' \
    '::invert complement -> drop complement by ' '::is_zero logical not -> drop logical not by ' \
    '::offset load @[a-z.]*origin -> 41 by ' '::step add\.wrap\.i32 2 -> add\.wrap\.i32 3 by ' \
    '^SURVIVED [0-9]+ .*::bounded lt\.s 10 -> lt\.s 9$' '::store_value store i32 -> delete by ' \
    '::store_counted call @[a-z.]*store_value -> delete by ' \
    '^SURVIVED [0-9]+ .*::store_counted call @[a-z.]*count_call -> delete$' \
    '::skip_first ret -> ret null by ' '::precedes lt\.u -> lt-or-equal by ' \
    '::widen add\.wrap\.i64 1 -> add\.wrap\.i64 2 by ' '::fill store i32 -> delete by '
# Division by zero or -1, out-of-range shift counts and deleting a call that fills a local are never generated.
case "$result" in
    *"div.s.i32 2 -> div.s.i32 0"*|*"shl.i32 31 -> shl.i32 32"*|*"fill call"*) printf '%s\n' "$result" >&2; exit 1 ;;
esac
all_rows=$(mutation_rows "$result")

# Batch 1 of the mutation-operator roadmap: early returns, forced conditions, case arms that never
# match, default call results, assigned values and parameters, and literals replaced by 1. Each
# group kills mutants; the survivors are explained in tests/native/operators_batch1.ccx.
result=$(run_tests tests/native/operators_batch1.build --mutate)
case "$result" in
    *"Mutation binaries: 1"*"Mutation score: 76% (30 killed, 9 survived, 0 uncovered, 0 errors)"*) ;;
    *) fail "batch 1 operator mutation score" ;;
esac
expect_rows '::count_call entry -> ret by ' '::twice entry -> ret -1 by ' '::label entry -> ret null by ' \
    '::clamp if -> always true by ' '::clamp if -> always false by ' '::pick \?: -> always false by ' \
    '::halvings loop -> always true by ' '::weight case 1 -> never matches by ' \
    '::sum_squares call @[a-z0-9_.]*square -> skip call, 0 by ' \
    '::sum_squares call @[a-z0-9_.]*square -> call, then 0 by ' \
    '::replace call @[a-z0-9_.]*remember -> skip call, 0 by ' '::add store i32 -> store 0 by ' \
    '::choose store ptr -> store null by ' '::offset_by parameter -> 0 by ' '::is_empty parameter -> null by ' \
    '::triple mul\.wrap\.i32 3 -> mul\.wrap\.i32 1 by ' '::from_base load @[a-z0-9_.]*base -> 1 by '
survived=$(printf '%s\n' "$result" | sed -n 's/^SURVIVED [0-9]* [^ ]* tests\.operators_batch1:://p' |
    sed 's/@[a-z0-9_.]*\.\([a-z_]*\) /@\1 /')
[ "$survived" = "is_positive entry -> ret 1
halvings if -> always false
weight case 3 -> never matches
sum_squares call @square -> skip call, 0
sum_squares call @square -> call, then 0
replace call @remember -> call, then 0
note store i32 -> store 0
offset_by parameter -> 0
low_bits and.i32 3 -> and.i32 1" ] || fail "batch 1 operator survivors"
# A literal return of the same value is no mutant, and constant_one does not repeat constant.
case "$result" in
    *"::one entry -> ret 1"*) fail "early return of the value already returned" ;;
esac
[ "$(printf '%s\n' "$result" | grep -c '::add_two add\.wrap\.i32 2 -> add\.wrap\.i32 1 ')" -eq 1 ] ||
    fail "constant_one repeats a constant mutant"

# Batch 2 of the mutation-operator roadmap: relational directions, the remaining arithmetic and
# bitwise replacements, negated truth values and boundaries moved by one. Each group kills mutants;
# the survivors are explained in tests/native/operators_batch2.ccx.
result=$(run_tests tests/native/operators_batch2.build --mutate)
case "$result" in
    *"Mutation binaries: 1"*"Mutation score: 82% (23 killed, 5 survived, 0 uncovered, 0 errors)"*) ;;
    *) fail "batch 2 operator mutation score" ;;
esac
expect_rows '::below lt\.s -> swap operands by ' '::above lt\.u -> swap operands by ' \
    '::at_most lt\.s -> swap operands by ' '::scaled mul\.wrap\.i32 -> div\.s\.i32 by ' \
    '::halved div\.s\.i32 -> rem\.s\.i32 by ' '::lowered sub\.wrap\.i32 -> div\.s\.i32 by ' \
    '::split sub\.wrap\.i32 -> div\.u\.i32 by ' '::rest rem\.s\.i32 -> mul\.wrap\.i32 by ' \
    '::rest rem\.s\.i32 -> add\.wrap\.i32 by ' '::masked and\.i32 -> xor\.i32 by ' '::toggled xor\.i32 -> and\.i32 by ' \
    '::ordered lt\.s -> negate by ' '::either \|\| -> negate by ' '::both && -> negate by ' \
    '::sum_first lt\.s -> left \+ 1 by ' '::sum_first subscript -> index \+ 1 by ' \
    '::sum_first subscript -> index - 1 by ' '::find subscript -> index \+ 1 by ' '::find ne -> right \+ 1 by ' \
    '::find ne -> right - 1 by '
survived=$(printf '%s\n' "$result" | sed -n 's/^SURVIVED [0-9]* [^ ]* tests\.operators_batch2:://p')
[ "$survived" = "at_least lt.s -> swap operands
sum add.wrap.i32 -> mul.wrap.i32
has_low_bits and.i32 -> xor.i32
record lt.s -> negate
find lt.s -> left + 1" ] || fail "batch 2 operator survivors"
# With constant also selected, x + 1 -> x * 1 would repeat x + 0.
case "$result" in
    *"::next add.wrap.i32 -> mul.wrap.i32"*) fail "arithmetic_extra repeats a constant mutant" ;;
esac

# Each logical replacement has one ID even when the replacement changes the shortcut's value.
result=$(run_tests tests/native/operators_batch3.build --mutate)
expect_text "Mutation binaries: 1"
expect_text "Mutation score: 80% (33 killed, 8 survived, 0 uncovered, 0 errors)"
expect_rows '::both && -> ignore left by ' '::both && -> \|\| by ' '::both && -> ignore right by ' \
    '::either \|\| -> ignore left by ' '::either \|\| -> && by ' '::either \|\| -> ignore right by ' \
    '::same cbr -> swap successors by ' '::stops_at_one break -> continue by ' \
    '::stops_at_one if -> always false by ' '::switch_continue continue -> break by ' '::counts_second continue -> break by ' \
    '::counts_second continue -> fall through by ' '::absorb_and && -> \|\| by ' \
    '::absorb_or \|\| -> && by ' '::short_and && -> \|\| by ' '::short_or \|\| -> && by ' \
    '::neutral && -> \|\| by ' \
    '::word string -> empty string by ' \
    '::word string -> other string by '
reject_text "neutral && -> ignore right"
reject_text "neutral && -> ignore left"
reject_text "discarded && -> ignore right"
reject_text "stops_at_one break -> fall through"
reject_text "tail_continue continue -> fall through"
reject_text "absorb_and && -> ignore right"
reject_text "absorb_or || -> ignore right"
reject_text "short_and && -> ignore left"
reject_text "short_or || -> ignore left"
reject_text "short_and && -> ignore right"
reject_text "short_or || -> ignore right"
reject_text "absorb_and && -> ignore left"
reject_text "absorb_or || -> ignore left"
reject_text "blank string -> empty string"
reject_text "already_other string -> other string"
survived=$(printf '%s\n' "$result" | sed -n 's/^SURVIVED [0-9]* [^ ]* tests\.operators_batch3:://p')
[ "$survived" = "same && -> ignore left
same && -> ||
same && -> ignore right
right_effect && -> ignore left
right_effect && -> ignore right
stops_at_one loop -> always true
tail string -> empty string
tail string -> other string" ] || fail "batch 3 operator survivors"
batch3_rows=$(mutation_rows "$result")
result=$(run_tests tests/native/operators_batch3.build --mutate --mutation-batch-size=8)
expect_text "Mutation binaries: 6"
[ "$(mutation_rows "$result")" = "$batch3_rows" ] || fail "split batch 3 mutation rows"

# A test filter selects which tests run; mutant IDs and rows stay the same.
result=$(run_tests tests/native/operators.build --mutate --filter=tests.operators::deletions)
rows=$(mutation_rows "$result")
test "$(printf '%s\n' "$rows" | grep -c '')" -eq 4
printf '%s\n' "$rows" | grep -Fxq -e "$(printf '%s\n' "$all_rows" | grep '::store_value store i32 -> delete ')"
if printf '%s\n' "$rows" | grep -Fxvq -e "$all_rows"; then
    printf 'filtered rows differ:\n%s\n' "$rows" >&2
    exit 1
fi

windows_allocator_mutants=tests/native/windows.allocator-mutants

windows_batch_rows() {
    awk '
        FNR == NR { if ($0 !~ /^#/) alloc[$0] = 1; next }
        /^KILLED / { sub(/ by .*/, "") }
        {
            mutant = $0
            sub(/^[^ ]+ [^ ]+ /, "", mutant)
            if (mutant in alloc)
                sub(/^(KILLED|SURVIVED)/, "ALLOCATOR_DEPENDENT")
            print
        }
    ' "$windows_allocator_mutants" -
}

# Drops the reason after the killing test of each KILLED row. A mutant that reads or writes
# outside its objects can end in an assertion, a fault, the output limit or a timeout. Which one
# depends on the heap layout of its mutation binary and, under QEMU, on emulation speed.
without_reasons() {
    awk '
        /^KILLED / {
            by = index($0, " by ")
            reason = by ? index(substr($0, by + 4), " (") : 0
            if (reason)
                $0 = substr($0, 1, by + 2 + reason)
        }
        { print }
    '
}

# Splitting into batches keeps the ID, edit, verdict and killing test of every mutant; each binary
# rejects IDs of other batches.
for manifest in tests/native/*.build; do
    size=3
    case "$manifest" in
        tests/native/wasm.build) size=8 ;;
        tests/native/curated.build) size=40 ;;
        tests/native/data.build) size=10 ;;
        tests/native/windows.build) size=64 ;;
        # Its capacity batches and survivor rows are checked below.
        tests/native/encoding.build) continue ;;
    esac
    whole=$(run_tests "$manifest" --mutate || true)
    split=$(run_tests "$manifest" --mutate --mutation-batch-size="$size" || true)
    whole_rows=$(mutation_rows "$whole" | without_reasons)
    split_rows=$(mutation_rows "$split" | without_reasons)
    # PE/COFF mutations can corrupt the layout that later code reads. Batch placement can change
    # which test first fails and how it exits, while the ID, edit and verdict must agree.
    if [ "$manifest" = tests/native/windows.build ]; then
        # For the listed allocator-dependent edits, check their IDs and edits across batches
        # and retain their actual verdicts in each report.
        whole_rows=$(printf '%s\n' "$whole_rows" | windows_batch_rows)
        split_rows=$(printf '%s\n' "$split_rows" | windows_batch_rows)
    fi
    if [ "$whole_rows" != "$split_rows" ]; then
        printf 'batch split changed %s:\n%s\n%s\n' "$manifest" "$whole" "$split" >&2
        exit 1
    fi
done
result=$(run_tests tests/native/operators.build --mutate --mutation-batch-size=10)
case "$result" in
    *"Mutation binaries: 4"*"Mutation batch 1: IDs 1-10 (batch-1/suite)"*"Mutation batch 2: IDs 11-20 (batch-2/suite)"*) ;;
    *) printf '%s\n' "$result" >&2; exit 1 ;;
esac
report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
run_program "$report/batch-1/suite" 1 10 "$report/own-id"
run_program "$report/batch-1/suite" 1 0 "$report/baseline-id"
status=0
run_program "$report/batch-1/suite" 1 11 "$report/foreign-id" || status=$?
test "$status" -eq 125
status=0
run_program "$report/batch-2/suite" 1 10 "$report/foreign-id" || status=$?
test "$status" -eq 125

# Native counterparts of the curated host-source mutations. min-integer and immediate-upper-bound
# left tools/quality_gate.py for these rows; object-alignment stays there, its rows are approximate.
anchor() {
    awk -v line="$2" -v text="$3" -v offset="$4" \
        'index($0, line) { print NR ":" index($0, text) + offset; exit }' "$1"
}
result=$(run_tests tests/native/curated.build --mutate || true)
minimum=$(anchor src/parse.ccx 'return value == max ? min_i64 :' '?' 0)
upper=$(anchor src/target.ccx '&& value < top &&' 'value < top' 6)
rounding='(data->size + alignment - 1) & ~((types::size_t)alignment - 1)'
mask=$(anchor src/code.ccx "$rounding" '~(' 0)
addend=$(anchor src/code.ccx "$rounding" '+ alignment - 1)' 12)
expect_rows "^KILLED [0-9]+ src/parse\\.ccx:$minimum number load @[a-z.]*min_i64 -> -9223372036854775807 by " \
    "^KILLED [0-9]+ src/target\\.ccx:$upper [a-z.:]*fits lt\\.s -> lt-or-equal by " \
    "^KILLED [0-9]+ src/code\\.ccx:$mask code_data complement -> drop complement by " \
    "^KILLED [0-9]+ src/code\\.ccx:$addend code_data sub\\.wrap\\.i64 1 -> sub\\.wrap\\.i64 0 by "

# Batch 2: target encoding and data layout, with the checks that build/unit also runs. The test
# sources explain why each surviving mutant is equivalent; the lists below pin them by function.
survivors() {
    printf '%s\n' "$1" | sed -n 's/^SURVIVED [0-9]* [^ ]* //p' | sort
}
# Object validation already excludes an entry at the end of .text.
result=$(run_tests tests/native/bare_elf.build --mutate --min-mutation-score=90) || fail "bare ELF entry mutants"
expect_rows '^Baseline: 12 passed, 0 failed, 0 errors$' \
    '^Mutation score: 97% \(33 killed, 1 survived, 0 uncovered, 0 errors\)$' \
    'ccx\.elf::bare_range lt\.u -> lt-or-equal by ccx\.elf::accepts_touching_bare_ranges' \
    'ccx\.elf::bare_layout .* by ccx\.elf::requires_page_alignment_for_bare_segments' \
    ' code_rv64_virt_start sub\.wrap\.i64 -> add\.wrap\.i64 by tests\.bare_elf::emits_virt_startup'
[ "$(survivors "$result")" = 'elf_bare_image lt.u -> lt-or-equal' ] || fail "bare ELF entry survivor"

# Growth and the output limit have their existing survivors. The object copy
# mutant underallocates the text buffer but survives with these allocator sizes.
result=$(run_tests tests/native/wasm.build --mutate --min-mutation-score=96) || fail "WebAssembly lowering mutants"
expect_rows '^Baseline: 30 passed, 0 failed, 0 errors$' \
    '^Mutation score: 98% \(173 killed, 3 survived, 0 uncovered, 0 errors\)$' \
    'ccx\.wasm::frame_size .* by ccx\.wasm::lays_out_a_frame_that_fits_exactly' \
    'ccx\.wasm::same_function_type .* by ccx\.wasm::checks_each_part_of_a_linked_function_type' \
    'ccx\.wasm::resolve_exports .* by ccx\.wasm::resolves_public_and_private_exports_without_touching_extra_slots'
expected=$(sort <<'ROWS'
ccx.module.ccx.wasm.WasmBytes::append mul.wrap.i64 -> add.wrap.i64
ccx.module.ccx.wasm.WasmBytes::append sub.wrap.i64 -> add.wrap.i64
ccx.wasm::merge_object add.wrap.i64 -> sub.wrap.i64
ROWS
)
[ "$(survivors "$result")" = "$expected" ] || fail "WebAssembly lowering survivors"

result=$(run_tests tests/native/data.build --mutate --min-mutation-score=94) || fail "data layout mutants"
case "$result" in
    *"Mutation binaries: 1"*"Mutation score: 94% (36 killed, 2 survived, 0 uncovered, 0 errors)"*) ;;
    *) fail "data layout mutation score" ;;
esac
[ "$(survivors "$result")" = "$(printf '%s\n' 'code_data lt.u -> lt-or-equal' 'code_data lt.u -> lt-or-equal')" ] ||
    fail "data layout survivors"

# Require coverage of every candidate and pin the observed non-layout survivors separately
# from the eight reviewed equivalent PE layout mutations.
result=$(run_tests tests/native/windows.build --mutate --min-mutation-score=81) || fail "Windows object and image mutants"
expect_rows '^Baseline: 29 passed, 0 failed, 0 errors$' \
    '^Mutation score: [0-9]+% \([0-9]+ killed, [0-9]+ survived, 0 uncovered, 0 errors\)$' \
    '^KILLED [0-9]+ .* code_byval_indirect and\.i32 -> or\.i32 by tests\.windows::passes_only_scalar_sized_win64_aggregates_directly' \
    '^KILLED [0-9]+ .* ccx\.coff::section_header lt\.u -> lt-or-equal by tests\.windows::links_through_relocation_count_boundary' \
    '^KILLED [0-9]+ .* ccx\.pe::plan_parts lt\.s -> swap operands by tests\.windows::orders_grouped_sections_with_default_alignment' \
    '^KILLED [0-9]+ .* ccx\.pe::write_base_relocs .* by tests\.windows::groups_unsorted_base_relocations_by_page' \
    '^KILLED [0-9]+ .* ccx\.pe::plan_imports mul\.wrap\.i32 20 -> mul\.wrap\.i32 0 by ' \
    '^KILLED [0-9]+ .* ccx\.pe::apply_relocation lt\.u -> swap operands by tests\.windows::rejects_overlapping_relocations' \
    '^KILLED [0-9]+ .* ccx\.pe::apply_relocation cbr -> swap successors by tests\.windows::accepts_both_signed_limits_for_relative_relocations' \
    '^KILLED [0-9]+ .* by tests\.windows::rejects_pc_relative_overflow \(stderr did not contain COFF PC-relative relocation is out of range\)'

layout='^ccx[.]pe::(plan_image|plan_imports|write_entry|write_headers|write_imports|directory)$'
printf '%s\n' "$result" | awk -v layout="$layout" '
    $4 ~ layout && $1 == "KILLED" { ++killed }
    $4 ~ layout && ($1 == "KILLED" || $1 == "SURVIVED" || $1 == "UNCOVERED") { ++total }
    END { exit !(total > 0 && 100 * killed >= 95 * total) }
' || fail "PE image-layout mutation score below 95%"
expected=$(LC_ALL=C sort <<'ROWS'
ccx.pe::plan_image lt.u 4096 -> lt.u 0
ccx.pe::plan_image lt.u 4096 -> lt.u 4095
ccx.pe::plan_image lt.u 4096 -> lt.u 4097
ccx.pe::plan_image lt.u 67108864 -> lt.u 67108863
ccx.pe::plan_image lt.u 67108864 -> lt.u 67108865
ccx.pe::plan_image lt.u 67108864 -> lt.u 67108865
ccx.pe::write_entry div.s.i32 40 -> div.s.i32 41
ccx.pe::write_entry div.s.i32 8 -> div.s.i32 7
ROWS
)
actual=$(printf '%s\n' "$result" | awk -v layout="$layout" '
    $1 == "SURVIVED" && $4 ~ layout { sub(/^[^ ]+ [^ ]+ [^ ]+ /, ""); print }
' | LC_ALL=C sort)
[ "$actual" = "$expected" ] || fail "PE image-layout equivalent mutations differ"
windows_rows=$(mutation_rows "$result" | windows_batch_rows)
actual=$(printf '%s\n' "$windows_rows" | awk -v layout="$layout" '
    $1 == "SURVIVED" && $4 !~ layout { sub(/^[^ ]+ [^ ]+ /, ""); print }
' | LC_ALL=C sort)
[ "$actual" = "$(sed '/^#/d' tests/native/windows.mutation-baseline)" ] || fail "Windows PE/COFF survivor baseline differs"
actual=$(printf '%s\n' "$windows_rows" | sed -n 's/^ALLOCATOR_DEPENDENT [0-9]* //p' | LC_ALL=C sort)
[ "$actual" = "$(sed '/^#/d' "$windows_allocator_mutants")" ] || fail "Windows allocator-dependent mutations differ"

result=$(run_tests tests/native/encoding.build --mutate --min-mutation-score=95) || fail "encoding mutants"
case "$result" in
    *"Mutation binaries: 5"*"Mutation score: 95% (421 killed, 18 survived, 0 uncovered, 0 errors)"*) ;;
    *) fail "encoding mutation score" ;;
esac
expected=$(sort <<'ROWS'
ccx.target::encode_step lt.u -> lt-or-equal
ccx.target::encode_step shr.u.i64 -> shr.s.i64
ccx.target::import_rules add.wrap.i64 -> sub.wrap.i64
ccx.target::instruction_id lt.u -> lt-or-equal
ccx.target::parse_instruction sub.wrap.i32 -> add.wrap.i32
ccx.target::parse_instruction sub.wrap.i32 -> add.wrap.i32
ccx.target::parse_instruction sub.wrap.i32 -> add.wrap.i32
ccx.target::read_elf_relocations add.wrap.i64 -> sub.wrap.i64
ccx.target::read_elf_relocations lt.u -> lt-or-equal
ccx.target::rule_inputs lt.u -> lt-or-equal
ccx.target::rule_inputs lt.u -> lt-or-equal
ccx.target::step_fits lt.u -> lt-or-equal
ccx.target::validate_rules logical not -> drop logical not
ccx.target::validate_rules lt.u -> lt-or-equal
ccx.target::validate_rules lt.u -> lt-or-equal
put_le shr.u.i64 -> shr.s.i64
target_fits lt.u -> lt-or-equal
target_parse_imports lt.u -> lt-or-equal
ROWS
)
[ "$(survivors "$result")" = "$expected" ] || fail "encoding survivors"
expect_rows "^KILLED [0-9]+ src/target\\.ccx:$upper [a-z.:]*fits lt\\.s -> lt-or-equal by tests\\.encoding::" \
    ' ccx\.target::validate_rules logical not -> drop logical not by tests\.encoding::rejects_elf_target_without_exit' \
    ' target_rule ret -> ret null by ' ' put_le add\.wrap\.i32 1 -> add\.wrap\.i32 2 by '
# The loop counter of put_le no longer becomes `i + 0`, which only a timeout could kill.
reject_text 'put_le add.wrap.i32 1 -> add.wrap.i32 0'

# A batch needs space for its original literal and both zero-padded replacements.
cat > "$work/string_capacity.build" <<MANIFEST
target $target
module tests.string_capacity $work/string_capacity.ccx
test tests.string_capacity
MANIFEST
write_string_capacity_fixture() {
    {
        printf '%s\n' 'module tests.string_capacity;'
        printf '%s' 'static const char *payload(void) { return "'
        awk -v size="$1" 'BEGIN { for (i = 0; i < size; ++i) printf "a" }'
        printf '%s\n' '"; }'
        cat <<'SOURCE'
#test
#mutate[payload, string]
void checks_payload(void) { assert(payload()[0] == 'a'); }
SOURCE
    } > "$work/string_capacity.ccx"
}
write_string_capacity_fixture 750000
expect_run 0 "$work/string_capacity.build" --mutate
expect_text "Mutation binaries: 2"
expect_text "Mutation score: 100% (2 killed, 0 survived, 0 uncovered, 0 errors)"
string_capacity_rows=$(mutation_rows "$result")
expect_run 0 "$work/string_capacity.build" --mutate --mutation-batch-size=1
[ "$(mutation_rows "$result")" = "$string_capacity_rows" ] || fail "string capacity changed mutation IDs or results"
write_string_capacity_fixture 1100000
expect_run 0 "$work/string_capacity.build"
expect_run 2 "$work/string_capacity.build" --mutate
expect_text "string_capacity.ccx:2:"
expect_text "mutation string object exceeds available read-only section capacity"

# Platform helpers that leave the test process or write to its standard output.
cat > "$work/process_linux.ccx" <<'SOURCE'
module tests.process_linux;

import target.linux as linux;

extern "C" long __ccx_syscall6(long a, long b, long c, long d, long e, long f, long number);

export void leave(int status)
{
    for (;;)
        __ccx_syscall6(status, 0, 0, 0, 0, 0, linux::SYS_EXIT);
}

export void say(const char *text, unsigned long size)
{
    __ccx_syscall6(1, (long)text, (long)size, 0, 0, 0, linux::SYS_WRITE);
}

export void complain(const char *text, unsigned long size)
{
    __ccx_syscall6(2, (long)text, (long)size, 0, 0, 0, linux::SYS_WRITE);
}

export void pause(long milliseconds)
{
    long time[2];
    time[0] = milliseconds / 1000;
    time[1] = milliseconds % 1000 * 1000000;
    __ccx_syscall6((long)time, 0, 0, 0, 0, 0, linux::SYS_NANOSLEEP);
}
SOURCE
cat > "$work/process_macos.ccx" <<'SOURCE'
module tests.process_macos;

extern "C" _Noreturn void exit(int status);
extern "C" long write(int fd, const void *bytes, unsigned long size);

export void leave(int status)
{
    exit(status);
}

export void say(const char *text, unsigned long size)
{
    write(1, text, size);
}

export void complain(const char *text, unsigned long size)
{
    write(2, text, size);
}

typedef struct { long seconds; long nanoseconds; } Time;
extern "C" int nanosleep(const Time *request, Time *remaining);

export void pause(long milliseconds)
{
    Time time;
    time.seconds = milliseconds / 1000;
    time.nanoseconds = milliseconds % 1000 * 1000000;
    nanosleep(&time, 0);
}
SOURCE
cat > "$work/suite.ccx" <<'SOURCE'
module tests.runner;
#config[target.os == "linux"]
import tests.process_linux as process;
#config[target.os == "macos"]
import tests.process_macos as process;

static int state;
static int *nowhere;

#test
void isolated_writer(void) {
    assert(state++ == 0);
    assert(state == 1);
}

#test
void isolated_reader(void) {
    assert(state == 0);
}

#test
void fails(void) {
    assert(2 + 2 == 5);
}

#test
void loops(void) {
    for (;;) {}
}

#test
void loops_again(void) {
    for (;;) {}
}

#test
void exits_early(void) {
    process::leave(0);
}

#test
void exits_three(void) {
    process::leave(3);
}

#test
void crashes(void) {
    *nowhere = 1;
}

#test[exit=3]
void expects_exit(void) {
    process::leave(3);
}

#test[exit = 1 + 2]
void expects_exit_but_returns(void) {
}

#test[exit=3]
void expects_exit_but_crashes(void) {
    *nowhere = 1;
}

static void check_positive(int value) {
    assert(value > 0);
}

#test
void fails_in_helper(void) {
    check_positive(-1);
    assert(0 == 1);
}

#test
void writes_output(void) {
    process::say("captured by the runner\n", 23);
    check_positive(1);
}

static int add(int a, int b) {
    return a + b;
}

static int below(int value) {
    return value < 7;
}

/* Publish this function so the suite can check a mutant that no test reaches. */
export int unused(int value) {
    return value == 0;
}

#test
#mutate[add, arithmetic]
#mutate[below, comparison]
#mutate[unused, comparison]
void detects_mutations(void) {
    assert(add(7, 5) == 12);
    assert(below(6));
}

static int masked(int left, int right) {
    return left & right;
}

static int choose(int value) {
    if (value > 0)
        return 5;
    return 9;
}

#test
#mutate[masked, bitwise]
#mutate[choose, branch, return]
void detects_control_mutations(void) {
    assert(masked(6, 3) == 2);
    assert(choose(1) == 5);
    assert(choose(0) == 9);
}

static long count_to(long limit) {
    long count = 0;
    while (count < limit)
        count++;
    return count;
}

static int load(int *pointer, int skip) {
    if (skip == 0)
        return 0;
    return *pointer;
}

static int limited(int value) {
    if (value > 9)
        process::leave(1);
    return value;
}

#test
#mutate[count_to, arithmetic]
void mutant_hangs(void) {
    assert(count_to(3) == 3);
}

#test
#mutate[load, comparison]
void mutant_crashes(void) {
    assert(load(0, 0) == 0);
}

#test
#mutate[limited, comparison]
void mutant_exits(void) {
    assert(limited(9) == 9);
}

/* The mutant sleeps 400 ms: longer than its derived time limit, shorter than the confirming run. */
static long slow_delay(long base) {
    return base * 400;
}

#test
#mutate[slow_delay, arithmetic]
void slow_mutant_survives(void) {
    process::pause(slow_delay(0));
}

/* Each test kills the mutant `a + b` -> `a - b` only when b is not 0. */
static int mix(int a, int b) {
    int sum = a + b;
    return sum * 3;
}

#test
#mutate[mix, arithmetic]
void first_checks_product(void) {
    assert(mix(2, 0) == 6);
}

#test
#mutate[mix, arithmetic]
void second_checks_sum(void) {
    assert(mix(2, 1) == 9);
}

static int doubling(int rounds) {
    int i, total = 1;
    for (i = 0; i < rounds; i = i + 1)
        total = total * 2;
    return total;
}

static int step(int value) {
    return value * 2 + 1;
}

static int keep_low(int rounds, int value) {
    int i;
    for (i = 0; i < rounds; i = i + 1)
        value = value & 0;
    return value & 0;
}

#test
#mutate[doubling, constant]
#mutate[step, constant]
#mutate[keep_low, bitwise]
void skips_identities_in_loops(void) {
    assert(doubling(3) == 8);
    assert(step(1) == 3);
    assert(keep_low(0, 5) == 0);
}
SOURCE
cat > "$work/suite.build" <<MANIFEST
module tests.runner $work/suite.ccx
module tests.process_linux $work/process_linux.ccx
module tests.process_macos $work/process_macos.ccx
test tests.runner
MANIFEST
cat > "$work/diagnostics.ccx" <<'SOURCE'
module tests.diagnostics;
#config[target.os == "linux"]
import tests.process_linux as process;
#config[target.os == "macos"]
import tests.process_macos as process;

static const char *diagnostic(int expected) {
    if (expected)
        return "compiler: expected text\n";
    return "compiler: different text\n";
}

#test[exit=3, stderr="expected text\n"]
#mutate[diagnostic, branch]
void matches_stderr(void) {
    process::complain(diagnostic(1), sizeof "compiler: expected text\n" - 1);
    process::leave(3);
}

#test[exit=3, stderr="expected text"]
void rejects_different_stderr(void) {
    process::complain("different text", sizeof "different text" - 1);
    process::leave(3);
}

#test[exit=3, stderr="expected text"]
void ignores_stdout(void) {
    process::say("expected text", sizeof "expected text" - 1);
    process::leave(3);
}
SOURCE
cat > "$work/diagnostics.build" <<MANIFEST
module tests.diagnostics $work/diagnostics.ccx
module tests.process_linux $work/process_linux.ccx
module tests.process_macos $work/process_macos.ccx
test tests.diagnostics
MANIFEST
expect_same_optimized_results 1 "$work/diagnostics.build"
expect_text "PASS tests.diagnostics::matches_stderr"
expect_text "FAIL tests.diagnostics::rejects_different_stderr (stderr did not contain expected text)"
expect_text "FAIL tests.diagnostics::ignores_stdout (stderr did not contain expected text)"
expect_run 0 "$work/diagnostics.build" --filter='*matches_stderr' --mutate --min-mutation-score=100
expect_text "by tests.diagnostics::matches_stderr (stderr did not contain expected text"
expect_text "Mutation score: 100% (1 killed, 0 survived, 0 uncovered, 0 errors)"

expect_run 0 "$work/suite.build" --filter='tests.runner::isolated_*'
expect_text "Result: 2 passed, 0 failed, 0 errors"
expect_same_optimized_results 1 "$work/suite.build" --filter=tests.runner::fails
expect_text "assertion failed: 2 + 2 == 5"

# Exit status, signals and timeouts fail a test; #test[exit=N] expects the process to exit with N.
expect_run 1 "$work/suite.build" --filter='tests.runner::loops' --timeout-ms=1000
expect_text "FAIL tests.runner::loops (timeout)"
expect_run 1 "$work/suite.build" --filter='tests.runner::e*' --jobs=1
expect_text "FAIL tests.runner::exits_early (exited before the test returned)"
expect_text "FAIL tests.runner::exits_three (exit 3)"
expect_text "PASS tests.runner::expects_exit"
expect_text "FAIL tests.runner::expects_exit_but_returns (returned instead of exiting with status 3)"
expect_text "FAIL tests.runner::expects_exit_but_crashes (signal "
expect_text "Result: 1 passed, 4 failed, 0 errors"
# Tests that run at the same time are still reported in their order.
sequential=$(printf '%s\n' "$result" | sed 1d)
expect_run 1 "$work/suite.build" --filter='tests.runner::e*' --jobs=5
[ "$(printf '%s\n' "$result" | sed 1d)" = "$sequential" ] || fail "parallel test rows differ from --jobs=1"
expect_run 1 "$work/suite.build" --filter=tests.runner::crashes
expect_text "FAIL tests.runner::crashes (signal "

# An assertion in a helper function reports its own location and ends the test.
expect_run 1 "$work/suite.build" --filter=tests.runner::fails_in_helper
expect_text "assertion failed: value > 0"
reject_text "0 == 1"

# Each test's standard output goes to a file in the run directory, not between the result rows.
expect_run 0 "$work/suite.build" --filter=tests.runner::writes_output
reject_text "captured by the runner"
report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
grep -q "captured by the runner" "$report"/result-*-0.stdout || fail "captured standard output"
if ls "$report"/*.stderr > /dev/null 2>&1; then
    fail "empty output files are kept"
fi

# A runner that cannot start the test or leaves malformed outcome data is a harness error.
expect_status 2 "$work/suite.build" --target-file="$target" --filter=tests.runner::fails \
    --runner="$work/missing-runner"
expect_text "ERROR tests.runner::fails (the test program did not start: exit 127)"
cat > "$work/false-runner.sh" <<'SCRIPT'
#!/bin/sh
exit 0
SCRIPT
cat > "$work/junk-runner.sh" <<'SCRIPT'
#!/bin/sh
for last do :; done
printf 'junk' > "$last"
SCRIPT
chmod +x "$work/false-runner.sh" "$work/junk-runner.sh"
expect_status 2 "$work/suite.build" --target-file="$target" --filter=tests.runner::fails \
    --runner="$work/false-runner.sh"
expect_text "(the test program did not start: exit 0)"
expect_status 2 "$work/suite.build" --target-file="$target" --filter=tests.runner::fails \
    --runner="$work/junk-runner.sh"
expect_text "ERROR tests.runner::fails (the outcome data does not start with this test)"

if [ -z "$runner" ]; then
    # A timeout stops the whole process group, including descendants that ignore SIGTERM. The two
    # looping tests run at the same time, and each runner records the process it starts.
    cat > "$work/background-runner.sh" <<'SCRIPT'
#!/bin/sh
trap '' TERM
"$@" &
echo $! >> "$CCX_TEST_PID"
wait
SCRIPT
    chmod +x "$work/background-runner.sh"
    # Fails when a recorded test process is still alive, after killing it.
    reject_survivors() {
        survivors=0
        for pid in $(cat "$work/pid"); do
            if alive "$pid"; then
                kill -9 "$pid"
                survivors=1
            fi
        done
        [ "$survivors" -eq 0 ] || fail "$1"
    }
    rm -f "$work/pid"
    status=0
    CCX_TEST_PID=$work/pid "$ccx" test "$work/suite.build" --target-file="$target" --jobs=2 \
        --filter='tests.runner::loops*' --timeout-ms=2000 --runner="$work/background-runner.sh" > /dev/null || status=$?
    [ "$status" -eq 1 ] || fail "timeout with a background runner returned $status"
    [ "$(grep -c '' "$work/pid")" -eq 2 ] || fail "the looping tests did not both start"
    sleep 1
    reject_survivors "a timed-out test outlived its process group"

    # The driver has to stop both groups, including when its output pipe closes.
    for signal in TERM QUIT PIPE; do
        case $signal in
            TERM) expected=143 ;;
            QUIT) expected=131 ;;
            PIPE) expected=141 ;;
        esac
        rm -f "$work/pid"
        # A non-interactive shell can start background commands with SIGQUIT ignored.
        CCX_TEST_PID=$work/pid "${PYTHON:-python3}" -c '
import os, signal, sys
signal.signal(signal.SIGQUIT, signal.SIG_DFL)
signal.signal(signal.SIGPIPE, signal.SIG_DFL)
os.execvp(sys.argv[1], sys.argv[1:])
' "$ccx" test "$work/suite.build" --target-file="$target" --jobs=2 \
            --filter='tests.runner::loops*' --timeout-ms=60000 --runner="$work/background-runner.sh" > /dev/null &
        driver=$!
        tries=0
        while { [ ! -s "$work/pid" ] || [ "$(grep -c '' "$work/pid")" -lt 2 ]; } && [ "$tries" -lt 100 ]; do
            sleep 0.1
            tries=$((tries + 1))
        done
        sleep 0.2
        kill -"$signal" "$driver"
        status=0
        { wait "$driver" || status=$?; } 2>/dev/null
        [ "$status" -eq "$expected" ] || fail "ccx test returned $status after SIG$signal"
        [ "$(grep -c '' "$work/pid")" -eq 2 ] || fail "the looping tests did not both start"
        sleep 1
        reject_survivors "a test outlived the driver after SIG$signal"
    done

    # Test 1 starts ahead for mutant 2 and loops. The faster test detects mutant 1, takes
    # priority for mutant 2, and cancels the loop when it decides mutant 2.
    cat > "$work/speculation.ccx" <<'SOURCE'
module tests.speculation;
static int chosen(void) { return 7; }
#test
#mutate[chosen, return]
void may_loop(void)
{
    if (chosen() == 1)
        for (;;) {}
}
#test
#mutate[chosen, return]
void catches_both(void) { assert(chosen() == 7); }
SOURCE
    cat > "$work/speculation.build" <<MANIFEST
module tests.speculation $work/speculation.ccx
test tests.speculation
MANIFEST
    cat > "$work/speculation-runner.sh" <<'SCRIPT'
#!/bin/sh
case ${2:-}:${3:-} in
    1:1)
        if [ -z "${CCX_TEST_PID:-}" ]; then
            exec "$@"
        fi
        tries=0
        while [ ! -s "$CCX_TEST_PID" ] && [ "$tries" -lt 250 ]; do
            sleep 0.02
            tries=$((tries + 1))
        done
        test -s "$CCX_TEST_PID" || exit 1
        ;;
    1:2)
        trap 'echo timed-out > "$CCX_TEST_PID.term"' TERM
        "$@" &
        echo $! > "$CCX_TEST_PID"
        wait
        exit $?
        ;;
esac
exec "$@"
SCRIPT
    chmod +x "$work/speculation-runner.sh"
    expect_run 0 "$work/speculation.build" --mutate --jobs=1 --timeout-ms=8000 --timeout-multiplier=0 \
        --runner="$work/speculation-runner.sh"
    serial_rows=$(mutation_rows "$result")
    serial_report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
    rm -f "$work/pid"
    result=$(CCX_TEST_PID=$work/pid "$ccx" test "$work/speculation.build" --target-file="$target" \
        --mutate --jobs=2 --timeout-ms=8000 --timeout-multiplier=0 --runner="$work/speculation-runner.sh")
    [ "$serial_rows" = "$(mutation_rows "$result")" ] || fail "speculative cancellation changed verdicts"
    report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
    [ "$(untimed "$serial_report/mutation.log")" = "$(untimed "$report/mutation.log")" ] ||
        fail "speculative cancellation changed the mutation log"
    [ -s "$work/pid" ] && [ ! -e "$work/pid.term" ] || fail "speculative run did not start or ran to its timeout"
    sleep 0.1
    reject_survivors "a cancelled speculative run survived"

    # Prevent the linker from publishing the next executable. Preserve the completed batch.
    cat > "$work/batch-output-runner.sh" <<'SCRIPT'
#!/bin/sh
if [ "$#" -eq 1 ]; then
    case "$1" in
        */batch-1/suite) mkdir -p "${1%/batch-1/suite}/batch-2/suite" ;;
    esac
fi
exec "$@"
SCRIPT
    chmod +x "$work/batch-output-runner.sh"
    for jobs in 1 4; do
        expect_run 2 "$work/speculation.build" --mutate --jobs="$jobs" --mutation-batch-size=1 \
            --runner="$work/batch-output-runner.sh"
        expect_rows '::chosen ret -> ret 0 by tests.speculation::catches_both'
        reject_text "ret -> ret 1 by"
        report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
        grep -Fq 'chosen ret -> ret 0 by tests.speculation::catches_both' "$report/mutation.log" ||
            fail "batch 1 results were missing after a later link failure"
        if [ "$jobs" -eq 1 ]; then
            serial_rows=$(mutation_rows "$result")
        else
            [ "$serial_rows" = "$(mutation_rows "$result")" ] || fail "link failure changed completed verdicts"
        fi
    done

    # Hangs, crashes and exits of a mutant kill it with the reason; reach survives the crash. The
    # hang ends after the time limit derived from its baseline run and one confirming run with four
    # times that limit, long before --timeout-ms.
    expect_run 0 "$work/suite.build" --mutate --timeout-ms=60000 --min-mutation-score=100 \
        --filter='tests.runner::mutant_*'
    expect_text "by tests.runner::mutant_hangs (timeout)"
    expect_text "by tests.runner::mutant_crashes (signal "
    expect_text "by tests.runner::mutant_exits (exit 1)"
    expect_text "Mutation score: 100% (3 killed, 0 survived, 0 uncovered, 0 errors)"
    report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
    hang=$(sed -n 's/.* by tests\.runner::mutant_hangs (timeout) \[\([0-9]*\) ms\]$/\1/p' "$report/mutation.log")
    [ -n "$hang" ] && [ "$hang" -lt 10000 ] || fail "the hanging mutant took ${hang:-an unknown number of} ms"
    grep -q '^Mutant timeout: 10 times the baseline run, at least 200 ms, retried with 4 times that$' \
        "$report/mutation.log" || fail "mutation.log lacks the derived time limit"
    grep -q '^Time: .*; 1 runs retried after the derived timeout, 0 of them finished$' "$report/mutation.log" ||
        fail "the hanging mutant was not confirmed once"

    # A mutant that is only slower than its derived limit finishes in the confirming run and survives.
    expect_run 0 "$work/suite.build" --mutate --timeout-multiplier=1 --filter=tests.runner::slow_mutant_survives
    expect_text "Mutation score: 0% (0 killed, 1 survived, 0 uncovered, 0 errors)"
    report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
    grep -q '^Time: .*; 1 runs retried after the derived timeout, 1 of them finished$' "$report/mutation.log" ||
        fail "the slow mutant was not retried"
    # The confirming run keeps its own outcome file; Linux test programs create it exclusively.
    ls "$report"/result-*-*.retry > /dev/null 2>&1 || fail "the confirming run has no outcome file of its own"
    # --timeout-ms still bounds the confirming run. It bounds the baseline run as well, and on a
    # loaded macOS host the first start of a new test program can take longer than 300 ms. Only
    # such a run is repeated, up to three times in all.
    for attempt in 1 2 3; do
        status=0
        result=$(run_tests "$work/suite.build" --mutate --timeout-multiplier=1 --timeout-ms=300 \
            --filter=tests.runner::slow_mutant_survives 2>&1) || status=$?
        case "$status:$result" in
            0:*) break ;;
            *"ERROR tests.runner::slow_mutant_survives (the test program did not start: timeout)"*)
                [ "$attempt" -lt 3 ] || fail "the baseline run did not start within 300 ms three times" ;;
            *) fail "expected status 0, got $status: --timeout-ms=300 slow mutant" ;;
        esac
    done
    expect_text "slow_delay mul.wrap.i64 -> add.wrap.i64 by tests.runner::slow_mutant_survives (timeout)"

    # Runs of different functions' mutants, and runs that a function's next mutants will probably
    # need, take place at the same time. The verdicts, the deciding tests and the report repeat
    # those of --jobs=1 exactly, also where a guessed first test turns out wrong: only
    # second_weighs kills `a + b`, so it runs first for the later mutants of weigh.
    cat > "$work/parallel.ccx" <<'SOURCE'
module tests.parallel;
#config[target.os == "linux"]
import tests.process_linux as process;
#config[target.os == "macos"]
import tests.process_macos as process;

static int weigh(int a, int b) {
    int sum = a + b;
    return sum * 3 + (a ^ 3);
}

static int below(int value) {
    return value < 7;
}

static long count_to(long limit) {
    long count = 0;
    while (count < limit)
        count++;
    return count;
}

static int load(int *pointer, int skip) {
    if (skip == 0)
        return 0;
    return *pointer;
}

static int limited(int value) {
    if (value > 9)
        process::leave(1);
    return value;
}

#test
#mutate[weigh, arithmetic, bitwise]
#mutate[below, comparison]
void first_weighs(void) {
    assert(weigh(2, 0) == 7);
    assert(below(6));
}

#test
#mutate[weigh, arithmetic, bitwise]
#mutate[below, comparison]
void second_weighs(void) {
    assert(weigh(2, 1) == 10);
    assert(!below(7));
}

#test
#mutate[count_to, arithmetic]
void hangs(void) {
    assert(count_to(3) == 3);
}

#test
#mutate[load, comparison]
void crashes(void) {
    assert(load(0, 0) == 0);
}

#test
#mutate[limited, comparison]
void exits(void) {
    assert(limited(9) == 9);
}
SOURCE
    cat > "$work/parallel.build" <<MANIFEST
module tests.parallel $work/parallel.ccx
module tests.process_linux $work/process_linux.ccx
module tests.process_macos $work/process_macos.ccx
test tests.parallel
MANIFEST
    expect_run 0 "$work/parallel.build" --mutate --min-mutation-score=100 --jobs=1
    sequential=$result
    expect_text "Mutation score: 100% (8 killed, 0 survived, 0 uncovered, 0 errors)"
    expect_rows '::weigh add\.wrap\.i32 -> sub\.wrap\.i32 by tests\.parallel::second_weighs ' \
        '::weigh mul\.wrap\.i32 -> add\.wrap\.i32 by tests\.parallel::second_weighs ' \
        '::weigh xor\.i32 -> or\.i32 by tests\.parallel::second_weighs ' \
        '::below lt\.s -> lt-or-equal by tests\.parallel::second_weighs ' \
        '::count_to add\.wrap\.i64 -> sub\.wrap\.i64 by tests\.parallel::hangs \(timeout\)$' \
        '::load eq -> ne by tests\.parallel::crashes \(signal ' '::limited .* by tests\.parallel::exits \(exit 1\)$'
    [ "$(mutation_rows "$result" | grep -c '::weigh .* by tests\.parallel::second_weighs ')" -eq 4 ] ||
        fail "the mutants of weigh were not all killed by second_weighs first"
    first=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
    expect_run 0 "$work/parallel.build" --mutate --min-mutation-score=100 --jobs=4
    [ "$(printf '%s\n' "$result" | sed 1d)" = "$(printf '%s\n' "$sequential" | sed 1d)" ] ||
        fail "--jobs=4 changed the mutation results"
    second=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
    [ "$(untimed "$first/mutation.log")" = "$(untimed "$second/mutation.log")" ] ||
        fail "--jobs=4 changed mutation.log"
    grep -q '^Time: .* with 4 jobs, ' "$second/mutation.log" || fail "mutation.log lacks the number of jobs"

    # The first two mutant IDs must both start before either can run its test.
    mkdir "$work/mutant-rendezvous"
    cat > "$work/rendezvous-runner.sh" <<'SCRIPT'
#!/bin/sh
case ${3:-0} in
    1) peer=2 ;;
    2) peer=1 ;;
    *) exec "$@" ;;
esac
: > "$CCX_MUTANT_RENDEZVOUS/$3"
while [ ! -f "$CCX_MUTANT_RENDEZVOUS/$peer" ]; do
    sleep 0.02
done
exec "$@"
SCRIPT
    chmod +x "$work/rendezvous-runner.sh"
    CCX_MUTANT_RENDEZVOUS=$work/mutant-rendezvous expect_status 0 "$work/parallel.build" \
        --target-file="$target" --runner="$work/rendezvous-runner.sh" --filter='tests.parallel::*weighs' \
        --mutate --min-mutation-score=100 --jobs=2 --timeout-multiplier=0 --timeout-ms=10000
    expect_text "Mutation score: 100% (5 killed, 0 survived, 0 uncovered, 0 errors)"
    [ -f "$work/mutant-rendezvous/1" ] && [ -f "$work/mutant-rendezvous/2" ] ||
        fail "the mutation runs did not overlap"
fi

# The test that last killed a mutant of a function runs first for the next mutant of that function.
result=$(run_tests "$work/suite.build" --filter='tests.runner::*_checks_*' --mutate --min-mutation-score=100)
expect_rows '::mix add\.wrap\.i32 -> sub\.wrap\.i32 by tests\.runner::second_checks_sum ' \
    '::mix mul\.wrap\.i32 -> add\.wrap\.i32 by tests\.runner::second_checks_sum '

# An operation on a cycle of the control-flow graph never becomes an identity, such as `i + 0`,
# `total * 1` or `value | 0` in a loop; the same changes outside loops remain.
result=$(run_tests "$work/suite.build" --filter=tests.runner::skips_identities_in_loops --mutate \
    --min-mutation-score=100)
expect_text "Mutation score: 100% (9 killed, 0 survived, 0 uncovered, 0 errors)"
expect_rows '::doubling add\.wrap\.i32 1 -> add\.wrap\.i32 2 by ' '::doubling mul\.wrap\.i32 2 -> mul\.wrap\.i32 3 by ' \
    '::doubling mul\.wrap\.i32 2 -> mul\.wrap\.i32 0 by ' '::step mul\.wrap\.i32 2 -> mul\.wrap\.i32 1 by ' \
    '::step add\.wrap\.i32 1 -> add\.wrap\.i32 0 by ' '::keep_low and\.i32 -> or\.i32 by '
reject_text 'doubling add.wrap.i32 1 -> add.wrap.i32 0'
reject_text 'doubling mul.wrap.i32 2 -> mul.wrap.i32 1'
[ "$(mutation_rows "$result" | grep -c '::keep_low ')" -eq 1 ] || fail "identity in a loop of keep_low"

result=$(run_tests "$work/suite.build" --filter=tests.runner::detects_mutations --mutate)
case "$result" in
    *"Mutation score: 33% (1 killed, 1 survived, 1 uncovered, 0 errors)"*) ;;
    *) fail "detects_mutations score" ;;
esac
expect_text "tests.runner::add add.wrap.i32 -> sub.wrap.i32 by tests.runner::detects_mutations (assertion at "
reject_text "ccx.module."
first=$result
report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
log=$(cat "$report/mutation.log")
for line in "Manifest: $work/suite.build" "Target: " "Filter: tests.runner::detects_mutations" \
    "Selected tests: 1 of " "  tests.runner::detects_mutations" \
    "    #mutate[tests.runner::add, arithmetic] at $work/suite.ccx:" \
    "    #mutate[tests.runner::below, comparison] at " "Mutation batch 1: IDs 1-24 (suite)" \
    "by tests.runner::detects_mutations (assertion at $work/suite.ccx:" "Time: baseline "; do
    case "$log" in
        *"$line"*) ;;
        *) result=$log; fail "mutation.log lacks: $line" ;;
    esac
done
case "$log" in
    *ccx.module.*) result=$log; fail "mutation.log shows mangled names" ;;
esac

# Apart from the run directory and timings, the output and report repeat exactly.
result=$(run_tests "$work/suite.build" --filter=tests.runner::detects_mutations --mutate)
[ "$(printf '%s\n' "$first" | sed 1d)" = "$(printf '%s\n' "$result" | sed 1d)" ] || fail "mutation output changed"
second=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
[ "$(untimed "$report/mutation.log")" = "$(untimed "$second/mutation.log")" ] || fail "mutation.log changed"

expect_run 1 "$work/suite.build" --filter=tests.runner::detects_mutations --mutate --min-mutation-score=34
expect_text "Mutation score: 33%"
run_tests "$work/suite.build" --filter=tests.runner::detects_control_mutations --mutate --min-mutation-score=100

# #mutate scopes are checked by plain runs as well as by --mutate.
for scope in unknown_function bytes::unknown; do
    cat > "$work/scope.ccx" <<SOURCE
module tests.scope;
import runtime.bytes as bytes;

#test
#mutate[$scope]
void scoped(void) {
    assert(1);
}
SOURCE
    cat > "$work/scope.build" <<MANIFEST
module tests.scope $work/scope.ccx
module runtime.bytes runtime/bytes.ccx
test tests.scope
MANIFEST
    for mode in plain --mutate; do
        if [ "$mode" = plain ]; then
            expect_run 2 "$work/scope.build"
        else
            expect_run 2 "$work/scope.build" --mutate
        fi
        expect_text "$work/scope.ccx:5:1: mutation target"
    done
done

# A test-root module reserves assert for the assertion statement.
cat > "$work/reserved.ccx" <<'SOURCE'
module tests.reserved;

static int assert(int value) {
    return value;
}

#test
void shadowed(void) {
    assert(0);
}
SOURCE
printf 'module tests.reserved %s/reserved.ccx\ntest tests.reserved\n' "$work" > "$work/reserved.build"
expect_run 2 "$work/reserved.build"
expect_text "reserved.ccx:3:12: assert is reserved in a native test root module"

{
    printf '%s\n' 'static int many_sites(int value) {'
    site=0
    while [ "$site" -lt 90 ]; do
        printf '%s\n' '    value += 1;'
        site=$((site + 1))
    done
    printf '%s\n' '    return value;' '}' '#test' '#mutate[many_sites, arithmetic]' \
        'void fits_multiple_batches(void) { assert(many_sites(0) == 90); }'
} >> "$work/suite.ccx"
result=$(run_tests "$work/suite.build" --filter=tests.runner::fits_multiple_batches --mutate --min-mutation-score=100)
case "$result" in
    *"Mutation binaries: 2"*"Mutation score: 100% (90 killed, 0 survived, 0 uncovered, 0 errors)"*) ;;
    *) fail "split mutation batches" ;;
esac

# A selection whose groups match nothing in its target is diagnosed. An aggregate result travels
# as a pointer, but it never becomes a null pointer return.
cat > "$work/empty.ccx" <<'SOURCE'
module tests.empty;
typedef struct { const char *first, *last; } Span;
static int add(int a, int b) { return a + b; }
static Span span(const char *text) { Span s = {text, text + 1}; return s; }

#test
#mutate[add, arithmetic]
#mutate[span, pointer]
void adds(void) { assert(add(1, 2) == 3); assert(span("a").last != 0); }
SOURCE
printf 'module tests.empty %s\ntest tests.empty\n' "$work/empty.ccx" > "$work/empty.build"
status=0
result=$(run_tests "$work/empty.build" --mutate 2>&1) || status=$?
test "$status" -ne 0
case "$result" in
    *"no candidates in the selected operator groups"*span*) ;;
    *) printf '%s\n' "$result" >&2; exit 1 ;;
esac

# The batch 1 groups generate no mutant where it could not run or could not differ: early returns
# of aggregate results and of functions that never return, && and || conditions (branch swaps
# them), calls without a result, unused call results, assignments of 0 (also converted to char)
# and literals that are 1.
cat > "$work/skips.head" <<'SOURCE'
module tests.skips;
typedef struct { int a, b; } Pair;
static int calls;
static Pair pair(int a) { Pair p = {a, a}; return p; }
static _Noreturn void stop(void) { for (;;) {} }
static int both(int a, int b) { return a && b; }
static void notify(void) { calls++; }
static void ping(void) { notify(); }
static int counted(void) { return ++calls; }
static void discard(void) { counted(); }
static void reset(void) { calls = 0; }
static char mark;
static void clear(void) { mark = 0; }
static int next(int value) { return value + 1; }
SOURCE
printf 'module tests.skips %s\ntest tests.skips\n' "$work/skips.ccx" > "$work/skips.build"
for scope in 'pair, function' 'stop, function' 'both, condition' 'ping, call, call_result' \
    'discard, call_result' 'reset, assignment' 'clear, assignment' 'next, constant_one'; do
    { cat "$work/skips.head"; printf '#test\n#mutate[%s]\n' "$scope"
      printf 'void runs(void) { (void)sizeof &stop; assert(pair(1).b == 1); assert(!both(1, 0)); '
      printf 'ping(); discard(); reset(); clear(); assert(next(1) == 2); }\n'
    } > "$work/skips.ccx"
    status=0
    result=$(run_tests "$work/skips.build" --mutate 2>&1) || status=$?
    [ "$status" -eq 2 ] || fail "#mutate[$scope] returned $status"
    case "$result" in
        *"no candidates in the selected operator groups: "*"${scope%%,*}"*) ;;
        *) fail "#mutate[$scope] has candidates" ;;
    esac
done

# The batch 2 groups generate no mutant where it would repeat another group, could not differ or
# could trap on one target only: == has no direction; a new division needs a literal divisor other
# than 0 and, if signed, -1; x * 1 -> x / 1 changes nothing and an identity in a loop is skipped;
# conditions, logical not and == are not negated; boundaries leave comparisons and subscripts with a
# literal, a named constant or a sum with a literal to the constant group, and skip pointers.
cat > "$work/skips2.head" <<'SOURCE'
module tests.skips2;
enum { MINUS = -1 };
static const int limit = 10;
static int same(int a, int b) { return a == b; }
static int difference(int a, int b) { return a - b; }
static int flip(int a) { return a * MINUS; }
static int keep(int a) { return a * 1; }
static int countdown(int n)
{
    int steps = 0;
    while (n > 0) {
        n = n - 1;
        ++steps;
    }
    return steps;
}
static int guard(int a, int b)
{
    if (a < b && b)
        return 1;
    return 0;
}
static int truths(int a, int b) { return !(a < b) + (a == b) + !a; }
static int small(int a) { return a < 10; }
static int within(int a) { return a < limit; }
static int before_last(int i, int n) { return i < n - 1; }
static int third(const int *v) { return v[2]; }
static int after(const int *v, int i) { return v[i + 1]; }
static int earlier(const char *p, const char *q) { return p < q; }
SOURCE
printf 'module tests.skips2 %s\ntest tests.skips2\n' "$work/skips2.ccx" > "$work/skips2.build"
for scope in 'same, direction' 'difference, arithmetic_extra' 'flip, arithmetic_extra' 'keep, arithmetic_extra' \
    'countdown, arithmetic_extra' 'guard, negate' 'truths, negate' 'small, boundary' 'within, boundary' \
    'before_last, boundary' 'third, boundary' 'after, boundary' 'earlier, boundary'; do
    { cat "$work/skips2.head"; printf '#test\n#mutate[%s]\n' "$scope"
      printf 'void runs(void) { int v[4] = {1, 2, 3, 4}; const char *s = "ab"; assert(same(1, 1)); '
      printf 'assert(difference(3, 1) == 2 && flip(2) == -2 && keep(2) == 2 && countdown(3) == 3); '
      printf 'assert(guard(1, 2) && truths(1, 2) == 0 && small(1) && within(1) && before_last(1, 3)); '
      printf 'assert(third(v) == 3 && after(v, 0) == 2 && earlier(s, s + 1)); }\n'
    } > "$work/skips2.ccx"
    status=0
    result=$(run_tests "$work/skips2.build" --mutate 2>&1) || status=$?
    [ "$status" -eq 2 ] || fail "#mutate[$scope] returned $status"
    case "$result" in
        *"no candidates in the selected operator groups: "*"${scope%%,*}"*) ;;
        *) fail "#mutate[$scope] has candidates" ;;
    esac
done

# Switch breaks, a continue with no possible loop exit, and a direct diagnostic are not candidates.
cat > "$work/skips3.head" <<'SOURCE'
module tests.skips3;
import ccx.abi as abi;
import ccx.location as source;
static void switch_only(int n)
{
    while (n > 0) {
        switch (n) {
        case 1:
            break;
        default:
            break;
        }
        --n;
    }
}
static void endless(void) { while (1) continue; }
static void endless_break(int n) { while (1) { if (n) break; } }
static void for_break(void) { for (;;) break; }
static void diagnostic(void) { abi::fail((source::Location){0}, "message", "detail"); }
SOURCE
cat > "$work/skips3.build" <<MANIFEST
module ccx.location src/location.ccx
module ccx.types src/types.ccx
module ccx.abi src/abi.ccx
module tests.skips3 $work/skips3.ccx
test tests.skips3
MANIFEST
for scope in 'switch_only, loop_jump' 'endless, loop_jump' 'endless_break, loop_jump' \
    'for_break, loop_jump' 'diagnostic, string'; do
    { cat "$work/skips3.head"; printf '#test\n#mutate[%s]\n' "$scope"
      printf 'void runs(void) { (void)sizeof &switch_only; (void)sizeof &endless; '
      printf '(void)sizeof &endless_break; (void)sizeof &for_break; (void)sizeof &diagnostic; }\n'
    } > "$work/skips3.ccx"
    expect_run 2 "$work/skips3.build" --mutate
    expect_text "no candidates in the selected operator groups: "
    expect_text "${scope%%,*}"
done

# Support code: SHA-256, the runtime string functions and the file-system-free build-driver logic.
# Mutants of these loops that never finish end at the time limit derived from each test's baseline
# run; the million-byte digest test needs longer and runs only without --mutate. The survivors are
# the equivalent mutants listed in each test module.
expect_run 0 tests/native/support/digest.build
expect_text "PASS tests.digest_volume::hashes_one_million_bytes"
expect_text "Result: 5 passed, 0 failed, 0 errors"
expect_run 0 tests/native/support/digest.build --filter='tests.digest::*' --mutate --min-mutation-score=95
expect_text "Mutation score: 95% (186 killed, 9 survived, 0 uncovered, 0 errors)"
# The report names every selected operator group, including those outside the default set.
report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
grep -Fq "#mutate[module ccx.digest, arithmetic, comparison, bitwise, branch, return, shift, remainder, unary, constant, delete] at tests/native/support/digest.ccx:" \
    "$report/mutation.log" || fail "mutation.log lacks the operator groups of tests.digest"

# The suite links runtime/string.ccx on every target, also where programs normally use libSystem.
expect_run 0 tests/native/support/strings.build --mutate --min-mutation-score=98
expect_text "Mutation score: 98% (82 killed, 1 survived, 0 uncovered, 0 errors)"
expect_rows '^SURVIVED [0-9]+ runtime/bytes\.ccx:[0-9:]+ ccx_runtime_memmove lt\.u -> lt-or-equal$'

# normal_path is private, so its tests select all of src/build.ccx; the rest of the module stays
# uncovered. Every mutant of the three functions under test is reached, and only the equivalent
# ones listed in tests/native/support/paths.ccx survive.
expect_run 0 tests/native/support/paths.build --mutate --min-mutation-score=4
expect_text "PASS tests.paths::rejects_coverage_for_other_systems"
expect_text "PASS tests.paths::starts_coverage_for_macos_mach_o"
rows=$(mutation_rows "$result" | grep -E ' (ccx\.build::normal_path|path_alias|coverage_begin) ' || true)
[ "$(printf '%s\n' "$rows" | grep -c '^KILLED ')" -eq 91 ] || fail "path mutants killed"
survivors=$(printf '%s\n' "$rows" | grep -v '^KILLED ' | sed -E 's/^[A-Z]+ [0-9]+ [^ ]+ //')
[ "$survivors" = "ccx.build::normal_path add.wrap.i64 2 -> add.wrap.i64 3
ccx.build::normal_path add.wrap.i64 2 -> add.wrap.i64 1
ccx.build::normal_path lt.u -> lt-or-equal
ccx.build::normal_path logical not -> drop logical not
ccx.build::normal_path add.wrap.i64 1 -> add.wrap.i64 0" ] || fail "path mutants that survive"

# Text IR parser and validator (src/ir.ccx) and the -O1 passes (src/optimize.ccx). Each run
# already starts one test process per processor. Mutants that loop forever end at the time limit
# derived from each test's baseline run. Survivors that are equivalent or unobservable are listed
# in each suite. Through an emulator every mutant would pay its start-up, so such hosts only run
# the tests.
if [ -n "$runner" ]; then
    expect_run 0 tests/native/ir/ir.build
    expect_run 0 tests/native/ir/optimize.build
else
    expect_run 0 tests/native/ir/ir.build --mutate --min-mutation-score=91
    printf '%s\n' "$result" | grep '^Mutation score:'
    expect_run 0 tests/native/ir/optimize.build --mutate --min-mutation-score=90
    printf '%s\n' "$result" | grep '^Mutation score:'
    # mutation.log names every selected group, including the opt-in ones, in a fixed order.
    report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
    grep -Fq '#mutate[module ccx.optimize, arithmetic, comparison, bitwise, return, shift, remainder, unary] at tests/native/ir/optimize.ccx:' \
        "$report/mutation.log" || fail "mutation.log omits operator groups"
fi
prune_reports build/test 'run-*'
