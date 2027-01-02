# Mutation-score suites of tests/native_test.sh, which sources this file from the repository root
# unless CCX_NATIVE_SCOPE=baseline. They pin the score and the surviving mutants of every native
# suite on the selected target.

run_program() {
    if [ -n "$runner" ]; then
        "$runner" "$@"
    else
        "$@"
    fi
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


# Check that the mixed callback and field-cleanup case detects broken slot invalidation
# and lost cleanup. Some selected functions also serve allocation and other table paths.
result=$(run_tests tests/native/support/managed_heap.build --mutate --min-mutation-score=69)
expect_text "Baseline: 10 passed, 0 failed, 0 errors"
expect_rows '^KILLED .*::begin_field_drop store ptr -> delete by tests\.managed_heap::field_destruction_' \
    '^KILLED .*::destroy_fields call @[^ ]*\.destroy -> delete by tests\.managed_heap::field_destruction_' \
    '^KILLED .*::destroy_fields call @[^ ]*\.finish_destroy -> delete by tests\.managed_heap::field_destruction_'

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
    if [ "$manifest" = tests/native/text_builder.build ]; then
        result=$whole
        expect_rows '^Baseline: 5 passed, 0 failed, 0 errors$' \
            '^Mutation score: 90% \(37 killed, 4 survived, 0 uncovered, 0 errors\)$' \
            '^Mutation sites reached: 37/37$'
    fi
    if [ "$manifest" = tests/native/name_table.build ]; then
        result=$whole
        expect_rows '^Baseline: 4 passed, 0 failed, 0 errors$' \
            '^Mutation score: 90% \(48 killed, 3 survived, 2 uncovered, 0 errors\)$' \
            '^Mutation sites reached: 48/50$'
    fi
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
mask=$(anchor src/code/finish.ccx "$rounding" '~(' 0)
addend=$(anchor src/code/finish.ccx "$rounding" '+ alignment - 1)' 12)
expect_rows "^KILLED [0-9]+ src/parse\\.ccx:$minimum number load @[a-z.]*min_i64 -> -9223372036854775807 by " \
    "^KILLED [0-9]+ src/target\\.ccx:$upper [a-z.:]*fits lt\\.s -> lt-or-equal by " \
    "^KILLED [0-9]+ src/code/finish\\.ccx:$mask code_data complement -> drop complement by " \
    "^KILLED [0-9]+ src/code/finish\\.ccx:$addend code_data sub\\.wrap\\.i64 1 -> sub\\.wrap\\.i64 0 by "

# Batch 2: target encoding and data layout, with the checks that build/unit also runs. The test
# sources explain why each surviving mutant is equivalent; the lists below pin them by function.
survivors() {
    printf '%s\n' "$1" | sed -n 's/^SURVIVED [0-9]* [^ ]* //p' | sort
}
# Object validation already excludes an entry at the end of .text.
bare_text=$(anchor src/elf/bare.ccx 'if (text)' 'if' 0)
result=$(run_tests tests/native/bare_elf.build --mutate --min-mutation-score=90) || fail "bare ELF entry mutants"
expect_rows '^Baseline: 14 passed, 0 failed, 0 errors$' \
    '^Mutation score: 97% \(34 killed, 1 survived, 0 uncovered, 0 errors\)$' \
    "^KILLED [0-9]+ src/elf/bare\\.ccx:$bare_text elf_bare_image cbr -> swap successors by tests\\.bare_elf::uses_function_offset_for_entry" \
    'ccx\.elf::bare_range lt\.u -> lt-or-equal by ccx\.elf::accepts_touching_bare_ranges' \
    'ccx\.elf::bare_layout .* by ccx\.elf::requires_page_alignment_for_bare_segments' \
    ' code_rv64_virt_start sub\.wrap\.i64 -> add\.wrap\.i64 by tests\.bare_elf::emits_virt_startup'
[ "$(survivors "$result")" = 'elf_bare_image lt.u -> lt-or-equal' ] || fail "bare ELF entry survivor"

# The allocation size edits can survive with these allocator sizes. The
# stack-forwarding bound edit has the same result for resolved operands.
result=$(run_tests tests/native/wasm.build --mutate --min-mutation-score=96) || fail "WebAssembly lowering mutants"
expect_rows '^Baseline: 33 passed, 0 failed, 0 errors$' \
    '^Mutation score: 97% \(244 killed, 7 survived, 0 uncovered, 0 errors\)$' \
    'ccx\.wasm::comparison add\.wrap\.i32 -> sub\.wrap\.i32 by ccx\.wasm::emits_only_supported_integer_comparisons' \
    'ccx\.wasm::find_stack_values ne -> eq by ccx\.wasm::keeps_only_adjacent_first_operands_on_the_stack' \
    'ccx\.wasm::declare_locals lt\.u -> lt-or-equal by ccx\.wasm::keeps_only_adjacent_first_operands_on_the_stack' \
    'ccx\.wasm::operation add\.wrap\.i32 -> sub\.wrap\.i32 by ccx\.wasm::dispatches_one_block_with_a_backedge' \
    'ccx\.wasm::check_bound add\.wrap\.i32 -> sub\.wrap\.i32 by tests\.wasm::encodes_core_checks_at_their_original_use_positions' \
    'ccx\.wasm::function_body add\.wrap\.i32 -> sub\.wrap\.i32 by tests\.wasm::encodes_core_checks_at_their_original_use_positions' \
    'ccx\.wasm::frame_size .* by ccx\.wasm::lays_out_a_frame_that_fits_exactly' \
    'ccx\.wasm::local_function_symbol lt\.u -> lt-or-equal by ccx\.wasm::resolves_public_and_private_exports_without_touching_extra_slots' \
    'ccx\.wasm::same_function_type .* by ccx\.wasm::checks_each_part_of_a_linked_function_type' \
    'ccx\.wasm::resolve_exports .* by ccx\.wasm::resolves_public_and_private_exports_without_touching_extra_slots'
expected=$(sort <<'ROWS'
ccx.module.ccx.wasm.WasmBytes::append mul.wrap.i64 -> add.wrap.i64
ccx.module.ccx.wasm.WasmBytes::append sub.wrap.i64 -> add.wrap.i64
ccx.wasm::find_stack_values lt.u -> lt-or-equal
ccx.wasm::merge_object add.wrap.i64 -> sub.wrap.i64
wasm_image add.wrap.i32 -> sub.wrap.i32
wasm_image mul.wrap.i64 -> add.wrap.i64
wasm_image mul.wrap.i64 -> add.wrap.i64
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
expect_rows '^Baseline: 32 passed, 0 failed, 0 errors$' \
    '^Mutation score: [0-9]+% \([0-9]+ killed, [0-9]+ survived, 0 uncovered, 0 errors\)$' \
    'coff_object lt\.u 8 -> lt\.u 9 by tests\.windows::writes_coff_function_names_at_the_inline_limit' \
    'coff_object lt\.u 8 -> lt\.u 9 by tests\.windows::writes_data_only_coff_symbols_and_relocations' \
    '^KILLED [0-9]+ .* code_byval_indirect and\.i32 -> or\.i32 by tests\.windows::passes_only_scalar_sized_win64_aggregates_directly' \
    '^KILLED [0-9]+ .* ccx\.coff::section_header lt\.u -> lt-or-equal by tests\.windows::links_through_relocation_count_boundary' \
    'ccx\.coff::unwind add\.wrap\.i32 3 -> add\.wrap\.i32 0 by tests\.windows::writes_each_preserved_save_and_relocates_the_next_unwind_record' \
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
# Targets may partition these mutants differently as their emitted sizes differ.
expect_rows '^Baseline: 146 passed, 0 failed, 0 errors$' '^Mutation binaries: ([2-9]|[1-9][0-9]+)$'
case "$result" in
    *"Mutation score: 96% (710 killed, 29 survived, 0 uncovered, 0 errors)"*) ;;
    *) fail "encoding mutation score" ;;
esac
expected=$(sort <<'ROWS'
ccx.target::encode_step lt.u -> lt-or-equal
ccx.target::encode_step shr.u.i64 -> shr.s.i64
ccx.target::import_rules add.wrap.i64 -> sub.wrap.i64
ccx.target::import_rules lt.u -> lt-or-equal
ccx.target::instruction_id lt.u -> lt-or-equal
ccx.target::parse_instruction div.u.i64 -> mul.wrap.i64
ccx.target::parse_instruction lt.u -> lt-or-equal
ccx.target::parse_instruction lt.u -> lt-or-equal
ccx.target::parse_instruction lt.u -> lt-or-equal
ccx.target::parse_instruction sub.wrap.i32 -> add.wrap.i32
ccx.target::parse_instruction sub.wrap.i32 -> add.wrap.i32
ccx.target::parse_instruction sub.wrap.i32 -> add.wrap.i32
ccx.target::parse_register_class div.u.i64 -> mul.wrap.i64
ccx.target::parse_register_class lt.u -> lt-or-equal
ccx.target::parse_register_class lt.u -> lt-or-equal
ccx.target::parse_register_class lt.u -> lt-or-equal
ccx.target::parse_register_operand shr.u.i64 -> shr.s.i64
ccx.target::parse_rule lt.u -> lt-or-equal
ccx.target::parse_stack_adjustment shl.i64 -> shr.u.i64
ccx.target::read_elf_relocations add.wrap.i64 -> sub.wrap.i64
ccx.target::read_elf_relocations lt.u -> lt-or-equal
ccx.target::rule_inputs lt.u -> lt-or-equal
ccx.target::rule_inputs lt.u -> lt-or-equal
ccx.target::step_fits lt.u -> lt-or-equal
ccx.target::validate_rules logical not -> drop logical not
ccx.target::validate_rules lt.u -> lt-or-equal
put_le shr.u.i64 -> shr.s.i64
target_fits lt.u -> lt-or-equal
target_parse_imports lt.u -> lt-or-equal
ROWS
)
[ "$(survivors "$result")" = "$expected" ] || fail "encoding survivors"
implicit_steps=$(anchor src/target/parse.ccx 'step < rule->count' 'step < rule->count' 5)
shared_move_index=$(anchor src/target/parse.ccx 'register_move - t->rules.entries' '+ 1;' 0)
local_move_index=$(anchor src/target/optimizations.ccx 't->optimization.register_move = (types::uint16_t)(index + 1);' '+ 1)' 0)
local_move_win64=$(anchor src/target/optimizations.ccx '!x86_64_elf_sysv(t) && !x86_64_macho_darwin(t) && !x86_64_coff_win64(t)' '!x86_64_coff_win64(t)' 0)
win64_profile=$(anchor src/target/optimizations.ccx 'return t->format == types::OBJECT_COFF && t->machine == 0x8664' 'return ' 0)
indexed_binding=$(anchor src/target/optimizations.ccx 't->optimization.memory_index[i] = ' '+ 1)' 0)
offset_binding=$(anchor src/target/optimizations.ccx 't->optimization.memory_offset[i] = ' '+ 1)' 0)
offset_store_scratch=$(anchor src/target/optimizations.ccx 't->scratch[i >= types::MEM_STORE_I8' '>= ' 0)
extension_binding=$(anchor src/target/optimizations.ccx 't->optimization.integer_extend[i] = ' '+ 1)' 0)
logical_binding=$(anchor src/target/optimizations.ccx 't->optimization.logical_immediate[i] = ' '+ 1)' 0)
arithmetic_binding=$(anchor src/target/optimizations.ccx 't->optimization.arithmetic_immediate[i] = ' '+ 1)' 0)
expect_rows "^KILLED [0-9]+ src/target\\.ccx:$upper [a-z.:]*fits lt\\.s -> lt-or-equal by tests\\.encoding::" \
    "^KILLED [0-9]+ src/target/parse\\.ccx:$implicit_steps ccx\\.target::validate_rules lt\\.u -> lt-or-equal by tests\\.encoding::encodes_riscv64 " \
    ' ccx\.target::validate_rules logical not -> drop logical not by tests\.encoding::rejects_elf_target_without_exit' \
    "^KILLED [0-9]+ src/target/parse\\.ccx:$shared_move_index ccx\\.target::validate_rules add\\.wrap\\.i32 -> sub\\.wrap\\.i32 by tests\\.encoding::encodes_aarch64_and_x86_64" \
    "^KILLED [0-9]+ src/target/optimizations\\.ccx:$local_move_index ccx\\.target::parse_optimized_register_move add\\.wrap\\.i32 -> sub\\.wrap\\.i32 by tests\\.encoding::encodes_aarch64_and_x86_64" \
    "^KILLED [0-9]+ src/target/optimizations\\.ccx:$local_move_win64 ccx\\.target::parse_optimized_register_move logical not -> drop logical not by tests\\.encoding::encodes_riscv64 " \
    ' ccx\.target::aarch64_darwin_optimizations ret -> ret 1 by tests\.encoding::rejects_register_allocation_for_an_unrecognized_abi' \
    ' ccx\.target::x86_64_elf_sysv ret -> ret 1 by tests\.encoding::rejects_x86_preserved_pool_for_an_unrecognized_abi' \
    ' ccx\.target::x86_64_macho_darwin ret -> ret 0 by tests\.encoding::encodes_aarch64_and_x86_64' \
    ' ccx\.target::x86_64_macho_darwin ret -> ret 1 by tests\.encoding::reads_x86_preserved_only_registers' \
    "^KILLED [0-9]+ src/target/optimizations\\.ccx:$win64_profile ccx\\.target::x86_64_coff_win64 ret -> ret 0 by tests\\.encoding::encodes_riscv64 " \
    ' ccx\.target::x86_64_coff_win64 ret -> ret 1 by tests\.encoding::rejects_x86_preserved_pool_for_an_unrecognized_abi' \
    "^KILLED [0-9]+ src/target/optimizations\\.ccx:$indexed_binding ccx\\.target::parse_indexed_memory add\\.wrap\\.i64 -> sub\\.wrap\\.i64 by tests\\.encoding::encodes_aarch64_and_x86_64 " \
    "^KILLED [0-9]+ src/target/optimizations\\.ccx:$offset_binding ccx\\.target::parse_memory_offsets add\\.wrap\\.i64 -> sub\\.wrap\\.i64 by tests\\.encoding::encodes_scalar_constant_memory_offsets " \
    "^KILLED [0-9]+ src/target/optimizations\\.ccx:$offset_store_scratch ccx\\.target::parse_memory_offsets lt\\.u -> lt-or-equal by tests\\.encoding::rejects_memory_offset_store_without_data_scratch " \
    "^KILLED [0-9]+ src/target/optimizations\\.ccx:$extension_binding ccx\\.target::parse_integer_extensions add\\.wrap\\.i64 -> sub\\.wrap\\.i64 by tests\\.encoding::encodes_normalized_integer_extensions " \
    "^KILLED [0-9]+ src/target/optimizations\\.ccx:$logical_binding ccx\\.target::parse_logical_immediates add\\.wrap\\.i64 -> sub\\.wrap\\.i64 by tests\\.encoding::encodes_scalar_logical_immediates " \
    "^KILLED [0-9]+ src/target/optimizations\\.ccx:$arithmetic_binding ccx\\.target::parse_arithmetic_immediates add\\.wrap\\.i64 -> sub\\.wrap\\.i64 by tests\\.encoding::encodes_scalar_arithmetic_immediates " \
    ' ccx\.target::parse_preserved_registers and\.i64 -> or\.i64 by tests\.encoding::rejects_x86_preserved_register_outside_the_abi' \
    ' ccx\.target::parse_instruction mul\.wrap\.i64 -> add\.wrap\.i64 by tests\.encoding::reads_wasm32_layout' \
    ' ccx\.target::parse_rule mul\.wrap\.i32 -> add\.wrap\.i32 by tests\.encoding::reads_wasm32_layout' \
    ' ccx\.target::parse_register_list shl\.i64 -> shr\.u\.i64 by tests\.encoding::encodes_riscv64' \
    ' ccx\.target::parse_register_list or\.i64 -> and\.i64 by tests\.encoding::encodes_riscv64' \
    ' ccx\.target::parse_register_class mul\.wrap\.i64 -> add\.wrap\.i64 by tests\.encoding::encodes_riscv64' \
    ' ccx\.target::register_class_id add\.wrap\.i32 -> sub\.wrap\.i32 by tests\.encoding::encodes_riscv64' \
    ' ccx\.target::parse_register_operand lt\.u -> lt-or-equal by tests\.encoding::encodes_riscv64' \
    ' ccx\.target::parse_register_operand or\.i32 -> and\.i32 by tests\.encoding::encodes_riscv64' \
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

# Support code: argument parsing, SHA-256, string functions and file-system-free build-driver logic.
expect_run 0 tests/native/support/args.build --mutate --min-mutation-score=100
expect_rows '^Baseline: 6 passed, 0 failed, 0 errors$' \
    '^Mutation score: 100% \(52 killed, 0 survived, 0 uncovered, 0 errors\)$'

# Mutants of these loops that never finish end at the time limit derived from each test's baseline
# run; the million-byte digest test needs longer and runs only without --mutate. The survivors are
# the equivalent mutants listed in each test module.
expect_run 0 tests/native/support/digest.build
expect_text "PASS tests.digest_volume::hashes_one_million_bytes"
expect_text "Result: 5 passed, 0 failed, 0 errors"
expect_run 0 tests/native/support/digest.build --filter='tests.digest::*' --mutate --min-mutation-score=95
expect_text "Mutation score: 95% (188 killed, 9 survived, 0 uncovered, 0 errors)"
# The report names every selected operator group, including those outside the default set.
report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
grep -Fq "#mutate[module ccx.digest, arithmetic, comparison, bitwise, branch, return, shift, remainder, unary, constant, delete] at tests/native/support/digest.ccx:" \
    "$report/mutation.log" || fail "mutation.log lacks the operator groups of tests.digest"

# The suite links runtime/string.ccx on every target, also where programs normally use libSystem.
expect_run 0 tests/native/support/strings.build --mutate --min-mutation-score=98
expect_text "Mutation score: 98% (82 killed, 1 survived, 0 uncovered, 0 errors)"
expect_rows '^SURVIVED [0-9]+ runtime/bytes\.ccx:[0-9:]+ ccx_runtime_memmove lt\.u -> lt-or-equal$'

# The private test source selects the three functions under test.
expect_run 0 tests/native/support/paths.build --mutate --min-mutation-score=94
expect_text "PASS ccx.build::rejects_coverage_for_other_systems"
expect_text "PASS ccx.build::starts_coverage_for_macos_mach_o"
expect_text "Mutation score: 94% (91 killed, 5 survived, 0 uncovered, 0 errors)"
rows=$(mutation_rows "$result")
survivors=$(printf '%s\n' "$rows" | grep -v '^KILLED ' | sed -E 's/^[A-Z]+ [0-9]+ [^ ]+ //')
[ "$survivors" = "ccx.build::normal_path add.wrap.i64 2 -> add.wrap.i64 3
ccx.build::normal_path add.wrap.i64 2 -> add.wrap.i64 1
ccx.build::normal_path lt.u -> lt-or-equal
ccx.build::normal_path logical not -> drop logical not
ccx.build::normal_path add.wrap.i64 1 -> add.wrap.i64 0" ] || fail "path mutants that survive"

# Checks for builds, imports, SSA naming, generated runtimes and Wasm output include details
# such as section placement, link names and source locations. Every mutant is killed.
result=$(run_tests tests/native/support/driver.build --mutate --min-mutation-score=100) || fail "driver mutants"
expect_text "PASS ccx.build::keeps_source_anchors_in_the_object_view"
expect_text "PASS ccx.c::spells_scalar_and_nested_declarator_types"
expect_text "PASS ccx.c::qualifies_type_tags_by_defining_module"
expect_text "PASS ccx.c::truncates_type_names_after_the_last_complete_fit"
expect_text "PASS ccx.c::classifies_constant_array_positions"
expect_rows '^Baseline: 50 passed, 0 failed, 0 errors$' \
    '^Mutation score: 100% \(164 killed, 0 survived, 0 uncovered, 0 errors\)$' \
    '^KILLED .* ccx\.build::test_runtime_module cbr -> swap successors by ccx\.build::configures_dumpability_in_the_linux_test_entry' \
    '^KILLED .* ccx\.c::define_numbered_value lt\.s -> lt-or-equal by ccx\.c::defines_numbered_values_after_rewind' \
    '^KILLED .* ccx\.c::discard_temporary_globals lt\.u -> lt-or-equal by ccx\.c::finds_appended_symbols_after_reusing_a_global_slot' \
    '^KILLED .* ccx\.c::intern_extent ret -> ret 0 by ccx\.c::interns_types_with_collisions_and_at_capacity' \
    '^KILLED .* ccx\.c::null_constant and\.i32 -> or\.i32 by ccx\.c::classifies_null_pointer_constants' \
    '^KILLED .* ccx\.c::zero_store_width lt\.u 1 -> lt\.u 0 by ccx\.c::picks_aligned_zero_stores'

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
    # A clear past the new arguments of a grown edge must fail an assertion rather than wait for
    # the allocator to notice the overflow, which made the score depend on the heap layout.
    expect_rows '^KILLED .* ir_loop_members logical not -> drop logical not by ccx\.ir::finds_loop_members_through_both_latches ' \
        '^KILLED .* ir_resize_edge sub\.wrap\.i32 -> add\.wrap\.i32 by tests\.ir::preserves_wide_call_and_branch_operands_in_compact_storage \(assertion '
    printf '%s\n' "$result" | grep '^Mutation score:'
    expect_run 0 tests/native/ir/optimize.build --mutate --min-mutation-score=90
    printf '%s\n' "$result" | grep '^Mutation score:'
    # mutation.log names every selected group, including the opt-in ones, in a fixed order.
    report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
    grep -Fq '#mutate[module ccx.optimize, arithmetic, comparison, bitwise, return, shift, remainder, unary] at tests/native/ir/optimize.ccx:' \
        "$report/mutation.log" || fail "mutation.log omits operator groups"
fi
