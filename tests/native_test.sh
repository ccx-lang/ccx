#!/bin/sh
set -eu

ccx=$1
runner=
target=targets/riscv64-linux-lp64.target
case "$(uname -s):$(uname -m)" in
    Darwin:arm64) target=targets/aarch64-macos-lp64.target ;;
    Darwin:x86_64) target=targets/x86-64-macos-lp64.target ;;
    Linux:riscv64) ;;
    *) runner=${QEMU_RISCV64:-$(command -v qemu-riscv64 || true)} ;;
esac

"$ccx" test tests/native/bytes.build --list --filter=compar > /dev/null
case "$(uname -s):$(uname -m):$runner" in
    Linux:riscv64:*|Darwin:arm64:*|Darwin:x86_64:*) ;;
    *:) exit 0 ;;
esac

run_tests() {
    if [ -n "$runner" ]; then
        "$ccx" test "$@" --target-file="$target" --runner="$runner"
    else
        "$ccx" test "$@" --target-file="$target"
    fi
}

run_tests tests/native/bytes.build
run_tests tests/native/bytes.build --mutate --min-mutation-score=75
work=$(mktemp -d)
trap 'rm -f "$work/suite.ccx" "$work/suite.build"; rmdir "$work"' EXIT
cat > "$work/suite.ccx" <<'SOURCE'
module tests.runner;
static int state;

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

static int add(int a, int b) {
    return a + b;
}

static int below(int value) {
    return value < 7;
}

static int unused(int value) {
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
SOURCE
cat > "$work/suite.build" <<MANIFEST
module tests.runner $work/suite.ccx
test tests.runner
MANIFEST
run_tests "$work/suite.build" --filter=isolated
status=0
result=$(run_tests "$work/suite.build" --filter=fails) || status=$?
test "$status" -eq 1
case "$result" in
    *"assertion failed: 2 + 2 == 5"*) ;;
    *) printf '%s\n' "$result" >&2; exit 1 ;;
esac

status=0
result=$(run_tests "$work/suite.build" --filter=loops --timeout-ms=500) || status=$?
test "$status" -eq 1
case "$result" in
    *"loops (timeout)"*) ;;
    *) printf '%s\n' "$result" >&2; exit 1 ;;
esac

result=$(run_tests "$work/suite.build" --filter=detects_mutations --mutate)
case "$result" in
    *"Mutation score: 33% (1 killed, 1 survived, 1 uncovered, 0 errors)"*) ;;
    *) printf '%s\n' "$result" >&2; exit 1 ;;
esac
status=0
run_tests "$work/suite.build" --filter=detects_mutations --mutate --min-mutation-score=34 > /dev/null || status=$?
test "$status" -eq 1
run_tests "$work/suite.build" --filter=detects_control_mutations --mutate --min-mutation-score=100
