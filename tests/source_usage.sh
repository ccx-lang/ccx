#!/bin/sh
set -eu

ccx=$1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM

cat > "$work/build.ccx" <<MANIFEST
target targets/riscv64-linux-lp64.target
module tests.usage $work/usage.ccx
entry tests.usage
MANIFEST
cp "$work/build.ccx" "$work/test.build"
printf 'test-source tests.usage %s/test.ccx\n' "$work" >> "$work/test.build"

expect_unused() {
    expected_status=$1
    name=$2
    shift 2
    status=0
    result=$("$ccx" "$@" 2>&1) || status=$?
    if [ "$status" -ne "$expected_status" ] ||
        ! printf '%s\n' "$result" | grep -Fq "unreferenced private definition: ccx.module.tests.usage.$name"; then
        printf 'expected an unused definition for %s, got status %s\n%s\n' "$name" "$status" "$result" >&2
        exit 1
    fi
}

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
int main(void) { return 0; }
static int tested_only(void) { return 21; }
SOURCE
cat > "$work/test.ccx" <<'SOURCE'
module tests.usage;
#test
void sees_private_definition(void) { assert(tested_only() == 21); }
SOURCE
expect_unused 1 tested_only build "$work/test.build" -o "$work/ordinary"
expect_unused 2 tested_only test "$work/test.build" --list

sed 's/static int tested_only(void) { return 21; }/static int tested_only = 21;/' "$work/usage.ccx" > "$work/object.ccx"
mv "$work/object.ccx" "$work/usage.ccx"
sed 's/tested_only()/tested_only/' "$work/test.ccx" > "$work/data-test.ccx"
mv "$work/data-test.ccx" "$work/test.ccx"
expect_unused 1 tested_only build "$work/test.build" --emit=obj -o "$work/ordinary.o"
expect_unused 2 tested_only test "$work/test.build" --list

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
static int first(void);
static int second(void) { return first(); }
static int first(void) { return second(); }
int main(void) { return 0; }
SOURCE
expect_unused 1 second build "$work/build.ccx" --emit=host-c -o "$work/ordinary.c"

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
struct Hidden { int value; };
impl Hidden {
    int idle(void) const { return self->value; }
}
int main(void) { return 0; }
SOURCE
status=0
result=$("$ccx" build "$work/build.ccx" --emit=obj -o "$work/ordinary.o" 2>&1) || status=$?
[ "$status" -eq 1 ]
printf '%s\n' "$result" | grep -Eq 'unreferenced private definition: __ccx_m_.*_idle$'

printf 'static int separate(void) { return 1; }\nint main(void) { return 0; }\n' > "$work/ordinary.c"
"$ccx" --target=riscv64-linux-lp64 --emit=obj "$work/ordinary.c" -o "$work/ordinary.o"

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
static int addressed(void) { return 3; }
static int leaf = 7;
static int *middle = &leaf;
static int size_only;
static int bound_only;
export int (*callback)(void) = addressed;
export int **root = &middle;
export char bound[sizeof bound_only];
int main(void) { return sizeof size_only + callback() - **root; }
SOURCE
"$ccx" build "$work/build.ccx" -o "$work/ordinary"
printf 'module tests.usage;\n#test\nvoid passes(void) { assert(1); }\n' > "$work/test.ccx"
"$ccx" test "$work/test.build" --list

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
static int a(void) { return 1; }
static int b(void) { return 2; }
SOURCE
cat > "$work/wasm.build" <<MANIFEST
target targets/wasm32-none.target
module tests.usage $work/usage.ccx
wasm-export a tests.usage::a
wasm-export b tests.usage::b
MANIFEST
"$ccx" build "$work/wasm.build" --emit=obj -o "$work/selected.o"
for pass in cold warm; do
    "$ccx" build "$work/wasm.build" --cache-dir="$work/cache" --stats="$work/$pass.stats" -o "$work/$pass.wasm"
done
grep -Fxq 'reused 1' "$work/warm.stats"
cmp "$work/cold.wasm" "$work/warm.wasm"
sed '/^wasm-export b /d' "$work/wasm.build" > "$work/one-export.build"
expect_unused 1 b build "$work/one-export.build" --cache-dir="$work/cache" -o "$work/unselected.wasm"
expect_unused 1 b build "$work/one-export.build" --emit=obj -o "$work/unselected.o"
