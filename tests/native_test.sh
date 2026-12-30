#!/bin/sh
set -eu

ccx=$1
. tests/runner.sh
runner=
runnable=1
# CCX_NATIVE_TARGET selects a target instead of the host's own. A matching Linux host runs Linux
# programs directly, other hosts use the runner from tests/runner.sh. macOS runs Mach-O programs
# of either architecture that /usr/bin/arch can start, x86-64 on Apple silicon through Rosetta.
case "${CCX_NATIVE_TARGET:-}" in
    '') native_machine= ;;
    riscv64-linux-lp64) native_machine=riscv64 ;;
    aarch64-linux-lp64) native_machine=aarch64 ;;
    x86-64-linux-lp64) native_machine=x86_64 ;;
    aarch64-macos-lp64) native_machine=macos-arm64 ;;
    x86-64-macos-lp64) native_machine=macos-x86_64 ;;
    *)
        printf 'native_test.sh: unsupported CCX_NATIVE_TARGET: %s\n' "$CCX_NATIVE_TARGET" >&2
        exit 1
        ;;
esac
# CCX_NATIVE_SCOPE=baseline leaves out the mutation-score suites of tests/native_mutation.sh. It is
# for a further compiler binary on a target whose full scope already runs elsewhere; see docs/ci.md.
native_scope=${CCX_NATIVE_SCOPE:-full}
case $native_scope in
    full|baseline) ;;
    *)
        printf 'native_test.sh: unsupported CCX_NATIVE_SCOPE: %s\n' "$native_scope" >&2
        exit 1
        ;;
esac
if [ -n "$native_machine" ]; then
    target=targets/$CCX_NATIVE_TARGET.target
    case $native_machine in
        macos-*) find_macos_runner "${native_machine#macos-}" || runnable=0 ;;
        *) if find_linux_runner "$native_machine"; then runner=$linux_runner; else runnable=0; fi ;;
    esac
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

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# Capacity is checked by compiling the bootstrap manifests, without running the outputs.
if [ "$native_scope" = full ]; then
    for bootstrap_target in aarch64-linux-lp64 riscv64-linux-lp64 x86-64-linux-lp64 \
                            aarch64-macos-lp64 x86-64-macos-lp64; do
        case "$bootstrap_target" in
            *-macos-*) bootstrap_manifest=bootstrap-macos.ccx ;;
            *) bootstrap_manifest=bootstrap.ccx ;;
        esac
        "$ccx" build "$bootstrap_manifest" --target-file="targets/$bootstrap_target.target" -O1 \
            --stats="$work/bootstrap.stats" -o "$work/bootstrap"
        awk -v manifest="$bootstrap_manifest" -v target="$bootstrap_target" '
            $1 == "capacity" { spare[$2] = $4 - $3 }
            END {
                count = split("records enums types prototypes functions globals", names)
                for (i = 1; i <= count; ++i)
                    if (!(names[i] in spare) || spare[names[i]] < 32) {
                        printf "bootstrap capacity %s (%s): %s has %d spare slots; need 32\n", \
                            manifest, target, names[i], spare[names[i]] > "/dev/stderr"
                        exit 1
                    }
            }
        ' "$work/bootstrap.stats"
    done
fi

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
expect_status 2 tests/native/bytes.build --start-timeout-ms=0
expect_text "invalid test start timeout"
expect_status 2 tests/native/bytes.build --start-timeout-ms=1 --start-timeout-ms=1
expect_text "unsupported or duplicate test option"
# --jobs sets how many test processes run at the same time, from 1 to 64.
expect_status 0 tests/native/bytes.build --list --jobs=64 --filter=tests.bytes::compares_bytes
expect_status 2 tests/native/bytes.build --list --jobs=0
expect_text "invalid number of test jobs: --jobs=0"
expect_status 2 tests/native/bytes.build --list --jobs=65
expect_text "integer outside permitted range"
expect_status 2 tests/native/bytes.build --list --jobs=2 --jobs=2
expect_text "unsupported or duplicate test option: --jobs=2"
expect_status 2 tests/native/bytes.build --list -O1
expect_text "-O1 requires test execution"
expect_status 2 tests/native/bytes.build -O0 -O1
expect_text "duplicate optimization option"
if [ "$runnable" = 0 ]; then
    exit 0
fi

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
expect_text "PASS tests.lexer::classifies_c23_boolean_keywords"
expect_text "PASS tests.lexer::recognizes_nullptr_keyword"
expect_text "PASS tests.lexer::recognizes_static_assert_keyword"
expect_text "PASS tests.lexer::recognizes_alignof_keyword"
expect_text "PASS tests.lexer::recognizes_offsetof_keyword"
expect_text "PASS tests.lexer::recognizes_unreachable_keyword"
expect_text "PASS tests.lexer::rejects_truncated_utf8"
expect_text "PASS tests.lexer::reports_a_stray_backslash"
expect_text "PASS tests.lexer::reports_a_stray_backtick"
expect_text "PASS tests.lexer::reports_the_codepoint_before_utf8_surrogates"
expect_text "PASS tests.lexer::reports_the_codepoint_after_utf8_surrogates"
expect_text "PASS tests.lexer::escapes_diagnostics_across_runtime_chunks"
expect_text "Result: 36 passed, 0 failed, 0 errors"
run_tests tests/native/lexer.build --mutate --min-mutation-score=100
result=$(run_tests tests/native/bytes.build --mutate --min-mutation-score=97)
case "$result" in
    *"Mutation binaries: 1"*"Mutation score: 97% (35 killed, 1 survived, 0 uncovered, 0 errors)"*) ;;
    *) fail "bytes mutation score" ;;
esac
result=$(run_tests tests/native/bytes.build --mutate --mutation-batch-size=18 --min-mutation-score=97)
case "$result" in
    *"Mutation binaries: 2"*"Mutation score: 97% (35 killed, 1 survived, 0 uncovered, 0 errors)"*) ;;
    *) fail "split bytes mutation score" ;;
esac
report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
test -f "$report/mutation.log"
test -x "$report/batch-1/suite"
test -x "$report/batch-2/suite"

# The test runtime keeps its zero-initialized objects in BSS, so a suite may fill initialized data up
# to the section limit. Besides the filler, the data section holds the runtime's table of one test
# function and, on macOS, the GOT slots of its four C library imports. One more byte must not link.
write_filler() {
    cat > "$work/filler.ccx" <<SOURCE
module tests.filler;

static unsigned char filler[$1] = {1};

static int above(int value, int floor)
{
    return value > floor;
}

#test
#mutate[above, comparison]
void reads_filler(void)
{
    assert(above(filler[0], 0));
    assert(!above(filler[1], 0));
}
SOURCE
}
printf 'module tests.filler %s/filler.ccx\ntest tests.filler\n' "$work" > "$work/filler.build"
case $target in
    *-macos-*) filler=$((2 * 1024 * 1024 - 8 - 4 * 8)) ;;
    *) filler=$((2 * 1024 * 1024 - 8)) ;;
esac
write_filler "$filler"
result=$(run_tests "$work/filler.build" --mutate --min-mutation-score=100)
expect_text "Mutation score: 100% (1 killed, 0 survived, 0 uncovered, 0 errors)"
write_filler $((filler + 1))
expect_run 2 "$work/filler.build" --mutate
expect_text "<test runtime>: global storage exceeds section size limit: data"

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

check_mutation_copies() {
    [ -n "${CCX_LLVM_OBJDUMP:-}" ] || return 0
    case "$target" in
        targets/*-linux-*.target) ;;
        *) return 0 ;;
    esac
    for function in accumulate accumulate_wide; do
        symbol=ccx.module.tests.optimized_mutation.$function
        "$CCX_LLVM_OBJDUMP" --disassemble-symbols="$symbol" --no-show-raw-insn "$1" > "$work/$function.asm"
        hits=$(grep -c '<__ccx_test_hit>' "$work/$function.asm" || true)
        [ "$hits" -eq "$2" ] || fail "$function has $hits static mutation probes, expected $2"
    done
}

# Source mutation IDs and outcomes are independent of optimization and batching.
# Use the fixed test timeout so a delayed trap under emulation is still observed.
cat > "$work/optimized_mutation.ccx" <<'SOURCE'
module tests.optimized_mutation;

export int guarded(unsigned index)
{
    if (index < 4U) {
        if (index < 8U)
            return 42;
        unreachable();
    }
    return 43;
}

static unsigned accumulate(unsigned value)
{
    for (unsigned i = 0; i < 3; ++i)
        value = (value << 1) ^ i;
    return value;
}

static unsigned long accumulate_wide(unsigned long value)
{
    for (unsigned long i = 0; i < 3; ++i)
        value = (value << 1) ^ (i << 32);
    return value;
}

static int control(int skip, int stop)
{
    int sum = 0;
    for (int i = 0; i < 4; ++i) {
        if (i == skip)
            continue;
        if (i == stop)
            break;
        sum += i + 1;
    }
    return sum;
}

#test
#mutate[guarded, condition]
void retains_the_check_when_a_mutant_invalidates_the_guard(void)
{
    assert(guarded(2) == 42);
    assert(guarded(10) == 43);
}

#test
#mutate[accumulate, bitwise]
#mutate[accumulate_wide, bitwise]
void reaches_one_site_across_all_iterations(void)
{
    assert(accumulate(3) == 24);
    assert(accumulate_wide(0x100000003UL) == 0x800000018UL);
}

#test
#mutate[control, loop_jump]
void reaches_break_and_continue(void)
{
    assert(control(1, 3) == 4);
    assert(control(3, 2) == 3);
}
SOURCE
cat > "$work/optimized_mutation.build" <<MANIFEST
module tests.optimized_mutation $work/optimized_mutation.ccx
test tests.optimized_mutation
MANIFEST
expect_run 0 "$work/optimized_mutation.build" --mutate --timeout-multiplier=0 -O0
expect_rows '^KILLED [0-9]+ .+::guarded if -> always true by .+ [(]signal [0-9]+[)]$' \
    '^KILLED [0-9]+ .+::accumulate xor[.]i32 -> or[.]i32 ' \
    '^KILLED [0-9]+ .+::accumulate_wide xor[.]i64 -> or[.]i64 ' \
    '^KILLED [0-9]+ .+::control continue -> break ' \
    '^KILLED [0-9]+ .+::control break -> fall through '
unoptimized_rows=$(mutation_rows "$result")
unoptimized_score=$(printf '%s\n' "$result" | sed -n '/^Mutation score: /p')
report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
cp "$report/suite" "$work/unoptimized-mutation-suite"
check_mutation_copies "$report/suite" 1

expect_run 0 "$work/optimized_mutation.build" --mutate --timeout-multiplier=0 -O1
report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
comparison=0
cmp -s "$work/unoptimized-mutation-suite" "$report/suite" || comparison=$?
[ "$comparison" -eq 1 ] || fail "-O1 must optimize the mutation batch"
check_mutation_copies "$report/suite" 3
[ "$(mutation_rows "$result")" = "$unoptimized_rows" ] || fail "-O1 changed source mutation outcomes"
expect_text "$unoptimized_score"

expect_run 0 "$work/optimized_mutation.build" --mutate --timeout-multiplier=0 -O1 --mutation-batch-size=2
expect_text "Mutation binaries: 5"
[ "$(mutation_rows "$result")" = "$unoptimized_rows" ] || fail "optimized batching changed mutation outcomes"
expect_text "$unoptimized_score"

# The full scope also runs the mutation-score suites; the baseline scope keeps the mutation smoke
# tests above and the test-runner checks below.
if [ "$native_scope" = full ]; then
    . tests/native_mutation.sh
fi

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

#attr[noreturn]
extern "C" void exit(int status);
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

case "$target" in
    *-linux-*.target)
        # These tests need explicit core limits, so keep the manifest out of the common suite.
        cat > "$work/core-dumps.build" <<'MANIFEST'
module tests.core_dumps tests/native/core_dumps.ccx
test tests.core_dumps
MANIFEST
        (
            ulimit -S -c 0
            expect_run 0 "$work/core-dumps.build" --filter=tests.core_dumps::disabled
            expect_text "PASS tests.core_dumps::disabled"
            ulimit -H -c 0
            expect_run 0 "$work/core-dumps.build" --filter=tests.core_dumps::disabled
            expect_text "PASS tests.core_dumps::disabled"
        )
        core_hard_limit=$(ulimit -H -c)
        if [ "$core_hard_limit" != 0 ]; then
            (
                ulimit -S -c "$core_hard_limit"
                expect_run 0 "$work/core-dumps.build" --filter=tests.core_dumps::enabled
                expect_text "PASS tests.core_dumps::enabled"
            )
        fi
        for optional_syscall in SYS_PRCTL SYS_PRLIMIT64; do
            (
                sed "/^syscall $optional_syscall /d" "$target" > "$work/without-$optional_syscall.target"
                target=$work/without-$optional_syscall.target
                expect_run 0 tests/native/bytes.build --filter=tests.bytes::compares_bytes
                expect_text "PASS tests.bytes::compares_bytes"
            )
        done
        ;;
esac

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

    # Prevent the linker from publishing the next executable while the first batch runs. Preserve
    # the completed batch.
    cat > "$work/batch-output-runner.sh" <<'SCRIPT'
#!/bin/sh
case "$1" in
    */batch-1/suite) mkdir -p "${1%/batch-1/suite}/batch-2/suite" ;;
esac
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

    # Hangs, crashes and exits of a mutant kill it with the reason; reach survives the crash.
    expect_run 0 "$work/suite.build" --mutate --timeout-ms=60000 --min-mutation-score=100 \
        --filter='tests.runner::mutant_*'
    expect_text "by tests.runner::mutant_hangs (timeout)"
    expect_text "by tests.runner::mutant_crashes (signal "
    expect_text "by tests.runner::mutant_exits (exit 1)"
    expect_text "Mutation score: 100% (3 killed, 0 survived, 0 uncovered, 0 errors)"

    # Confirm the hang in isolation. The aggregate retry count can also include a slow run of
    # one of the other mutants. The hang ends well before the requested 60-second ceiling.
    expect_run 0 "$work/suite.build" --mutate --timeout-ms=60000 --min-mutation-score=100 \
        --filter=tests.runner::mutant_hangs
    expect_text "by tests.runner::mutant_hangs (timeout)"
    expect_text "Mutation score: 100% (1 killed, 0 survived, 0 uncovered, 0 errors)"
    report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
    hang=$(sed -n 's/.* by tests\.runner::mutant_hangs (timeout) \[\([0-9]*\) ms\]$/\1/p' "$report/mutation.log")
    [ -n "$hang" ] && [ "$hang" -lt 10000 ] || fail "the hanging mutant took ${hang:-an unknown number of} ms"
    grep -q '^Mutant timeout: 10 times the baseline run, at least 200 ms, retried with 4 times that$' \
        "$report/mutation.log" || fail "mutation.log lacks the derived time limit"
    if ! grep -q '^Time: .*; 1 runs retried after the derived timeout, 0 of them finished$' "$report/mutation.log"; then
        sed -n '/^Time: /p' "$report/mutation.log" >&2
        fail "the hanging mutant was not confirmed once"
    fi

    # A mutant that is only slower than its derived limit finishes in the confirming run and survives.
    expect_run 0 "$work/suite.build" --mutate --timeout-multiplier=1 --filter=tests.runner::slow_mutant_survives
    expect_text "Mutation score: 0% (0 killed, 1 survived, 0 uncovered, 0 errors)"
    report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
    grep -q '^Time: .*; 1 runs retried after the derived timeout, 1 of them finished$' "$report/mutation.log" ||
        fail "the slow mutant was not retried"
    # The confirming run keeps its own outcome file; Linux test programs create it exclusively.
    ls "$report"/result-*-*.retry > /dev/null 2>&1 || fail "the confirming run has no outcome file of its own"
    # --timeout-ms still bounds the confirming run.
    expect_run 0 "$work/suite.build" --mutate --timeout-multiplier=1 --timeout-ms=300 \
        --filter=tests.runner::slow_mutant_survives
    expect_text "slow_delay mul.wrap.i64 -> add.wrap.i64 by tests.runner::slow_mutant_survives (timeout)"

    # The time limits count from the start record of the test program, so a slow start leaves them
    # alone, and the start has a limit of its own. This runner starts each program a second late.
    cat > "$work/delayed-runner.sh" <<'SCRIPT'
#!/bin/sh
sleep 1
exec "$@"
SCRIPT
    chmod +x "$work/delayed-runner.sh"
    expect_run 0 "$work/suite.build" --filter='tests.runner::isolated_*' --timeout-ms=300 \
        --runner="$work/delayed-runner.sh"
    expect_text "Result: 2 passed, 0 failed, 0 errors"
    expect_run 2 "$work/suite.build" --filter='tests.runner::isolated_*' --start-timeout-ms=300 \
        --runner="$work/delayed-runner.sh"
    expect_text "ERROR tests.runner::isolated_writer (the test program did not start: timeout)"
    expect_text "Result: 0 passed, 0 failed, 2 errors"
    # The baseline duration that derives a mutant's limit leaves the start out as well. Twice the
    # baseline is below the 200 ms floor, so the slow mutant survives only in the confirming run.
    # Counting the start would allow it more than two seconds, and it would not be retried.
    expect_run 0 "$work/suite.build" --mutate --timeout-multiplier=2 --filter=tests.runner::slow_mutant_survives \
        --runner="$work/delayed-runner.sh"
    expect_text "Mutation score: 0% (0 killed, 1 survived, 0 uncovered, 0 errors)"
    report=$(printf '%s\n' "$result" | sed -n 's/^Tests: //p')
    grep -q '^Time: .*; 1 runs retried after the derived timeout, 1 of them finished$' "$report/mutation.log" ||
        fail "the start of the baseline run counted toward its duration"
    # A start record that appears only after the start limit does not count. This runner stops ccx,
    # lets the program write its records, and resumes ccx past the limit while it still runs.
    cat > "$work/suspending-runner.sh" <<'SCRIPT'
#!/bin/sh
kill -STOP "$PPID"
"$@" &
program=$!
sleep 1
kill -CONT "$PPID"
wait "$program"
status=$?
sleep 1
exit "$status"
SCRIPT
    chmod +x "$work/suspending-runner.sh"
    expect_run 2 "$work/suite.build" --filter=tests.runner::isolated_writer --start-timeout-ms=400 \
        --runner="$work/suspending-runner.sh"
    expect_text "ERROR tests.runner::isolated_writer (the test program did not start: timeout)"
    # A confirming run that does not start in time says nothing about the mutant. This runner holds
    # back only the confirming runs, whose outcome files end in .retry.
    cat > "$work/retry-runner.sh" <<'SCRIPT'
#!/bin/sh
for argument; do :; done
case "$argument" in
    *.retry) exec sleep 30 ;;
esac
exec "$@"
SCRIPT
    chmod +x "$work/retry-runner.sh"
    expect_run 2 "$work/suite.build" --mutate --timeout-multiplier=2 --start-timeout-ms=2000 \
        --filter=tests.runner::slow_mutant_survives --runner="$work/retry-runner.sh"
    expect_text "slow_delay mul.wrap.i64 -> add.wrap.i64 in tests.runner::slow_mutant_survives (the test program did not start: timeout)"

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

cat > "$work/reserved_dep.ccx" <<'SOURCE'
module tests.reserved_dep;
export int value(void) { return 42; }
SOURCE
printf 'module tests.reserved_dep %s/reserved_dep.ccx\n' "$work" >> "$work/reserved.build"
while IFS='|' read -r location source; do
    printf 'module tests.reserved;\n\n%b\n' "$source" > "$work/reserved.ccx"
    expect_run 2 "$work/reserved.build"
    expect_text "reserved.ccx:$location: assert is reserved in a native test root module"
done <<'CASES'
3:8|struct assert { int value; };
3:7|union assert { int value; };
3:6|enum assert { VALUE };
4:6|#test\nvoid assert(void) {}
4:23|#test\nvoid shadowed(void) { assert: ; }
4:64|#test\nvoid names(void) { int data[1]; span int view = data; foreach (assert in view) {} }
4:67|#test\nvoid names(void) { int data[1]; span int view = data; foreach (i, assert in view) {} }
4:29|#test\nvoid names(void) { heap int assert[1]; }
4:42|#test\nvoid names(void) { int data[1]; span int assert = data; }
3:30|import tests.reserved_dep as assert;
CASES
printf 'module tests.reserved;\n\n#test\nvoid __ccx_m_hidden(void) {}\n' > "$work/reserved.ccx"
expect_run 2 "$work/reserved.build"
expect_text "reserved.ccx:4:6: reserved method symbol prefix: __ccx_m_hidden"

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
#attr[noreturn]
static void stop(void) { for (;;) {} }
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

prune_reports build/test 'run-*'
