#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
host=$(uname -s):$(uname -m)
printf 'int increment(int value) { return value + 2; }\n' > "$tmp/increment.c"

run()
{
    status=0
    "$@" || status=$?
    test "$status" -eq 42
}

run_target()
{
    profile=$1
    executable=$2
    case "$profile:$host" in
        riscv64-linux-lp64:Linux:riscv64|aarch64-linux-lp64:Linux:aarch64|x86-64-linux-lp64:Linux:x86_64)
            run "$executable"
            ;;
        riscv64-linux-lp64:Linux:*)
            runner=${QEMU_RISCV64:-$(command -v qemu-riscv64 || true)}
            if [ -n "$runner" ]; then run "$runner" "$executable"; fi
            ;;
        aarch64-linux-lp64:Linux:*)
            runner=${QEMU_AARCH64:-$(command -v qemu-aarch64 || true)}
            if [ -n "$runner" ]; then run "$runner" "$executable"; fi
            ;;
        x86-64-linux-lp64:Linux:*)
            runner=${QEMU_X86_64:-$(command -v qemu-x86_64 || true)}
            if [ -n "$runner" ]; then run "$runner" "$executable"; fi
            ;;
        aarch64-macos-lp64:Darwin:arm64)
            run "$executable"
            ;;
        x86-64-macos-lp64:Darwin:*)
            if /usr/bin/arch -x86_64 /usr/bin/true 2>/dev/null; then
                run /usr/bin/arch -x86_64 "$executable"
            fi
            ;;
    esac
}

for target in riscv64-linux-lp64 aarch64-linux-lp64 x86-64-linux-lp64 aarch64-macos-lp64 x86-64-macos-lp64; do
    sed "s/^target .*/target $target/" tests/optimize.ir > "$tmp/input.ir"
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

    for fixture in tests/optimize.ir tests/ir_operations.ir tests/promote.ir; do
        sed "s/^target .*/target $target/" "$fixture" > "$tmp/input.ir"
        for opt in -O0 -O1; do
            "$ccx" --emit=exe "$opt" "$tmp/input.ir" -o "$tmp/test"
            run_target "$target" "$tmp/test"
        done
    done
    for opt in -O0 -O1; do
        "$ccx" --target="$target" --emit=exe "$opt" tests/promote.c -o "$tmp/test"
        run_target "$target" "$tmp/test"
    done
    for fixture in tests/aggregate_returns.c tests/volatile.c; do
        "$ccx" --target="$target" --emit=exe -O1 "$fixture" -o "$tmp/test"
        run_target "$target" "$tmp/test"
    done
    "$ccx" --target="$target" --emit=obj -O1 tests/callbacks.c -o "$tmp/callbacks.o"
    "$ccx" --target="$target" --emit=obj -O1 "$tmp/increment.c" -o "$tmp/increment.o"
    "$ccx" --target="$target" --emit=exe "$tmp/callbacks.o" "$tmp/increment.o" -o "$tmp/test"
    run_target "$target" "$tmp/test"
done

"$ccx" --emit=ir -O1 tests/promote.ir -o "$tmp/promoted.ir"
grep -q '^join(%existing: i32, %ccx.ssa.0: i32):$' "$tmp/promoted.ir"
grep -q '^  br join(9, 33)$' "$tmp/promoted.ir"
grep -q '^  br join(10, 32)$' "$tmp/promoted.ir"
if grep -q '^unreachable_predecessor:' "$tmp/promoted.ir"; then exit 1; fi
for symbol in maybe_uninitialized narrow_access overlapping_type_access; do
    sed -n "/^func @$symbol(/,/^}/p" "$tmp/promoted.ir" > "$tmp/guarded.ir"
    grep -q '^  %slot = alloc ' "$tmp/guarded.ir"
    grep -q ' = load ' "$tmp/guarded.ir"
done
sed -n '/^func @pointer_value(/,/^}/p' "$tmp/promoted.ir" | grep -q '^  ret %input$'
"$ccx" --emit=ir -O1 "$tmp/promoted.ir" -o "$tmp/promoted_again.ir"
cmp "$tmp/promoted.ir" "$tmp/promoted_again.ir"

"$ccx" --emit=ir -O1 tests/promote.c -o "$tmp/promoted_c.ir"
sed -n '/^func @loop_accumulate(/,/^}/p' "$tmp/promoted_c.ir" > "$tmp/promoted_loop.ir"
grep -Eq '^b[0-9]+\(%ccx\.ssa\.0: i32, %ccx\.ssa\.1: i32\):$' "$tmp/promoted_loop.ir"
if grep -Eq ' alloc | load | store ' "$tmp/promoted_loop.ir"; then exit 1; fi
sed -n '/^func @escaped_local(/,/^}/p' "$tmp/promoted_c.ir" | grep -q ' = alloc '
sed -n '/^func @volatile_local(/,/^}/p' "$tmp/promoted_c.ir" | grep -q 'load volatile'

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

printf 'int main(void) { return 6 * 7; }\n' > "$tmp/constant.c"
"$ccx" --emit=ir -O1 "$tmp/constant.c" -o "$tmp/c.ir"
grep -q '^  ret 42$' "$tmp/c.ir"
printf 'target targets/riscv64-linux-lp64.target\nsource %s\n' "$tmp/constant.c" > "$tmp/legacy.ccx"
"$ccx" build "$tmp/legacy.ccx" -O1 -o "$tmp/legacy"
run_target riscv64-linux-lp64 "$tmp/legacy"

cat > "$tmp/module.ccx" <<'SOURCE'
module test.optimize;
int main(void) { return 6 * 7; }
SOURCE
printf 'target targets/riscv64-linux-lp64.target\nmodule test.optimize %s\nentry test.optimize\n' "$tmp/module.ccx" > "$tmp/build.ccx"
"$ccx" build "$tmp/build.ccx" --cache-dir="$tmp/cache" -o "$tmp/default"
"$ccx" build "$tmp/build.ccx" -O0 --cache-dir="$tmp/cache" --stats="$tmp/stats" -o "$tmp/explicit"
cmp "$tmp/default" "$tmp/explicit"
grep -q '^reused 1$' "$tmp/stats"
"$ccx" build "$tmp/build.ccx" -O1 --cache-dir="$tmp/cache" --stats="$tmp/stats" -o "$tmp/first"
grep -q '^generated 1$' "$tmp/stats"
grep -q '^reused 0$' "$tmp/stats"
"$ccx" build "$tmp/build.ccx" -O1 --cache-dir="$tmp/cache" --stats="$tmp/stats" -o "$tmp/warm"
cmp "$tmp/first" "$tmp/warm"
grep -q '^reused 1$' "$tmp/stats"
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
reject 'unsupported optimization option' --emit=exe -O2 "$tmp/constant.c"
reject 'duplicate optimization option' build "$tmp/build.ccx" -O0 -O1
reject 'optimization requires machine code' build "$tmp/build.ccx" --emit=host-c -O1
reject 'optimization requires C or IR input' --target=riscv64-linux-lp64 --emit=exe -O1 "$tmp/module.o"
sed 's/%dead_value = mul.wrap.i32/%dead_value = unknown.i32/' tests/optimize.ir > "$tmp/bad.ir"
reject 'target lacks arithmetic rule: unknown.i32' --emit=ir -O1 "$tmp/bad.ir"
sed 's/store i32 %slot, 123/store i32 %undefined, 123/' tests/optimize.ir > "$tmp/bad.ir"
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
printf 'int table[65536] = {42};\nint main(void) { return table[0]; }\n' > "$tmp/large.c"
previous=
for target in aarch64-macos-lp64 x86-64-macos-lp64 riscv64-linux-lp64; do
    for round in 1 2 3; do
        for fixture in "$tmp/large.c" "$tmp/constant.c"; do
            "$ccx" --target="$target" --emit=exe "$fixture" -o "$tmp/replaced"
            run_target "$target" "$tmp/replaced"
            inode=$(ls -i "$tmp/replaced" | awk '{print $1}')
            test "$inode" != "$previous"
            previous=$inode
        done
    done
done
(umask 022; "$ccx" --emit=ir "$tmp/constant.c" -o "$tmp/mode.ir")
(umask 077; "$ccx" --emit=obj "$tmp/constant.c" -o "$tmp/mode.o"; "$ccx" --emit=exe "$tmp/constant.c" -o "$tmp/replaced")
test "$(ls -ld "$tmp/mode.ir" | cut -c1-10)" = -rw-r--r--
test "$(ls -ld "$tmp/mode.o" | cut -c1-10)" = -rw-------
test "$(ls -ld "$tmp/replaced" | cut -c1-10)" = -rwxr-xr-x
mkdir "$tmp/directory_output"
refuse 'cannot write output' --emit=exe "$tmp/constant.c" -o "$tmp/directory_output"
if [ "$(id -u)" -ne 0 ]; then
    mkdir "$tmp/read_only"
    chmod 555 "$tmp/read_only"
    refuse 'cannot open output' --emit=exe "$tmp/constant.c" -o "$tmp/read_only/test"
    test -z "$(ls -A "$tmp/read_only")"
    chmod 755 "$tmp/read_only"
fi
"$ccx" --emit=exe "$tmp/constant.c" -o /dev/null
test -c /dev/null

# Outputs may not name an input or another output, compared after lexical normalization.
cp "$tmp/constant.c" "$tmp/victim.c"
for output in "$tmp/victim.c" "$tmp/./victim.c" "$tmp//victim.c" "$tmp/directory_output/../victim.c"; do
    refuse 'output path matches input' --emit=exe "$tmp/victim.c" -o "$output"
done
cmp "$tmp/constant.c" "$tmp/victim.c"
cp targets/riscv64-linux-lp64.target "$tmp/rv64.target"
refuse 'output path matches input' --target-file="$tmp/rv64.target" --emit=exe "$tmp/constant.c" -o "$tmp/./rv64.target"
cmp targets/riscv64-linux-lp64.target "$tmp/rv64.target"
refuse 'output path matches input' --emit=exe --coverage-map="$tmp/./victim.c" "$tmp/victim.c" -o "$tmp/covered"
refuse 'coverage map path matches executable output' --emit=exe --coverage-map="$tmp//covered" "$tmp/victim.c" -o "$tmp/covered"
refuse 'unsupported or duplicate argument' --emit=exe --emit=ir "$tmp/constant.c" -o "$tmp/twice"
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
for cache in "$tmp/victim.c" "$tmp/victim.c/below"; do
    refuse 'cannot create directory' build "$tmp/build.ccx" --cache-dir="$cache" -o "$tmp/uncached"
    test ! -e "$tmp/uncached"
done
test -z "$(find "$tmp" -name '*.tmp.*')"
