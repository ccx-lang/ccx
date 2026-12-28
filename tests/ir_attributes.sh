#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

cat > "$tmp/cold-source.ccx" <<'SOURCE'
module tests.cold_frontend;
extern "C" void observe(void);
#attr[noreturn] extern "C" void stop(void);

extern "C" int explicit_trap(int flag)
{
    if (flag) {
        observe();
        unreachable();
    }
    return 42;
}

export int view_check(span int view, unsigned index)
{
    return view[index];
}

extern "C" unsigned unevaluated(int flag)
{
    unsigned width = sizeof((unreachable(), 42));
    if (flag)
        stop();
    return width;
}

struct Holder { heap int value[]; };
static unsigned width = sizeof((unreachable(), 42));
export unsigned observed_width(void) { return width; }

export int assign_with_probe(span int values, unsigned index)
{
    heap struct Holder records[16];
    heap int replacement[1];
    records[values[index] + sizeof((unreachable(), 42)) - 4].value = replacement;
    return 42;
}
SOURCE
for level in 0 1; do
    "$ccx" --target=aarch64-linux-lp64 "-O$level" --emit=ir --ir-meta=code "$tmp/cold-source.ccx" -o "$tmp/cold-code.ir"
    test "$(grep -Fc '!hint.cold(true)' "$tmp/cold-code.ir")" -eq 3
    grep -Fxq 'local global @ccx.module.tests.cold_frontend.width data 4, 4 = {4};' "$tmp/cold-code.ir"
    awk '/^func @explicit_trap\(/ { kind = 1 }
         /^func @ccx\.module\.tests\.cold_frontend\.view_check\(/ { kind = 2 }
         /^func @ccx\.module\.tests\.cold_frontend\.assign_with_probe\(/ { kind = 3 }
         /^}/ { kind = 0 }
         /^[^ ]/ { cold = / !hint\.cold\(true\):$/ }
         /^  unreachable$/ && cold { seen[kind]++ }
         END { exit !(seen[1] == 1 && seen[2] == 1 && seen[3] == 1) }' "$tmp/cold-code.ir"
    "$ccx" --target=aarch64-linux-lp64 "-O$level" --emit=ir --ir-meta=origin "$tmp/cold-source.ccx" -o "$tmp/cold-origin.ir"
    "$ccx" -O0 --emit=ir --ir-meta=code "$tmp/cold-origin.ir" -o "$tmp/cold-roundtrip.ir"
    cmp "$tmp/cold-code.ir" "$tmp/cold-roundtrip.ir"
done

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

cat > "$tmp/attached" <<'IR'
global @table data 1, 1 = {42} !origin(!90);
func @main(%input: i32 !fact.range(-1..255)) -> i32 !x.local({block: ^entry, value: %input}) !origin(!90) {
entry !hint.prob(2:1):
  %pointer = addr @table
  %result !fact.range(0..255) = load volatile i8u %pointer !x.operation(op(%result)) !origin(!91)
  ret %result !origin(!90)
}
!90 = distinct x.source {call: !91}
!91 = distinct x.source {owner: !90}
!92 = x.unrelated {}
IR
cat > "$tmp/attachment-core" <<'IR'
global @table data 1, 1 = {42};
func @main(%input: i32) -> i32 {
entry:
  %pointer = addr @table
  %result = load volatile i8u %pointer
  ret %result
}
IR
for target in riscv64-linux-lp64 aarch64-macos-lp64 wasm32-none; do
    printf 'ir 1\ntarget %s\n' "$target" > "$tmp/header"
    cat "$tmp/header" "$tmp/attached" > "$tmp/attached.ir"
    cat "$tmp/header" "$tmp/attachment-core" > "$tmp/attachment-core.ir"
    for level in 0 1; do
        "$ccx" "-O$level" --emit=ir "$tmp/attached.ir" -o "$tmp/once.ir"
        "$ccx" "-O$level" --emit=ir "$tmp/once.ir" -o "$tmp/twice.ir"
        cmp "$tmp/once.ir" "$tmp/twice.ir"
        grep -Fq 'ret %result !origin(!1)' "$tmp/twice.ir"
        grep -Fq '!origin(!1) !x.local({block: @main^entry, value: @main%input})' "$tmp/twice.ir"
        grep -Fq '%result !fact.range(0..255) = load volatile i8u %pointer !origin(!2) !x.operation(op(@main%result))' "$tmp/twice.ir"
        "$ccx" "-O$level" --emit=ir --ir-meta=origin "$tmp/attached.ir" -o "$tmp/origins.ir"
        "$ccx" "-O$level" --emit=ir --ir-meta=origin "$tmp/origins.ir" -o "$tmp/origins-twice.ir"
        cmp "$tmp/origins.ir" "$tmp/origins-twice.ir"
        test "$(grep -c '^!' "$tmp/origins.ir")" -eq 2
        grep -Fq '!1 = distinct x.source {call: !2}' "$tmp/origins.ir"
        grep -Fq 'load volatile i8u %pointer !origin(!2)' "$tmp/origins.ir"
        ! grep -Eq '!(fact|hint|x\.)' "$tmp/origins.ir" || exit 1
        "$ccx" "-O$level" --emit=ir "$tmp/attachment-core.ir" -o "$tmp/core.ir"
        for print in none code; do
            "$ccx" "-O$level" --emit=ir --ir-meta="$print" "$tmp/attached.ir" -o "$tmp/filtered.ir"
            cmp "$tmp/core.ir" "$tmp/filtered.ir"
        done
        "$ccx" "-O$level" --emit=obj "$tmp/twice.ir" -o "$tmp/annotated.o"
        "$ccx" "-O$level" --emit=obj "$tmp/attachment-core.ir" -o "$tmp/plain.o"
        cmp "$tmp/annotated.o" "$tmp/plain.o"
    done
done

cat > "$tmp/hinted-wasm.ir" <<'IR'
ir 1
target wasm32-none
func @f() -> i32 {
entry:
  cbr i32 0, yes, no !hint.prob(9:1)
yes !hint.cold(true):
  ret 17
no:
  ret 41
}
IR
sed -e 's/ !hint.prob(9:1)//' -e 's/ !hint.cold(true)//' "$tmp/hinted-wasm.ir" > "$tmp/plain-wasm.ir"
for level in 0 1; do
    "$ccx" "-O$level" --emit=obj "$tmp/hinted-wasm.ir" -o "$tmp/hinted-wasm.o"
    "$ccx" "-O$level" --emit=obj "$tmp/plain-wasm.ir" -o "$tmp/plain-wasm.o"
    cmp "$tmp/hinted-wasm.o" "$tmp/plain-wasm.o"
done
"$ccx" -O1 --emit=ir --ir-meta=code "$tmp/hinted-wasm.ir" -o "$tmp/hinted-wasm-out.ir"
grep -Fq 'ret 41' "$tmp/hinted-wasm-out.ir"
! grep -Eq 'cbr|!hint\.' "$tmp/hinted-wasm-out.ir" || exit 1

cat > "$tmp/retargeted-condition.ir" <<'IR'
ir 1
target aarch64-linux-lp64
func @f(%flag: i32) -> i32 {
entry:
  cbr i32 %flag, forwarded, no !hint.prob(1:23)
forwarded:
  br yes
no:
  ret 41
yes:
  ret 17
}
IR
"$ccx" -O0 --emit=ir --ir-meta=code "$tmp/retargeted-condition.ir" -o "$tmp/condition-before.ir"
grep -Fq '!hint.prob(1:23)' "$tmp/condition-before.ir"
"$ccx" -O1 --emit=ir --ir-meta=code "$tmp/retargeted-condition.ir" -o "$tmp/condition-after.ir"
grep -Fq 'cbr i32 %flag, yes, no' "$tmp/condition-after.ir"
! grep -Eq '^forwarded:|!hint\.prob' "$tmp/condition-after.ir" || exit 1

"$ccx" -O0 --emit=ir --ir-meta=origin tests/ir/jump_forward_origins.ir -o "$tmp/jump-o0.ir"
grep -Fq 'fallthrough: @run^next_stub, kind: "break", loc: "fixture.ccx":9:3, target: @run^target_stub' "$tmp/jump-o0.ir"
"$ccx" -O1 --emit=ir --ir-meta=origin tests/ir/jump_forward_origins.ir -o "$tmp/jump-o1.ir"
grep -Eq '^!([0-9]+) = distinct src.operation \{condition: op\(@run\^entry:0\), fallthrough: @run\^fall, kind: "break", loc: "fixture.ccx":9:3, target: @run\^target,' "$tmp/jump-o1.ir"
grep -Eq 'cbr i32 %cond, done, fall !src.jump.0\(\[![0-9]+\]\)' "$tmp/jump-o1.ir"
! grep -Eq '^(jump|next_stub|target_stub):' "$tmp/jump-o1.ir" || exit 1
"$ccx" -O1 --emit=ir --ir-meta=origin "$tmp/jump-o1.ir" -o "$tmp/jump-reloaded.ir"
cmp "$tmp/jump-o1.ir" "$tmp/jump-reloaded.ir"
"$ccx" -O1 --emit=obj "$tmp/jump-o1.ir" -o "$tmp/jump-annotated.o"
"$ccx" -O1 --emit=ir --ir-meta=none tests/ir/jump_forward_origins.ir -o "$tmp/jump-core.ir"
"$ccx" -O1 --emit=obj "$tmp/jump-core.ir" -o "$tmp/jump-core.o"
cmp "$tmp/jump-annotated.o" "$tmp/jump-core.o"

cat > "$tmp/operation-positions.ir" <<'IR'
ir 1
target riscv64-linux-lp64
!9 = x.effects {load: op(@read^entry:0), store: op(@write^entry:0), exit: op(@write^entry:1)}
func @write(%address: ptr, %input: i32) -> void {
entry:
  store volatile i32 %address, %input, align 4 !x.resume(op(^entry:1))
  ret
}
func @read(%address: ptr) -> i32 {
entry:
  %result = load volatile i32 %address, align 4
  ret %result
}
IR
for level in 0 1; do
    "$ccx" "-O$level" --emit=ir "$tmp/operation-positions.ir" -o "$tmp/positions-once.ir"
    "$ccx" "-O$level" --emit=ir "$tmp/positions-once.ir" -o "$tmp/positions-twice.ir"
    cmp "$tmp/positions-once.ir" "$tmp/positions-twice.ir"
    grep -Fxq '!1 = x.effects {exit: op(@write^entry:1), load: op(@read%result), store: op(@write^entry:0)}' "$tmp/positions-twice.ir"
    grep -Fq '!x.resume(op(@write^entry:1))' "$tmp/positions-twice.ir"
    "$ccx" "-O$level" --emit=ir --ir-meta=none "$tmp/positions-twice.ir" -o "$tmp/positions-plain.ir"
    "$ccx" "-O$level" --emit=obj "$tmp/positions-twice.ir" -o "$tmp/positions-annotated.o"
    "$ccx" "-O$level" --emit=obj "$tmp/positions-plain.ir" -o "$tmp/positions-plain.o"
    cmp "$tmp/positions-annotated.o" "$tmp/positions-plain.o"
done

cat > "$tmp/source-references.ir" <<'IR'
ir 1
target riscv64-linux-lp64
!4 = distinct src.construct {kind: "if", loc: "source.ccx":3:2}
!9 = distinct src.operation {kind: "continue", loc: "source.ccx":4:3, parent: !4, unsigned: false, target: @f^live, fallthrough: @f^unused, condition: op(@f^entry:1)}
!10 = distinct src.operation {kind: "break", loc: "source.ccx":5:3, parent: !4, unsigned: false, target: @f^live, fallthrough: @f^arm, condition: op(@f^unused:0)}
func @f(%choice: i32, %address: ptr) -> i32 {
prefix:
  store volatile i32 %address, 0, align 4
  br entry
entry:
  store volatile i32 %address, 1, align 4
  br dispatch
dispatch:
  cbr i32 %choice, arm, live
unused:
  ret 3
arm:
  ret 5 !origin(!9)
live:
  ret 7 !origin(!10)
}
IR
"$ccx" -O0 --emit=ir --ir-meta=origin "$tmp/source-references.ir" -o "$tmp/source-original.ir"
grep -Fq 'condition: op(@f^entry:1), fallthrough: @f^unused' "$tmp/source-original.ir"
"$ccx" -O1 --emit=ir --ir-meta=origin "$tmp/source-references.ir" -o "$tmp/source-optimized.ir"
grep -Fq 'condition: op(@f^prefix:2), fallthrough: none' "$tmp/source-optimized.ir"
grep -Fq 'condition: none, fallthrough: @f^arm, kind: "break", loc: "source.ccx":5:3, target: @f^live' "$tmp/source-optimized.ir"
grep -Fq 'ret 5 !origin(' "$tmp/source-optimized.ir"
"$ccx" -O1 --emit=ir --ir-meta=origin "$tmp/source-optimized.ir" -o "$tmp/source-round-trip.ir"
cmp "$tmp/source-optimized.ir" "$tmp/source-round-trip.ir"

{
    # Keep the IR small in memory while exercising the file input boundary.
    dd if=/dev/zero bs=1048576 count=16 2>/dev/null | tr '\000' ' '
    printf '\n'
    cat "$tmp/source-optimized.ir"
} > "$tmp/large-origins.ir"
"$ccx" --emit=ir --ir-meta=origin "$tmp/large-origins.ir" -o "$tmp/large-round-trip.ir"
cmp "$tmp/source-optimized.ir" "$tmp/large-round-trip.ir"

cat > "$tmp/control.ccx" <<'CCX'
module tests.source_origins;
int main(void)
{
    int sum = 0;
    for (int i = 0; i < 5; ++i) {
        if (i == 2 && sum == 1)
            continue;
        if (i == 4)
            break;
        sum += i;
    }
    return sum == 4 ? 0 : 1;
}
CCX
for level in 0 1; do
    "$ccx" "-O$level" --emit=ir --ir-meta=origin "$tmp/control.ccx" -o "$tmp/control-origins.ir"
    "$ccx" -O0 --emit=ir --ir-meta=origin "$tmp/control-origins.ir" -o "$tmp/control-round-trip.ir"
    cmp "$tmp/control-origins.ir" "$tmp/control-round-trip.ir"
    "$ccx" -O0 --emit=ir --ir-meta=none "$tmp/control-origins.ir" -o "$tmp/control-stripped.ir"
    "$ccx" "-O$level" --emit=ir --ir-meta=none "$tmp/control.ccx" -o "$tmp/control-plain.ir"
    cmp "$tmp/control-stripped.ir" "$tmp/control-plain.ir"
    if [ "$level" -eq 0 ]; then
        # The alternate continue exits at b4 and the alternate break repeats at b3.
        # Their enclosing conditions' false edges enter b9 and b11 respectively.
        grep -Eq 'src.operation \{condition: op\(@main\^b7:0\), fallthrough: @main\^b9, kind: "continue".*target: @main\^b4,' "$tmp/control-origins.ir"
        grep -Eq 'src.operation \{condition: op\(@main\^b9:2\), fallthrough: @main\^b11, kind: "break".*target: @main\^b3,' "$tmp/control-origins.ir"
    fi
done

# A merged block can start after an effect in its new block.
cat > "$tmp/merged-jump.ir" <<'IR'
ir 1
target riscv64-linux-lp64
!1 = distinct src.operation {condition: op(@run^entry:0), fallthrough: @run^done, kind: "break", loc: "fixture.ccx":7:3, target: @run^middle, unsigned: false}
!2 = distinct src.operation {condition: none, fallthrough: none, kind: "continue", loc: "fixture.ccx":9:3, target: @run^done, unsigned: false}
func @run(%cond: i32, %ptr: ptr) -> i32 {
entry:
  cbr i32 %cond, prefix, done !src.jump.0([!1])
prefix:
  store volatile i32 %ptr, 11, align 4
  br middle !origin(!2)
middle:
  %dead = add.wrap.i32 %cond, 1
  store volatile i32 %ptr, 22, align 4
  br done
done:
  ret 42
}
IR
"$ccx" -O1 --emit=ir --ir-meta=origin "$tmp/merged-jump.ir" -o "$tmp/merged-jump-out.ir"
! grep -Eq '^middle:|%dead' "$tmp/merged-jump-out.ir" || exit 1
grep -Fq 'fallthrough: @run^done, kind: "break", loc: "fixture.ccx":7:3, target: op(@run^prefix:1)' "$tmp/merged-jump-out.ir"
grep -Fxq '  store volatile i32 %ptr, 11, align 4' "$tmp/merged-jump-out.ir"
grep -Fxq '  store volatile i32 %ptr, 22, align 4 !src.jump.before([!2])' "$tmp/merged-jump-out.ir"
"$ccx" -O0 --emit=ir --ir-meta=origin "$tmp/merged-jump-out.ir" -o "$tmp/merged-jump-reloaded.ir"
cmp "$tmp/merged-jump-out.ir" "$tmp/merged-jump-reloaded.ir"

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
  %result !fact.range(0..255) = mul.wrap.i32 %input, 4 !hint.prob(3:1) !x.extra(123) !origin(!14)
  ret %result
}
IR
"$ccx" -O0 --emit=ir "$tmp/rewrite.ir" -o "$tmp/unrewritten.ir"
"$ccx" -O1 --emit=ir "$tmp/rewrite.ir" -o "$tmp/rewritten.ir"
test "$(grep -c '^!' "$tmp/unrewritten.ir")" -eq 4
grep -Fq 'mul.wrap.i32 %input, 4' "$tmp/unrewritten.ir"
grep -Fq '!fact.range(0..255) = mul.wrap.i32 %input, 4 !hint.prob(3:1) !origin(!4) !x.extra(123)' "$tmp/unrewritten.ir"
test "$(grep -c '^!' "$tmp/rewritten.ir")" -eq 1
grep -Fxq '!1 = x.symbol {ref: @main}' "$tmp/rewritten.ir"
grep -Fq '%result = shl.i32 %input, 2 !origin(!1)' "$tmp/rewritten.ir"
! grep -Eq '!(fact|hint|x\.)' "$tmp/rewritten.ir" || exit 1

cat > "$tmp/merged.ir" <<'IR'
ir 1
target riscv64-linux-lp64
!2 = distinct src.construct {kind: "entry", loc: "f.ccx":2:1, parent: !1}
!3 = distinct src.construct {kind: "body", loc: "f.ccx":3:1, parent: !1}
!1 = distinct src.construct {kind: "if", loc: "f.ccx":1:1}
global @g data 4, 4;
func @f() -> i32 {
entry !origin(!2):
  %p = addr @g
  %a = load volatile i32 %p, align 4
  br body
body !hint.prob(3:1) !origin(!3) !x.extra(1):
  %b !fact.range(0..15) = load volatile i32 %p, align 4 !fact.range(0..15) !origin(!3)
  br done
done:
  %sum = add.wrap.i32 %a, %b
  ret %sum
}
IR
"$ccx" -O0 --emit=ir "$tmp/merged.ir" -o "$tmp/merged-once.ir"
"$ccx" -O1 --emit=ir --ir-meta=origin "$tmp/merged-once.ir" -o "$tmp/merged-out.ir"
grep -Fxq 'entry !origin(!2):' "$tmp/merged-out.ir"
grep -Fxq '!2 = distinct src.construct {kind: "if", loc: "f.ccx":1:1}' "$tmp/merged-out.ir"
"$ccx" -O1 --emit=ir "$tmp/merged-once.ir" -o "$tmp/merged-all.ir"
grep -Fxq 'entry !hint.prob(3:1) !origin(!3):' "$tmp/merged-all.ir"
grep -Fq '%b = load volatile i32 %p, align 4 !origin(!2)' "$tmp/merged-all.ir"
! grep -Eq '^body|!x.extra|!fact.range' "$tmp/merged-all.ir" || exit 1

for side in entry body; do
    sed -e 's/^entry .*/entry:/' -e 's/^body .*/body:/' \
        -e "s/^$side:/$side !hint.prob(3:1):/" "$tmp/merged.ir" > "$tmp/one-hint.ir"
    "$ccx" -O1 --emit=ir "$tmp/one-hint.ir" -o "$tmp/one-hint-out.ir"
    grep -Fxq 'entry !hint.prob(3:1):' "$tmp/one-hint-out.ir"
done

sed 's/^entry !origin(!2):/entry !hint.prob(5:1):/' "$tmp/merged.ir" > "$tmp/one-origin.ir"
"$ccx" -O1 --emit=ir --ir-meta=origin "$tmp/one-origin.ir" -o "$tmp/one-origin-direct.ir"
"$ccx" -O0 --emit=ir --ir-meta=origin "$tmp/one-origin.ir" -o "$tmp/one-origin-before.ir"
"$ccx" -O1 --emit=ir --ir-meta=origin "$tmp/one-origin-before.ir" -o "$tmp/one-origin-after.ir"
cmp "$tmp/one-origin-direct.ir" "$tmp/one-origin-after.ir"
grep -Fxq 'entry !origin(!1):' "$tmp/one-origin-direct.ir"

cat > "$tmp/cse.ir" <<'IR'
ir 1
target riscv64-linux-lp64
!1 = distinct src.construct {kind: "function", loc: "f.ccx":1:1}
!2 = distinct src.construct {kind: "left", loc: "f.ccx":2:1, parent: !1}
!3 = distinct src.construct {kind: "right", loc: "f.ccx":3:1, parent: !1}
func @f(%arg: i32, %trace: ptr) -> i32 {
entry:
  %first !fact.range(-7..7) = add.wrap.i32 %arg, 3 !fact.range(-7..7) !origin(!2)
  %second !fact.range(-32..32) = add.wrap.i32 %arg, 3 !fact.range(-32..32) !origin(!3)
  store volatile i32 %trace, %first, align 4
  ret %second
}
IR
"$ccx" -O1 --emit=ir "$tmp/cse.ir" -o "$tmp/cse-out.ir"
grep -Fq '%first !fact.range(-32..32) = add.wrap.i32 %arg, 3 !fact.range(-32..32) !origin(!1)' "$tmp/cse-out.ir"
! grep -Fq '%second' "$tmp/cse-out.ir" || exit 1

cat > "$tmp/cse-normalize.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @f(%arg: i32, %trace: ptr) -> i32 {
entry:
  %first = add.wrap.i32 3, %arg !hint.prob(3:1)
  %second = add.wrap.i32 3, %arg
  store volatile i32 %trace, %first, align 4
  ret %second
}
IR
"$ccx" -O1 --emit=ir "$tmp/cse-normalize.ir" -o "$tmp/cse-normalize-out.ir"
grep -Fxq '  %first = add.wrap.i32 %arg, 3' "$tmp/cse-normalize-out.ir"
! grep -Fq '!hint.prob' "$tmp/cse-normalize-out.ir" || exit 1

sed 's/^  %body_trace = call i32 @tick(%body_digit)$/& !origin(!10) !x.extra(1)/' \
    tests/ir/unroll_fixed.ir > "$tmp/unroll.ir"
printf '\n!10 = distinct x.source {}\n' >> "$tmp/unroll.ir"
"$ccx" -O1 --emit=ir "$tmp/unroll.ir" -o "$tmp/unrolled.ir"
test "$(grep -c 'call i32 @tick(.*) !origin(!1)' "$tmp/unrolled.ir")" -eq 3
! grep -Fq '!x.extra' "$tmp/unrolled.ir" || exit 1
"$ccx" -O1 --emit=obj "$tmp/unrolled.ir" -o "$tmp/unrolled.o"
"$ccx" -O1 --emit=obj tests/ir/unroll_fixed.ir -o "$tmp/plain.o"
cmp "$tmp/unrolled.o" "$tmp/plain.o"

"$ccx" -O1 --emit=ir --ir-meta=origin tests/ir/unroll_jump_origins.ir -o "$tmp/unroll-jumps.ir"
grep -Fq 'call i32 @tick(1) !src.jump.before([!1])' "$tmp/unroll-jumps.ir"
for digit in 3 5 7; do
    grep -Fq "call i32 @tick($digit) !src.jump.before([!2])" "$tmp/unroll-jumps.ir"
done
test "$(grep -c '!src.jump.before' "$tmp/unroll-jumps.ir")" -eq 4
test "$(grep -c 'target: none, unsigned: false}' "$tmp/unroll-jumps.ir")" -eq 2
"$ccx" -O0 --emit=ir --ir-meta=origin "$tmp/unroll-jumps.ir" -o "$tmp/unroll-jumps-reloaded.ir"
cmp "$tmp/unroll-jumps.ir" "$tmp/unroll-jumps-reloaded.ir"

sed -e 's/target: @fixed\^head,/target: op(@fixed^head:4),/' -e 's/cmp lt.u i32 %ccx.unroll.0, 3/cmp lt.u i32 %ccx.unroll.0, 1/' \
    tests/ir/unroll_jump_origins.ir > "$tmp/unroll-one-jump.ir"
"$ccx" -O1 --emit=ir --ir-meta=origin "$tmp/unroll-one-jump.ir" -o "$tmp/unroll-one-jump-out.ir"
grep -Fq 'call i32 @tick(1) !src.jump.before([!1])' "$tmp/unroll-one-jump-out.ir"
grep -Fq 'call i32 @tick(3) !src.jump.before([!2])' "$tmp/unroll-one-jump-out.ir"
grep -Fq 'kind: "break", loc: "fixture.ccx":9:3, target: none' "$tmp/unroll-one-jump-out.ir"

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
reject_attribute 'IR attribute operation position is outside its block: entry' '!1 = x.check {instruction: op(@f^entry:1)}' 'func @f() -> void { entry: ret }'
reject_attribute 'unknown IR attribute block: missing' '!1 = x.check {instruction: op(@f^missing:0)}' 'func @f() -> void { entry: ret }'
reject_attribute 'duplicate IR attribute field' '!1 = x.check {a: 1, a: 2}'
reject_attribute 'invalid IR attribute hex byte' '!1 = x.check {bytes: x"a"}'
reject_attribute 'unterminated quoted IR attribute value' '!1 = x.check {name: "missing}'
reject_attribute 'IR attribute ratio requires a nonnegative numerator and positive denominator' '!1 = x.check {ratio: 1:0}'
reject_attribute 'IR attribute range is reversed' '!1 = x.check {range: 2..-4}'
reject_attribute 'unknown IR attachment kind' 'func @f() -> void !originn(1) { entry: ret }'
reject_attribute 'IR attachment kind is not allowed on this entity' 'func @f() -> void !fact.range(1..2) { entry: ret }'
reject_attribute 'IR attachment value has the wrong type' 'func @f() -> void { entry !hint.prob(1): ret }'
reject_attribute 'IR attachment value has the wrong type' 'func @f() -> void { entry !hint.cold(1): ret }'
reject_attribute 'IR attachment kind is not allowed on this entity' 'func @f() -> void { entry: ret !hint.cold(true) }'
reject_attribute 'duplicate IR attachment kind' 'func @f() -> void { entry: ret !x.test(1) !x.test(2) }'
reject_attribute 'undefined IR attribute node' 'func @f() -> void !origin(!9) { entry: ret }'
reject_attribute 'IR attachment requires a definition in a function body' 'extern @f(%x: i32 !fact.range(0..2)) -> void;'
reject_attribute 'IR attribute local reference requires a function name' 'global @g data 1, 1 !x.anchor(%x);'
reject_attribute 'IR range attachment exceeds the width of its integer value' 'func @f(%x: i32 !fact.range(0..4294967296)) -> i32 { entry: ret %x }'
reject_attribute 'IR range attachment exceeds the width of its integer value' 'func @f(%p: ptr !fact.range(0..2)) -> void { entry: ret }'
reject_attribute 'IR source construct must be distinct' '!1 = src.construct {kind: "function", loc: "f.ccx":1:1}'
reject_attribute 'IR loop node must be distinct' '!1 = loop {heap.views: 0, unrolled: 0, versions: 0}'
reject_attribute 'IR loop count is outside the unsigned 32-bit range' \
    '!1 = distinct loop {heap.views: 0, unrolled: -1, versions: 0}'
reject_attribute 'IR loop count is outside the unsigned 32-bit range' \
    '!1 = distinct loop {heap.views: 4294967296, unrolled: 0, versions: 0}'
reject_attribute 'IR loop attachment requires a loop node' '!1 = x.not_loop {}' \
    'func @f() -> void { entry !loop(!1): ret }'
reject_attribute 'IR attachment kind is not allowed on this entity' \
    '!1 = distinct loop {heap.views: 0, unrolled: 0, versions: 0}' 'func @f() -> void !loop(!1) { entry: ret }'
reject_attribute 'IR attribute node has the wrong fields' '!1 = distinct src.construct {kind: "function"}'
for key in '0' '{}' '{ordinal: 0, symbol: "f"}' '{ordinal: -1, symbol: "f"}' \
           '{ordinal: 4294967296, symbol: "f"}' '{ordinal: 2, symbol: ""}' \
           '{ordinal: 2, symbol: "f\x00tail"}' '{ordinal: 2, symbol: 4}' \
           '{ordinal: 2, symbol: "f", extra: true}'; do
    reject_attribute 'invalid IR stable source key' \
        "!1 = distinct src.construct {kind: \"function\", loc: \"f.ccx\":1:1, key: $key}"
done
reject_attribute 'duplicate IR attribute field' \
    '!1 = distinct src.construct {kind: "function", loc: "f.ccx":1:1, key: {ordinal: 1, symbol: "f"}, key: {ordinal: 2, symbol: "f"}}'
reject_attribute 'IR source construct requires a source construct parent' '!1 = x.sample {}' \
    '!2 = distinct src.construct {kind: "if", loc: "f.ccx":1:1, parent: !1}'
reject_attribute 'cycle between IR source construct parents' \
    '!1 = distinct src.construct {kind: "if", loc: "f.ccx":1:1, parent: !2}' \
    '!2 = distinct src.construct {kind: "return", loc: "f.ccx":2:1, parent: !1}'
