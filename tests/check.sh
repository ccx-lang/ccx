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

if [ -n "${QEMU_RISCV64:-}" ]; then
    status=0
    "$QEMU_RISCV64" "$tmp/main" || status=$?
    test "$status" = 42
elif [ "$(uname -s)" = Linux ] && [ "$(uname -m)" = riscv64 ]; then
    status=0
    "$tmp/main" || status=$?
    test "$status" = 42
fi
