#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

cat > "$tmp/nodes" <<'IR'
!90 = x.references {all: [!8, !9, !7], global: @table, primary: @main}
!8 = distinct x.identity {friend: !7}
!9 = distinct x.identity {friend: !8}
!7 = distinct x.identity {friend: !9}
!3 = x.scalar {z: [-9223372036854775808, -7..12, 3:7, none, true, false], a: "# // \x00 \"quoted\"", raw: x"00AF", typ: type(ptr), where: "src.ccx":3:9, wide: 18446744073709551615, u: uint(7)}
!49 = x.scalar {u: uint(7), where: "src.ccx":3:9, wide: uint(18446744073709551615), a: "# // \x00 \"quoted\"", raw: x"00af", typ: type(ptr), z: [-9223372036854775808, -7 .. 12, 3:7, none, true, false]}
IR

cat > "$tmp/core" <<'IR'
global @table data 1, 1 = {42};
func @main() -> i32 {
entry:
  %pointer = addr @table
  %result = load i8u %pointer
  ret %result
}
IR

for target in riscv64-linux-lp64 aarch64-macos-lp64 wasm32-none; do
    printf 'ir 1\ntarget %s\n' "$target" > "$tmp/header"
    cat "$tmp/header" "$tmp/nodes" "$tmp/core" > "$tmp/input.ir"
    cat "$tmp/header" "$tmp/core" > "$tmp/plain.ir"
    for level in 0 1; do
        "$ccx" "-O$level" --emit=ir "$tmp/input.ir" -o "$tmp/once.ir"
        "$ccx" "-O$level" --emit=ir "$tmp/once.ir" -o "$tmp/twice.ir"
        cmp "$tmp/once.ir" "$tmp/twice.ir"
        test "$(grep -c '^!' "$tmp/once.ir")" -eq 5
        grep -Fxq '!2 = distinct x.identity {friend: !4}' "$tmp/once.ir"
        grep -Fxq '!1 = x.references {all: [!2, !3, !4], global: @table, primary: @main}' "$tmp/once.ir"
        "$ccx" "-O$level" --emit=obj "$tmp/twice.ir" -o "$tmp/annotated.o"
        "$ccx" "-O$level" --emit=obj "$tmp/plain.ir" -o "$tmp/plain.o"
        cmp "$tmp/annotated.o" "$tmp/plain.o"
    done
done

cat > "$tmp/interleaved.ir" <<'IR'
ir 1
target riscv64-linux-lp64
!5 = x.early {}
!9 = distinct x.identity {ref: !6}
!6 = x.later {}
IR
for level in 0 1; do
    "$ccx" "-O$level" --emit=ir "$tmp/interleaved.ir" -o "$tmp/interleaved-once.ir"
    "$ccx" "-O$level" --emit=ir "$tmp/interleaved-once.ir" -o "$tmp/interleaved-twice.ir"
    cmp "$tmp/interleaved-once.ir" "$tmp/interleaved-twice.ir"
    grep -Fxq '!2 = distinct x.identity {ref: !3}' "$tmp/interleaved-once.ir"
    grep -Fxq '!3 = x.later {}' "$tmp/interleaved-once.ir"
done

{
    printf '%s\n' 'ir 1' 'target riscv64-linux-lp64'
    i=1
    while [ "$i" -lt 260 ]; do
        printf '!%d = x.chain {next: !%d}\n' "$i" "$((i + 1))"
        i=$((i + 1))
    done
    printf '!260 = x.end {}\n'
} > "$tmp/chain.ir"
"$ccx" --emit=ir "$tmp/chain.ir" -o "$tmp/chain-once.ir"
"$ccx" --emit=ir "$tmp/chain-once.ir" -o "$tmp/chain-twice.ir"
cmp "$tmp/chain-once.ir" "$tmp/chain-twice.ir"
test "$(grep -c '^!' "$tmp/chain-once.ir")" -eq 260

cat > "$tmp/locals.ir" <<'IR'
ir 1
target riscv64-linux-lp64
!11 = distinct x.user {peer: !12}
!12 = distinct x.user {source: !13, peer: !11}
!13 = x.deleted {block: @main^unused}
!14 = x.survives {definition: @main%value, entry: @main^entry, instruction: op(@main%result)}
!15 = distinct x.extra_deleted {block: @main^unused, other: !16}
!17 = distinct x.extra_live {other: !18}
!16 = x.early {}
!18 = x.later {}
func @main(%value: i32) -> i32 {
entry:
  %result = add.wrap.i32 %value, 5
  ret %result
unused:
  ret 17
}
IR

for level in 0 1; do
    "$ccx" "-O$level" --emit=ir "$tmp/locals.ir" -o "$tmp/locals-once.ir"
    "$ccx" "-O$level" --emit=ir "$tmp/locals-once.ir" -o "$tmp/locals-twice.ir"
    cmp "$tmp/locals-once.ir" "$tmp/locals-twice.ir"
    grep -Eq '^!.*x\.survives \{definition: @main%value, entry: @main\^entry, instruction: op\(@main%result\)\}$' "$tmp/locals-once.ir"
    if [ "$level" -eq 0 ]; then
        test "$(grep -c '^!' "$tmp/locals-once.ir")" -eq 8
        grep -Fq 'x.deleted {block: @main^unused}' "$tmp/locals-once.ir"
    else
        test "$(grep -c '^!' "$tmp/locals-once.ir")" -eq 4
        grep -Fxq '!2 = distinct x.extra_live {other: !4}' "$tmp/locals-once.ir"
    fi
done

cat > "$tmp/rewrite.ir" <<'IR'
ir 1
target wasm32-none
!11 = x.instruction {ref: op(@main%result)}
!12 = x.definition {ref: @main%result}
!13 = x.block {ref: @main^entry}
!14 = x.symbol {ref: @main}
func @main(%input: i32) -> i32 {
entry:
  %result = mul.wrap.i32 %input, 4
  ret %result
}
IR
"$ccx" -O0 --emit=ir "$tmp/rewrite.ir" -o "$tmp/unrewritten.ir"
"$ccx" -O1 --emit=ir "$tmp/rewrite.ir" -o "$tmp/rewritten.ir"
test "$(grep -c '^!' "$tmp/unrewritten.ir")" -eq 4
grep -Fq 'mul.wrap.i32 %input, 4' "$tmp/unrewritten.ir"
test "$(grep -c '^!' "$tmp/rewritten.ir")" -eq 1
grep -Fxq '!1 = x.symbol {ref: @main}' "$tmp/rewritten.ir"
grep -Fq 'shl.i32 %input, 2' "$tmp/rewritten.ir"

# Accepted raw string bytes should fit the same read limit after writing them back.
python3 - "$tmp" <<'PY'
from pathlib import Path
import sys

root = Path(sys.argv[1])
for name, data in (('utf8', '测'.encode('utf-8') * 1_450_000),
                   ('controls', b'\t\v\x7f' * 2_900_000)):
    (root / f'{name}.ir').write_bytes(b'ir 1\ntarget riscv64-linux-lp64\n!1 = x.bytes {value: "'
                                       + data + b'"}\n')
PY
for sample in utf8 controls; do
    "$ccx" --emit=ir "$tmp/$sample.ir" -o "$tmp/$sample-once.ir"
    "$ccx" --emit=ir "$tmp/$sample-once.ir" -o "$tmp/$sample-twice.ir"
    cmp "$tmp/$sample-once.ir" "$tmp/$sample-twice.ir"
done

reject_attribute()
{
    message=$1
    shift
    printf '%s\n' 'ir 1' 'target riscv64-linux-lp64' "$@" > "$tmp/rejected.ir"
    for level in 0 1; do
        status=0
        "$ccx" "-O$level" --emit=ir "$tmp/rejected.ir" -o "$tmp/rejected-output.ir" 2> "$tmp/diagnostic" || status=$?
        test "$status" -eq 1
        test ! -e "$tmp/rejected-output.ir"
        grep -Fq "$message" "$tmp/diagnostic"
    done
}

reject_attribute 'undefined IR attribute node' '!9 = x.check {node: !8}'
reject_attribute 'duplicate IR attribute node' '!9 = x.check {}' '!9 = x.check {}'
reject_attribute 'cycle between shared IR attribute nodes' '!1 = x.check {b: !2}' '!2 = x.check {a: !1}'
reject_attribute 'unknown IR attribute node kind' '!1 = wrong.kind {}'
reject_attribute 'unknown IR attribute symbol: missing' '!1 = x.check {symbol: @missing}'
reject_attribute 'IR attribute local reference requires a function body: missing' '!1 = x.check {block: @missing^entry}'
reject_attribute 'unknown IR attribute block: missing' '!1 = x.check {block: @f^missing}' 'func @f() -> void { entry: ret }'
reject_attribute 'unknown IR attribute definition: missing' '!1 = x.check {definition: @f%missing}' 'func @f() -> void { entry: ret }'
reject_attribute 'IR attribute operation requires an instruction result: arg' '!1 = x.check {instruction: op(@f%arg)}' 'func @f(%arg: i32) -> i32 { entry: ret %arg }'
reject_attribute 'duplicate IR attribute field' '!1 = x.check {a: 1, a: 2}'
reject_attribute 'invalid IR attribute hex byte' '!1 = x.check {bytes: x"a"}'
reject_attribute 'unterminated quoted IR attribute value' '!1 = x.check {name: "missing}'
reject_attribute 'IR attribute ratio requires a nonnegative numerator and positive denominator' '!1 = x.check {ratio: 1:0}'
reject_attribute 'IR attribute range is reversed' '!1 = x.check {range: 2..-4}'
