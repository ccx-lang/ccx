#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=aarch64-macos-lp64

cat > "$tmp/frames.ir" <<'SOURCE'
ir 1
target aarch64-macos-lp64
func @frame_zero() -> i64 {
entry:
  ret 7
}
SOURCE
for size in 16 4080 4096 4112; do
    # A single eight-byte slot precedes the object with -O1 allocation.
    cat >> "$tmp/frames.ir" <<SOURCE
func @frame_$size(%input: i64) -> i64 {
entry:
  %object = alloc $((size - 8)), 8
  store volatile i64 %object, %input, align 8
  %loaded = load volatile i64 %object, align 8
  ret %loaded
}
SOURCE
done

# The loop redefines its short-lived values; %keep lives across every iteration.
cat >> "$tmp/frames.ir" <<'SOURCE'
func @frame_reuse(%input: i64) -> i64 {
entry:
  %keep = add.wrap.i64 %input, 17
  br loop(%input, 2)
loop(%state: i64, %left: i64):
SOURCE
previous=%state
for index in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24; do
    printf '  %%sum%s = add.wrap.i64 %s, 3\n' "$index" "$previous" >> "$tmp/frames.ir"
    previous=%sum$index
done
cat >> "$tmp/frames.ir" <<'SOURCE'
  %again = cmp lt.u i64 1, %left
  %remaining = sub.wrap.i64 %left, 1
  cbr i32 %again, loop(%sum24, %remaining), finish(%sum24)
finish(%last: i64):
  %result = add.wrap.i64 %last, %keep
  ret %result
}
SOURCE

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>
#include <stdint.h>

extern uint64_t frame_zero(void);
extern uint64_t frame_reuse(uint64_t);
extern uint64_t frame_16(uint64_t);
extern uint64_t frame_4080(uint64_t);
extern uint64_t frame_4096(uint64_t);
extern uint64_t frame_4112(uint64_t);

int main(void)
{
    const uint64_t input = UINT64_C(0xA5D423FA89D76102);
    assert(frame_zero() == 7);
    assert(frame_reuse(input) == 2 * input + 161);
    assert(frame_16(input) == input);
    assert(frame_4080(input - 1) == input - 1);
    assert(frame_4096(input + 3) == input + 3);
    assert(frame_4112(input - 5) == input - 5);
}
SOURCE

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$tmp/frames.ir" -o "$tmp/$opt.o"
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$tmp/$opt.o" -o "$tmp/run"
    "$tmp/run"
done

otool -tvV "$tmp/O1.o" > "$tmp/out.s"
stack_operations() {
    awk -v symbol="_$1:" '
        $0 == symbol { body = 1; next }
        body && /^[^[:space:]]+:/ { exit }
        body && ($2 == "add" || $2 == "sub") && $3 == "sp," && $4 == "sp," {
            $1 = ""
            sub(/^ +/, "")
            print
        }
    ' "$tmp/out.s"
}

test -z "$(stack_operations frame_zero)"
cat > "$tmp/expected" <<'SOURCE'
sub sp, sp, #0x10
add sp, sp, #0x10
sub sp, sp, #0xff0
add sp, sp, #0xff0
sub sp, sp, #0x1, lsl #12
add sp, sp, #0x1, lsl #12
add sp, sp, x11
add sp, sp, x11
SOURCE
for size in 16 4080 4096 4112; do
    stack_operations "frame_$size"
done > "$tmp/actual"
diff -u "$tmp/expected" "$tmp/actual"

# 16 bytes for the edge copy, 40 for persistent values and 24 for live locals.
otool -tvV "$tmp/O0.o" > "$tmp/out.s"
stack_operations frame_reuse | grep -Fx 'add sp, sp, #0x50'

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed '/^abi\.leaf\.registers /,$d' "targets/$target.target" > "$tmp/plain.target"
sed -n '/^opt\.stack\.adjust /,/^}$/p' "targets/$target.target" > "$tmp/stack.rules"
cat "$tmp/plain.target" "$tmp/stack.rules" > "$tmp/stack.target"
cat > "$tmp/main.ccx" <<'SOURCE'
module tests.stack_adjust;
int main(int argc, char **argv)
{
    volatile long value = argc + 41;
    return argv && value == 42 ? 0 : 1;
}
SOURCE
cat > "$tmp/main.build" <<MANIFEST
target $tmp/plain.target
module tests.stack_adjust $tmp/main.ccx
entry tests.stack_adjust
MANIFEST
"$ccx" --target-file="$tmp/plain.target" --emit=obj -O0 "$tmp/main.ccx" -o "$tmp/plain-cold.o"
"$ccx" --target-file="$tmp/stack.target" --emit=obj -O0 "$tmp/main.ccx" -o "$tmp/stack-cold.o"
cmp "$tmp/plain-cold.o" "$tmp/stack-cold.o"

for opt in O0 O1; do
    "$ccx" build "$tmp/main.build" "-$opt" --cache-dir="$tmp/cache" -o "$tmp/plain-$opt"
    "$ccx" build "$tmp/main.build" --target-file="$tmp/stack.target" "-$opt" \
        --cache-dir="$tmp/cache" --stats="$tmp/stack.stats" -o "$tmp/stack-$opt"
    if [ "$opt" = O0 ]; then
        grep -Fxq 'reused 1' "$tmp/stack.stats"
        cmp "$tmp/plain-$opt" "$tmp/stack-$opt"
    else
        grep -Fxq 'reused 0' "$tmp/stack.stats"
        if cmp -s "$tmp/plain-$opt" "$tmp/stack-$opt"; then exit 1; fi
    fi
    "$tmp/plain-$opt"
    "$tmp/stack-$opt"
done
"$ccx" --target-file="$tmp/stack.target" --emit=obj -O1 "$tmp/main.ccx" -o "$tmp/stack.o"
"$ccx" --target-file="$tmp/plain.target" --emit=exe "$tmp/stack.o" -o "$tmp/linked"
"$tmp/linked"

sed '/^  insn subi\.sp /s/u 12 0) { 10 12 0 0; }/u 11 0) { 10 11 0 0; }/' \
    "$tmp/stack.target" > "$tmp/narrow.target"
if "$ccx" --target-file="$tmp/narrow.target" --emit=obj -O1 "$tmp/frames.ir" -o "$tmp/invalid.o" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'invalid immediate stack adjustment rule.*adjust.down' "$tmp/error"
