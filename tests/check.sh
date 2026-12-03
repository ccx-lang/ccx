#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

cat > "$tmp/constant.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @answer() -> i32 {
entry:
  ret 42
}
IR

"$ccx" target check targets/riscv64-linux-lp64.target
"$ccx" --input=ir --emit=bin "$tmp/constant.ir" -o "$tmp/constant.bin"
bytes=$(od -An -tx1 -v "$tmp/constant.bin" | tr -d '[:space:]')
test "$bytes" = 1305a00267800000

# Changing only the target package changes the encoding.
sed 's/rule const addi (/rule const addiw (/' targets/riscv64-linux-lp64.target > "$tmp/changed.target"
"$ccx" --target-file="$tmp/changed.target" --emit=bin "$tmp/constant.ir" -o "$tmp/changed.bin"
bytes=$(od -An -tx1 -v "$tmp/changed.bin" | tr -d '[:space:]')
test "$bytes" = 1b05a00267800000

"$ccx" --input=ir --emit=obj tests/rv64.ir -o "$tmp/main.o"
"$ccx" --input=ir --emit=exe tests/rv64.ir -o "$tmp/main"
"$ccx" --input=ir --emit=exe tests/rv64.ir -o "$tmp/again"
cmp "$tmp/main" "$tmp/again"
test -x "$tmp/main"
test "$(od -An -tx1 -j 16 -N 4 "$tmp/main.o" | tr -d '[:space:]')" = 0100f300
test "$(od -An -tx1 -j 16 -N 4 "$tmp/main" | tr -d '[:space:]')" = 0200f300

cat > "$tmp/caller.ir" <<'IR'
ir 1
target riscv64-linux-lp64
extern @increment(%n: i32) -> i32;
func @main() -> i32 {
entry:
  %result = call i32 @increment(41)
  ret %result
}
IR
cat > "$tmp/callee.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @increment(%n: i32) -> i32 {
entry:
  %result = add.wrap.i32 %n, 1
  ret %result
}
IR
"$ccx" --emit=obj "$tmp/caller.ir" -o "$tmp/caller.o"
"$ccx" --emit=obj "$tmp/callee.ir" -o "$tmp/callee.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/caller.o" "$tmp/callee.o" -o "$tmp/linked"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/callee.o" "$tmp/caller.o" -o "$tmp/reversed"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/caller.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "undefined linked symbol: increment" "$tmp/error"
test ! -e "$tmp/rejected"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/caller.o" "$tmp/callee.o" "$tmp/callee.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "duplicate linked symbol: increment" "$tmp/error"
test ! -e "$tmp/rejected"
sed 's/i32/i64/g' "$tmp/callee.ir" > "$tmp/incompatible.ir"
"$ccx" --emit=obj "$tmp/incompatible.ir" -o "$tmp/incompatible.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/caller.o" "$tmp/incompatible.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "incompatible linked function signatures: increment" "$tmp/error"
test ! -e "$tmp/rejected"
head -c 80 "$tmp/caller.o" > "$tmp/truncated.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/truncated.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "ELF range falls outside file" "$tmp/error"

cat > "$tmp/bad.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @main() -> i32 {
entry:
  cbr i32 0, left, right
left:
  %left_only = add.wrap.i32 1, 2
  br right
right:
  ret %left_only
}
IR
if "$ccx" --emit=bin "$tmp/bad.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "SSA definition does not dominate use" "$tmp/error"
test ! -e "$tmp/rejected"

sed 's/7 5 0 0/6 5 0 0/' targets/riscv64-linux-lp64.target > "$tmp/bad.target"
if "$ccx" target check "$tmp/bad.target" 2>"$tmp/error"; then
    exit 1
fi
grep -q "instruction fields overlap" "$tmp/error"

run_target()
{
    bin=$1
    status=0
    if [ -n "${QEMU_RISCV64:-}" ]; then
        "$QEMU_RISCV64" "$bin" || status=$?
    else
        "$bin" || status=$?
    fi
    test "$status" = 42
}

if [ -n "${QEMU_RISCV64:-}" ] || { [ "$(uname -s)" = Linux ] && [ "$(uname -m)" = riscv64 ]; }; then
    run_target "$tmp/main"
    run_target "$tmp/linked"
    run_target "$tmp/reversed"
fi
