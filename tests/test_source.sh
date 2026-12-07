#!/bin/sh
set -eu

ccx=$1
test_target=${2:-}
runner=${3:-}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM

cat > "$work/implementation.ccx" <<'SOURCE'
module tests.attached;
import target.layout as layout;

typedef int Count;
enum Mode { STANDARD };
struct Item { int value; };
struct Input { Count count; };

impl Item {
    int get(void) const { return self->value; }
}
static int up(struct Input item) { return item.count + 1; }
int down(int n) { return n - 1; }

export extern "C" int release_answer(void)
{
    struct Item item = {42};
    return up((struct Input){down(item.get())});
}
SOURCE
cat > "$work/payload.ccx" <<'SOURCE'
module tests.payload;
export int expected(void) { return 13; }
SOURCE
cat > "$work/test.ccx" <<'SOURCE'
module tests.attached;
import tests.payload as payload;

static const Count sample = 12;
static int answer(void) { return up((struct Input){sample}) + layout::CHAR_BIT - 8; }

#test
#mutate[up, arithmetic]
void checks_private_types_and_static_functions_in_separate_test_files(void) { assert(answer() == payload::expected()); }

#test
#mutate[down, arithmetic]
void checks_unexported_function(void) { assert(down(answer()) == sample); }
SOURCE
cp "$work/implementation.ccx" "$work/implementation.original"
cp "$work/test.ccx" "$work/test.original"
cat > "$work/entry.ccx" <<'SOURCE'
module tests.attached_entry;
import tests.attached as attached;
int main(void) { return attached::release_answer(); }
SOURCE
cat > "$work/modules.build" <<MANIFEST
module tests.attached $work/implementation.ccx
module tests.payload $work/payload.ccx
MANIFEST
cp "$work/modules.build" "$work/test.build"
printf 'test-source tests.attached %s/test.ccx\n' "$work" >> "$work/test.build"

run() {
    if [ -n "$runner" ]; then
        "$ccx" test "$work/test.build" --target-file="$test_target" --runner="$runner" "$@"
    else
        "$ccx" test "$work/test.build" --target-file="$test_target" "$@"
    fi
}

expect_error() {
    expected_status=$1
    message=$2
    location=$3
    shift 3
    status=0
    result=$("$ccx" "$@" 2>&1) || status=$?
    if [ "$status" -ne "$expected_status" ] || ! printf '%s\n' "$result" | grep -Fq "$message" ||
        ! printf '%s\n' "$result" | grep -Fq "$location"; then
        printf 'expected %s at %s (status %s), got %s\n%s\n' \
            "$message" "$location" "$expected_status" "$status" "$result" >&2
        exit 1
    fi
}

reject_list() {
    expect_error 2 "$1" "$2" test "$work/test.build" \
        --target-file="${test_target:-targets/riscv64-linux-lp64.target}" --list
}

reject_declaration() {
    printf 'module tests.attached;\n%s\n' "$1" > "$work/test.ccx"
    reject_list "$2" "$work/test.ccx:2:"
}

reject_declaration 'typedef long Count;' 'test declaration shadows production name: Count'
reject_declaration 'enum Other { STANDARD };' 'test declaration shadows production name: STANDARD'
reject_declaration 'enum Mode { CUSTOM };' 'test declaration shadows production enum: Mode'
reject_declaration 'struct Item { int replacement; };' 'test declaration shadows production structure: Item'
reject_declaration 'impl Item { int other(void) { return 0; } }' \
    'test file cannot add methods to a production structure: Item'
reject_declaration 'int Item::get(void) const { return 0; }' \
    'test file cannot define a production method: Item::get'
cp "$work/test.original" "$work/test.ccx"

if [ -n "$test_target" ]; then
    for optimization in -O0 -O1; do
        result=$(run "$optimization")
        printf '%s\n' "$result" | grep -Fxq 'Result: 2 passed, 0 failed, 0 errors'
    done
    result=$(run --mutate --min-mutation-score=100)
    printf '%s\n' "$result" | grep -Fxq 'Baseline: 2 passed, 0 failed, 0 errors'
    printf '%s\n' "$result" | grep -Fxq 'Mutation score: 100% (2 killed, 0 survived, 0 uncovered, 0 errors)'
    printf '%s\n' "$result" | grep -Eq '^KILLED .*implementation\.ccx:[0-9:]+ tests\.attached::up '
    printf '%s\n' "$result" | grep -Eq '^KILLED .*implementation\.ccx:[0-9:]+ tests\.attached::down '
    result=$(run --coverage-map="$work/test.map")
    printf '%s\n' "$result" | grep -Fxq 'Result: 2 passed, 0 failed, 0 errors'
    grep -Fq "$work/test.ccx" "$work/test.map"
    cat > "$work/observer.ccx" <<'SOURCE'
module tests.observer;
import tests.attached as attached;
#test
#mutate[module attached, arithmetic]
void checks_production_scope(void) { assert(attached::release_answer() == 42); }
SOURCE
    cat >> "$work/test.build" <<MANIFEST
module tests.observer $work/observer.ccx
test tests.observer
MANIFEST
    result=$(run --mutate --min-mutation-score=100)
    printf '%s\n' "$result" | grep -Fxq 'Mutation score: 100% (2 killed, 0 survived, 0 uncovered, 0 errors)'
    exit 0
fi

different=0
compare() {
    if ! cmp "$work/without-test" "$work/artifact"; then
        printf 'test-source isolation failed for %s\n' "$*" >&2
        different=1
    fi
}

compare_builds() {
    cp "$work/base.build" "$work/build.ccx"
    "$ccx" build "$work/build.ccx" "$@" -o "$work/artifact"
    cp "$work/artifact" "$work/without-test"
    printf 'test-source tests.attached %s/test.ccx\n' "$work" >> "$work/build.ccx"
    for state in present changed missing; do
        case "$state" in
            present) cp "$work/test.original" "$work/test.ccx" ;;
            changed) printf 'this test file must not be read\n' > "$work/test.ccx" ;;
            missing) mv "$work/test.ccx" "$work/test.invalid" ;;
        esac
        "$ccx" build "$work/build.ccx" "$@" -o "$work/artifact"
        compare "$* ($state)"
    done
    cp "$work/test.original" "$work/test.ccx"
}

for target in riscv64-linux-lp64 aarch64-macos-lp64; do
    cat > "$work/base.build" <<MANIFEST
module tests.attached $work/implementation.ccx
module tests.payload $work/payload.ccx
module tests.attached_entry $work/entry.ccx
entry tests.attached_entry
MANIFEST
    for level in -O0 -O1; do
        compare_builds --target-file="targets/$target.target" "$level" --emit=obj
        compare_builds --target-file="targets/$target.target" "$level"
    done
done

cat > "$work/base.build" <<MANIFEST
module tests.attached $work/implementation.ccx
module tests.payload $work/payload.ccx
entry tests.attached
MANIFEST
compare_builds --target-file=targets/riscv64-linux-lp64.target --emit=host-c

sed 's/^int main(/export int bare_answer(/' "$work/entry.ccx" > "$work/bare-entry.ccx"
cat > "$work/base.build" <<MANIFEST
module tests.attached $work/implementation.ccx
module tests.payload $work/payload.ccx
module tests.attached_entry $work/bare-entry.ccx
link tests.attached_entry
runtime none
startup none
entry-symbol release_answer
memory-layout tests/targets/bare_elf.layout
MANIFEST
for level in -O0 -O1; do
    compare_builds --target-file=targets/riscv64-none-lp64.target "$level"
done

expect_error 1 'does not support test-source' "$work/test.build" build "$work/test.build" \
    --target-file=targets/wasm32-none.target -o "$work/rejected.wasm"
expect_error 2 'does not support test-source' "$work/test.build" test "$work/test.build" \
    --target-file=targets/wasm32-none.target --list

test_target=targets/riscv64-linux-lp64.target
result=$(run --list)
[ "$result" = "tests.attached::checks_private_types_and_static_functions_in_separate_test_files
tests.attached::checks_unexported_function" ]

printf 'int leaks(void) { return answer(); }\n' >> "$work/implementation.ccx"
reject_list 'unknown C identifier: answer' "$work/implementation.ccx:"
cp "$work/implementation.original" "$work/implementation.ccx"

printf '#test\nvoid misplaced(void) {}\n' >> "$work/implementation.ccx"
reject_list 'put #test in the registered test-source file' "$work/implementation.ccx:"
cp "$work/implementation.original" "$work/implementation.ccx"

printf 'module tests.wrong;\n' > "$work/test.ccx"
reject_list 'module declaration does not match manifest' "$work/test.ccx:"
cat "$work/test.original" > "$work/test.ccx"
printf 'int up(int n) { return n; }\n' >> "$work/test.ccx"
reject_list 'test declaration shadows production name: up' "$work/test.ccx:"
printf 'module tests.attached;\nimport target.layout as layout;\n' > "$work/test.ccx"
reject_list 'test import shadows production import alias: layout' "$work/test.ccx:"
printf 'module tests.attached;\nexport int exposed(void) { return 1; }\n' > "$work/test.ccx"
reject_list 'test source cannot export declarations' "$work/test.ccx:"
printf 'module tests.attached;\nextern "C" int exposed(void) { return 1; }\n' > "$work/test.ccx"
reject_list 'test source cannot declare extern "C" symbols' "$work/test.ccx:"

mv "$work/test.ccx" "$work/test.invalid"
reject_list 'cannot open input' "$work/test.ccx"
cp "$work/test.original" "$work/test.ccx"
cp "$work/test.build" "$work/test.manifest"
printf 'test-source tests.attached %s/test.ccx\n' "$work" >> "$work/test.build"
reject_list 'duplicate test-source for module' "$work/test.build:"
cp "$work/test.manifest" "$work/test.build"
printf 'test tests.attached\n' >> "$work/test.build"
reject_list 'module cannot use both test and test-source' "$work/test.build:"
cp "$work/test.manifest" "$work/test.build"

printf 'module tests.payload;\nimport tests.attached as attached;\n' > "$work/payload.ccx"
reject_list 'module import cycle reaches' "$work/test.ccx:2:"
cat > "$work/payload.ccx" <<'SOURCE'
module tests.attached.peer;
import tests.attached as attached;
#test
void attempts_private_access(void) { assert(attached::down(1) == 0); }
SOURCE
sed 's/tests.payload/tests.attached.peer/g' "$work/test.manifest" > "$work/test.build"
printf 'test tests.attached.peer\n' >> "$work/test.build"
printf 'module tests.attached;\n#test\nvoid smoke(void) { assert(up((struct Input){1}) == 2); }\n' > "$work/test.ccx"
reject_list 'module does not export identifier: down' "$work/payload.ccx:"

syntax_error='test syntax requires a test root; use test-source or a separate test module'
cat > "$work/production.build" <<MANIFEST
module tests.attached $work/implementation.ccx
entry tests.attached
test tests.attached
MANIFEST
for directive in test mutate; do
    case "$directive" in
        test) printf 'module tests.attached;\n#test\nvoid misplaced(void) {}\n' ;;
        mutate) printf 'module tests.attached;\n#mutate[absent]\n' ;;
    esac > "$work/implementation.ccx"
    for level in -O0 -O1; do
        expect_error 1 "$syntax_error" "$work/implementation.ccx:2:" build "$work/production.build" \
            --target-file="$test_target" "$level" --emit=obj -o "$work/rejected.o"
        expect_error 1 "$syntax_error" "$work/implementation.ccx:2:" build "$work/production.build" \
            --target-file="$test_target" "$level" -o "$work/rejected"
    done
    expect_error 1 "$syntax_error" "$work/implementation.ccx:2:" build "$work/production.build" \
        --target-file="$test_target" --emit=host-c -o "$work/rejected.c"
done

printf 'module tests.attached;\n#test\nvoid misplaced(void) {}\n' > "$work/implementation.ccx"
cat > "$work/dependency.build" <<MANIFEST
module tests.attached $work/implementation.ccx
module tests.attached.peer $work/payload.ccx
test tests.attached.peer
MANIFEST
expect_error 2 "$syntax_error" "$work/implementation.ccx:2:" test "$work/dependency.build" \
    --target-file="$test_target" --list

# A test registration does not reserve the identifier assert in an ordinary build.
cat > "$work/implementation.ccx" <<'SOURCE'
module tests.attached;
static int assert(int value) { return value; }
int main(void) { return assert(0); }
SOURCE
"$ccx" build "$work/production.build" --target-file="$test_target" -o "$work/ordinary-assert"

exit "$different"
