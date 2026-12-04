#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

# Compile modules in dependency order and link a legacy translation unit alongside them.
printf 'int legacy_helper(void) { return 17; }\n' > "$tmp/legacy.c"
sed -e '/^module app.main /d' -e '/^module util.counter /a\
module app.main tests/modules/main.ccx
' tests/modules/build.ccx > "$tmp/reordered.ccx"
printf 'source %s\n' "$tmp/legacy.c" >> "$tmp/reordered.ccx"
cat tests/modules/build.ccx > "$tmp/mixed.ccx"
printf 'source %s\n' "$tmp/legacy.c" >> "$tmp/mixed.ccx"
"$ccx" build "$tmp/mixed.ccx" -o "$tmp/modules"
"$ccx" build "$tmp/reordered.ccx" -o "$tmp/modules_reordered"
cmp "$tmp/modules" "$tmp/modules_reordered"
"$ccx" build tests/modules/platform_build.ccx -o "$tmp/modules_platform"
"$ccx" build tests/modules/abi_build.ccx -o "$tmp/modules_abi"
sed 's/^export //; s/^module legacy.api;/module legacy.private;/' tests/modules/abi_exports.ccx > "$tmp/private_abi.ccx"
sed '/import legacy.api as legacy;/a\
import legacy.private as hidden;
' tests/modules/abi.ccx | sed 's/return legacy::legacy_transform(legacy::legacy_value);/return hidden::legacy_transform(legacy::legacy_value);/' > "$tmp/hidden_abi.ccx"
sed "s|tests/modules/abi.ccx|$tmp/hidden_abi.ccx|" tests/modules/abi_build.ccx > "$tmp/hidden_abi_build.ccx"
printf 'module legacy.private %s\n' "$tmp/private_abi.ccx" >> "$tmp/hidden_abi_build.ccx"
if "$ccx" build "$tmp/hidden_abi_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'module does not export identifier: legacy_transform' "$tmp/error"
test ! -e "$tmp/rejected"
"$ccx" build tests/modules/bytes_target.ccx -o "$tmp/modules_bytes"
"$ccx" build tests/modules/bytes_host.ccx --emit=host-c -o "$tmp/bytes_host.c"
grep -q '^#line 5 "runtime/bytes.ccx"$' "$tmp/bytes_host.c"
grep -q '^extern     void \*ccx_runtime_memmove' "$tmp/bytes_host.c"
sed "s|tests/modules/platform_x86.ccx|$tmp/disabled-source.ccx|" tests/modules/platform_build.ccx > "$tmp/disabled.ccx"
"$ccx" build "$tmp/disabled.ccx" -o "$tmp/modules_disabled"
cmp "$tmp/modules_platform" "$tmp/modules_disabled"

sed 's/target.os/target.typo/g' tests/modules/platform.ccx > "$tmp/bad_platform.ccx"
sed "s|tests/modules/platform.ccx|$tmp/bad_platform.ccx|" tests/modules/platform_build.ccx > "$tmp/bad_platform_build.ccx"
if "$ccx" build "$tmp/bad_platform_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'unknown target configuration key: typo' "$tmp/error"
sed 's/#config\[/#unrecognized[/' tests/modules/platform.ccx > "$tmp/bad_platform.ccx"
if "$ccx" build "$tmp/bad_platform_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'unknown module directive' "$tmp/error"
test ! -e "$tmp/rejected"


sed 's/util.counter as counter/missing as counter/' tests/modules/main.ccx > "$tmp/bad_module.ccx"
sed "s|tests/modules/main.ccx|$tmp/bad_module.ccx|" tests/modules/build.ccx > "$tmp/bad_build.ccx"
if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'unknown imported module: missing' "$tmp/error"

sed '/^module util.counter;/a\
import app.main as app;
' tests/modules/counter.ccx > "$tmp/cycle.ccx"
sed "s|tests/modules/counter.ccx|$tmp/cycle.ccx|" tests/modules/build.ccx > "$tmp/cycle_build.ccx"
if "$ccx" build "$tmp/cycle_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'module import cycle reaches' "$tmp/error"

sed '/^import /p' tests/modules/main.ccx > "$tmp/bad_module.ccx"
if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'duplicate import alias: counter' "$tmp/error"

sed 's/return view->get();/return counter::increment(40, 2);/' tests/modules/main.ccx > "$tmp/bad_module.ccx"
if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'module does not export identifier: increment' "$tmp/error"
sed 's/return view->get();/return token->payload;/' tests/modules/main.ccx > "$tmp/bad_module.ccx"
if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'incomplete structure type: ccx.module.util.counter.Token' "$tmp/error"

sed 's/access(\&value)->add(plan.increment);/view->add(plan.increment);/' tests/modules/main.ccx > "$tmp/bad_module.ccx"
if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'discarded const qualifier' "$tmp/error"
test ! -e "$tmp/rejected"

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

# A synthetic ISA uses the same compiler with a standalone descriptor.
test_isa=tests/targets/test-isa.target
"$ccx" target check "$test_isa"
printf 'int answer(void) { return 42; }\n' > "$tmp/test_isa.c"
"$ccx" --target-file="$test_isa" --emit=bin "$tmp/test_isa.c" -o "$tmp/test_isa_c.bin"
bytes=$(od -An -tx1 -v "$tmp/test_isa_c.bin" | tr -d '[:space:]')
test "$bytes" = 10032a0001
cat > "$tmp/test_isa.ir" <<'IR'
ir 1
target test-isa
func @add7(%value: i32) -> i32 {
entry:
  %sum = add.wrap.i32 %value, 7
  ret %sum
}
IR
"$ccx" --target-file="$test_isa" --emit=bin "$tmp/test_isa.ir" -o "$tmp/test_isa_ir.bin"
bytes=$(od -An -tx1 -v "$tmp/test_isa_ir.bin" | tr -d '[:space:]')
test "$bytes" = 1100f0ff15030000140400001124070015040800140308001100100001

# Changing only the target package changes the encoding.
sed 's/rule const addi (/rule const addiw (/' targets/riscv64-linux-lp64.target > "$tmp/changed.target"
"$ccx" --target-file="$tmp/changed.target" --emit=bin "$tmp/constant.ir" -o "$tmp/changed.bin"
bytes=$(od -An -tx1 -v "$tmp/changed.bin" | tr -d '[:space:]')
test "$bytes" = 1b05a00267800000

sed 's/^rule const addi (.*);$/rule const { addi ($0, 0, $1); addiw ($0, $0, 0); }/' \
    targets/riscv64-linux-lp64.target > "$tmp/sequence.target"
"$ccx" --target-file="$tmp/sequence.target" --emit=bin "$tmp/constant.ir" -o "$tmp/sequence.bin"
bytes=$(od -An -tx1 -v "$tmp/sequence.bin" | tr -d '[:space:]')
test "$bytes" = 1305a0021b05050067800000
sed 's/^rule jump jal (.*);$/rule jump { jal (0, $0); addi (0, 0, 0); }/' \
    targets/riscv64-linux-lp64.target > "$tmp/patched_sequence.target"
if "$ccx" target check "$tmp/patched_sequence.target" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'relocation rule must encode one instruction: jump' "$tmp/error"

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

"$ccx" --target=riscv64-linux-lp64 --emit=ir tests/members.c -o "$tmp/members.ir"
"$ccx" --emit=exe "$tmp/members.ir" -o "$tmp/members_from_ir"
"$ccx" --emit=exe tests/members.c -o "$tmp/members"
cmp "$tmp/members" "$tmp/members_from_ir"
sed 's/layout 4 8 8;/layout 4 4 8;/' targets/riscv64-linux-lp64.target > "$tmp/different_layout.target"
if "$ccx" --target-file="$tmp/different_layout.target" --emit=exe "$tmp/members.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "IR data layout does not match target" "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/box.h" <<'C'
#ifndef BOX_H
#define BOX_H
#define BOX_VALUE \
    42
#define HAVE_BOX 1
struct Box {
    int value;
    int read(const struct Box *self);
};
#endif
C
cat > "$tmp/caller.c" <<'C'
#include "box.h"
#include "box.h"
#if !defined(BOX_H)
#error header should define BOX_H
#elif HAVE_BOX
int main(void) {
    const struct Box box = {BOX_VALUE};
    return box.read();
}
#else
#error header should enable Box
#endif
C
cat > "$tmp/callee.c" <<'C'
#include "box.h"
int Box::read(const struct Box *self) {
    return self->value;
}
C
"$ccx" --emit=obj "$tmp/caller.c" -o "$tmp/c_caller.o"
"$ccx" --emit=obj "$tmp/callee.c" -o "$tmp/c_callee.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/c_caller.o" "$tmp/c_callee.o" -o "$tmp/method_linked"
if "$ccx" --target-file="$tmp/different_layout.target" --emit=exe "$tmp/c_caller.o" "$tmp/c_callee.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "object target profile does not match" "$tmp/error"
test ! -e "$tmp/rejected"
sed 's/int value;/long value;/' "$tmp/box.h" > "$tmp/layout.h"
sed 's/"box.h"/"layout.h"/' "$tmp/callee.c" > "$tmp/layout.c"
"$ccx" --emit=obj "$tmp/layout.c" -o "$tmp/layout.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/c_caller.o" "$tmp/layout.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "incompatible linked function signatures: __ccx_m_3_Box_4_read" "$tmp/error"
test ! -e "$tmp/rejected"

sed 's/int read(const struct Box \*self);/int read(struct Box *self);/' "$tmp/box.h" > "$tmp/non_const.h"
sed 's/"box.h"/"non_const.h"/' "$tmp/caller.c" > "$tmp/bad_const.c"
if "$ccx" --emit=obj "$tmp/bad_const.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "discarded const qualifier" "$tmp/error"
test ! -e "$tmp/rejected"
sed 's/box.read()/box.read(1)/' "$tmp/caller.c" > "$tmp/bad_arg.c"
if "$ccx" --emit=obj "$tmp/bad_arg.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "too many function arguments" "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/broken.h" <<'C'
#define NAME x
struct Broken { int NAME };
C
printf '#include "broken.h"\n' > "$tmp/broken.c"
if "$ccx" --emit=obj "$tmp/broken.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "broken.h:2:.*expected token" "$tmp/error"

cat > "$tmp/globals.h" <<'C'
struct State {
    long first;
    int count;
};
extern struct State state;
extern int counter;
extern const long adjustment;
C
cat > "$tmp/globals.c" <<'C'
#include "globals.h"
struct State state;
int counter;
int counter = 6;
const long adjustment = 16L;
C
cat > "$tmp/global_user.c" <<'C'
#include "globals.h"
int main(void) {
    if (state.first || state.count) {
        return 1;
    }
    int *value = &counter;
    *value += 20;
    state.count = *value + adjustment;
    return state.count;
}
C
"$ccx" --emit=obj "$tmp/globals.c" -o "$tmp/globals.o"
"$ccx" --emit=obj "$tmp/global_user.c" -o "$tmp/global_user.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/global_user.o" "$tmp/globals.o" -o "$tmp/global_linked"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/global_user.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "undefined linked symbol: state" "$tmp/error"
test ! -e "$tmp/rejected"
cp "$tmp/global_user.o" "$tmp/bad_pair.o"
section_table=$(od -An -tu8 -j 40 -N 8 "$tmp/bad_pair.o")
relocations=$(od -An -tu8 -j "$((section_table + 8 * 64 + 24))" -N 8 "$tmp/bad_pair.o")
printf '\000' | dd of="$tmp/bad_pair.o" bs=1 seek="$((relocations + 24 + 8))" conv=notrunc 2>/dev/null
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/bad_pair.o" "$tmp/globals.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "malformed ELF address relocation pair" "$tmp/error"
test ! -e "$tmp/rejected"
sed '/^#include /d' "$tmp/global_user.c" | cat "$tmp/globals.c" - > "$tmp/global_all.c"
"$ccx" --emit=exe "$tmp/global_all.c" -o "$tmp/global_direct"
"$ccx" --emit=ir "$tmp/global_all.c" -o "$tmp/global_all.ir"
"$ccx" --emit=exe "$tmp/global_all.ir" -o "$tmp/global_from_ir"
cmp "$tmp/global_direct" "$tmp/global_from_ir"

cat > "$tmp/increment.c" <<'C'
int increment(int n) { return n + 2; }
C
"$ccx" --emit=obj "$tmp/increment.c" -o "$tmp/increment.o"
"$ccx" --emit=obj tests/callbacks.c -o "$tmp/callbacks.o"
"$ccx" --emit=ir tests/callbacks.c -o "$tmp/callbacks.ir"
grep -q 'icall void' "$tmp/callbacks.ir"
grep -q 'icall i32' "$tmp/callbacks.ir"
"$ccx" --emit=obj "$tmp/callbacks.ir" -o "$tmp/callbacks_from_ir.o"
cmp "$tmp/callbacks.o" "$tmp/callbacks_from_ir.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/callbacks.o" "$tmp/increment.o" -o "$tmp/callbacks"
cat > "$tmp/callback_mismatch.c" <<'C'
extern int call9(int (*callback)(long, int, int, int, int, int, int, int, int));
int incompatible(void) { return call9(0); }
C
"$ccx" --emit=obj "$tmp/callback_mismatch.c" -o "$tmp/callback_mismatch.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/callbacks.o" "$tmp/increment.o" "$tmp/callback_mismatch.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "incompatible linked function signatures: call9" "$tmp/error"
test ! -e "$tmp/rejected"
sed 's/(\*increment_ptr)(int)/(*increment_ptr)(long)/' tests/callbacks.c > "$tmp/wrong_callback.c"
if "$ccx" --emit=obj "$tmp/wrong_callback.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "incompatible C types" "$tmp/error"
test ! -e "$tmp/rejected"
cat > "$tmp/bad_icall.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @main() -> i32 {
entry:
  %not_pointer = add.wrap.i32 1, 2
  %answer = icall i32 %not_pointer(i32 41)
  ret %answer
}
IR
if "$ccx" --emit=obj "$tmp/bad_icall.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "SSA value has wrong type: not_pointer" "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/static_left.c" <<'C'
static int counter = 20;
extern int counter;
static int next(void);
int next(void) { counter += 1; return counter; }
static int unused(void);
int left(void) {
    int (*callback)(void) = &next;
    return callback();
}
C
cat > "$tmp/static_right.c" <<'C'
static int counter = 20;
static int next(void) { counter += 1; return counter; }
int right(void) { return next(); }
C
cat > "$tmp/static_main.c" <<'C'
extern int left(void);
extern int right(void);
int next(void) { return 0; }
int main(void) { return left() + right() + next(); }
C
"$ccx" --emit=obj "$tmp/static_left.c" -o "$tmp/static_left.o"
"$ccx" --emit=obj "$tmp/static_right.c" -o "$tmp/static_right.o"
"$ccx" --emit=obj "$tmp/static_main.c" -o "$tmp/static_main.o"
"$ccx" --emit=ir "$tmp/static_left.c" -o "$tmp/static_left.ir"
grep -q '^local func @next(' "$tmp/static_left.ir"
grep -q '^local global @counter ' "$tmp/static_left.ir"
"$ccx" --emit=obj "$tmp/static_left.ir" -o "$tmp/static_left_from_ir.o"
cmp "$tmp/static_left.o" "$tmp/static_left_from_ir.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/static_left.o" "$tmp/static_main.o" "$tmp/static_right.o" -o "$tmp/static_linked"
cat > "$tmp/external_counter.c" <<'C'
extern int counter;
int main(void) { return counter; }
C
"$ccx" --emit=obj "$tmp/external_counter.c" -o "$tmp/external_counter.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/static_left.o" "$tmp/external_counter.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "undefined linked symbol: counter" "$tmp/error"
test ! -e "$tmp/rejected"
cat > "$tmp/undefined_static.c" <<'C'
static int missing(void);
int main(void) { return missing(); }
C
if "$ccx" --emit=obj "$tmp/undefined_static.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "undefined internal symbol: missing" "$tmp/error"
test ! -e "$tmp/rejected"

"$ccx" -Iruntime/include --emit=ir tests/lp64.c -o "$tmp/lp64.ir"
grep -q 'zext i64' "$tmp/lp64.ir"
grep -q 'narrow.i8s i32' "$tmp/lp64.ir"
grep -q 'load i8u' "$tmp/lp64.ir"
"$ccx" -I runtime/include --emit=exe tests/lp64.c -o "$tmp/lp64"
"$ccx" --emit=exe "$tmp/lp64.ir" -o "$tmp/lp64_from_ir"
cmp "$tmp/lp64" "$tmp/lp64_from_ir"
sed 's/^char unsigned;/char signed;/' targets/riscv64-linux-lp64.target > "$tmp/signed_char.target"
if "$ccx" --target-file="$tmp/signed_char.target" --emit=exe "$tmp/lp64.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "IR data layout does not match target" "$tmp/error"
cat > "$tmp/signed_char.c" <<'C'
int main(void) {
    char byte = 255;
    return byte + 43;
}
C
"$ccx" --target-file="$tmp/signed_char.target" --emit=exe "$tmp/signed_char.c" -o "$tmp/signed_char"

mkdir "$tmp/includes" "$tmp/other_includes"
printf '#define QUOTED 20\n' > "$tmp/quoted.h"
printf '#define QUOTED 99\n' > "$tmp/includes/quoted.h"
printf '#define ANGLE 21\n' > "$tmp/includes/angle.h"
printf '#define ANGLE 99\n' > "$tmp/other_includes/angle.h"
printf '#define ANGLE 99\n' > "$tmp/angle.h"
printf '#define FALLBACK 1\n' > "$tmp/other_includes/fallback.h"
cat > "$tmp/includes_test.c" <<'C'
#include "quoted.h"
#include <angle.h>
#include "fallback.h"
int main(void) { return QUOTED + ANGLE + FALLBACK; }
C
"$ccx" -I "$tmp/nonexistent" -I"$tmp/includes/" -I "$tmp/other_includes" --emit=exe "$tmp/includes_test.c" -o "$tmp/includes_test"
if "$ccx" --emit=exe "$tmp/includes_test.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "includes_test.c:2:1: include file not found: <angle.h>" "$tmp/error"
test ! -e "$tmp/rejected"

"$ccx" --emit=ir tests/arrays.c -o "$tmp/arrays.ir"
"$ccx" --emit=exe tests/arrays.c -o "$tmp/arrays"
"$ccx" --emit=exe "$tmp/arrays.ir" -o "$tmp/arrays_from_ir"
cmp "$tmp/arrays" "$tmp/arrays_from_ir"
"$ccx" --emit=ir tests/array_initializers.c -o "$tmp/array_initializers.ir"
"$ccx" --emit=exe tests/array_initializers.c -o "$tmp/array_initializers"
"$ccx" --emit=exe "$tmp/array_initializers.ir" -o "$tmp/array_initializers_from_ir"
printf 'char bad[1] = "long";\n' > "$tmp/bad_string_array.c"
if "$ccx" --emit=obj "$tmp/bad_string_array.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'string initializer exceeds array bound' "$tmp/error"
printf 'int bad[] = { sizeof bad };\n' > "$tmp/incomplete_array.c"
if "$ccx" --emit=obj "$tmp/incomplete_array.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'incomplete array or object size exceeds limit' "$tmp/error"
test ! -e "$tmp/rejected"
"$ccx" --emit=ir tests/bitwise.c -o "$tmp/bitwise.ir"
"$ccx" --emit=exe tests/bitwise.c -o "$tmp/bitwise"
"$ccx" -Iruntime/include --emit=exe tests/boolean.c -o "$tmp/boolean"
"$ccx" -Iruntime/include --emit=ir tests/integer_widths.c -o "$tmp/integer_widths.ir"
"$ccx" --emit=exe "$tmp/integer_widths.ir" -o "$tmp/integer_widths"
grep -q 'load i16s' "$tmp/integer_widths.ir"
grep -q 'load i16u' "$tmp/integer_widths.ir"
"$ccx" -Iruntime/include --emit=exe tests/layout_c11.c -o "$tmp/layout_c11"
"$ccx" -Iruntime/include --emit=ir tests/unions.c -o "$tmp/unions.ir"
"$ccx" --emit=exe "$tmp/unions.ir" -o "$tmp/unions"
printf 'union Clash { int n; }; struct Clash value;\n' > "$tmp/bad_union.c"
if "$ccx" --emit=obj "$tmp/bad_union.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'tag already names a different record kind: Clash' "$tmp/error"
test ! -e "$tmp/rejected"
printf '_Static_assert(0, "broken layout");\n' > "$tmp/bad_static_assert.c"
if "$ccx" --emit=obj "$tmp/bad_static_assert.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'static assertion failed: broken layout' "$tmp/error"
test ! -e "$tmp/rejected"
"$ccx" --emit=exe "$tmp/bitwise.ir" -o "$tmp/bitwise_from_ir"
cmp "$tmp/bitwise" "$tmp/bitwise_from_ir"

"$ccx" --emit=ir tests/switch.c -o "$tmp/switch.ir"
"$ccx" --emit=exe tests/switch.c -o "$tmp/switch"
"$ccx" --emit=exe "$tmp/switch.ir" -o "$tmp/switch_from_ir"
"$ccx" --emit=ir tests/volatile.c -o "$tmp/volatile.ir"
test "$(grep -c 'load volatile i16u ' "$tmp/volatile.ir")" -eq 7
test "$(grep -c 'store volatile i16 ' "$tmp/volatile.ir")" -eq 1
grep -q 'load volatile ptr ' "$tmp/volatile.ir"
grep -q 'load volatile i32 ' "$tmp/volatile.ir"
grep -q 'load volatile i16u .*, align 2$' "$tmp/volatile.ir"
grep -q 'load volatile ptr .*, align 8$' "$tmp/volatile.ir"
"$ccx" --emit=exe "$tmp/volatile.ir" -o "$tmp/volatile"
"$ccx" --emit=exe tests/memory_alignment.ir -o "$tmp/memory_alignment"
sed 's/align 2/align 3/' tests/memory_alignment.ir > "$tmp/bad_alignment.ir"
if "$ccx" --emit=exe "$tmp/bad_alignment.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'invalid memory access alignment' "$tmp/error"
sed 's/store i64/store volatile i64/' tests/memory_alignment.ir > "$tmp/unaligned_volatile.ir"
if "$ccx" --emit=exe "$tmp/unaligned_volatile.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'target cannot encode an unaligned volatile access: riscv64-linux-lp64' "$tmp/error"
test ! -e "$tmp/rejected"
printf 'void bad(volatile int *p) { int *q = p; }\n' > "$tmp/bad_volatile.c"
if "$ccx" --emit=obj "$tmp/bad_volatile.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'discarded volatile qualifier' "$tmp/error"
printf 'void bad(volatile const int *p) { *p = 2; }\n' > "$tmp/bad_volatile.c"
if "$ccx" --emit=obj "$tmp/bad_volatile.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'assignment requires a modifiable lvalue' "$tmp/error"
test ! -e "$tmp/rejected"

"$ccx" --emit=ir tests/goto.c -o "$tmp/goto.ir"
"$ccx" --emit=exe "$tmp/goto.ir" -o "$tmp/goto"
printf 'void bad(void) { goto missing; }\n' > "$tmp/bad_goto.c"
if "$ccx" --emit=obj "$tmp/bad_goto.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'undefined C label: missing' "$tmp/error"
printf 'void bad(void) { there: ; there: ; }\n' > "$tmp/bad_goto.c"
if "$ccx" --emit=obj "$tmp/bad_goto.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'duplicate C label: there' "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/duplicate_cases.c" <<'C'
int bad(unsigned n) { switch (n) { case -1: return 0; case 0xffffffffU: return 1; } return 2; }
C
if "$ccx" --emit=obj "$tmp/duplicate_cases.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "duplicate case value" "$tmp/error"
cat > "$tmp/duplicate_defaults.c" <<'C'
int bad(int n) { switch (n) { default: return 0; default: return 1; } }
C
if "$ccx" --emit=obj "$tmp/duplicate_defaults.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "duplicate default label" "$tmp/error"
printf 'int bad(void) { case 0: return 0; }\n' > "$tmp/missing_switch.c"
if "$ccx" --emit=obj "$tmp/missing_switch.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "case or default label outside a switch" "$tmp/error"
printf 'int bad(int *ptr) { switch (ptr) { default: return 0; } }\n' > "$tmp/bad_switch_type.c"
if "$ccx" --emit=obj "$tmp/bad_switch_type.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "switch requires an integer expression" "$tmp/error"
cat > "$tmp/vla.c" <<'C'
int use(int n) { int array[n]; return array[0]; }
C
if "$ccx" --emit=obj "$tmp/vla.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "expected integer constant expression: n" "$tmp/error"
printf 'int bad[12 / 0];\n' > "$tmp/bad_bound.c"
if "$ccx" --emit=obj "$tmp/bad_bound.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "division by zero in constant expression" "$tmp/error"
printf 'enum Bad { Overflow = 2147483647 + 1 };\n' > "$tmp/overflow.c"
if "$ccx" --emit=obj "$tmp/overflow.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "signed overflow in constant expression" "$tmp/error"
printf 'enum Bad { TooLarge = 4294967295U };\n' > "$tmp/large_enum.c"
if "$ccx" --emit=obj "$tmp/large_enum.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "enumerator is outside the range of int" "$tmp/error"
test ! -e "$tmp/rejected"

"$ccx" --emit=ir tests/block_static.c -o "$tmp/block_static.ir"
grep -q 'local global @ccx.static.* bss' "$tmp/block_static.ir"
grep -q 'local global @ccx.static.* rodata' "$tmp/block_static.ir"
"$ccx" --emit=exe tests/block_static.c -o "$tmp/block_static"
"$ccx" --emit=exe "$tmp/block_static.ir" -o "$tmp/block_static_from_ir"
cat > "$tmp/bad_static.c" <<'C'
int f(void) { return 42; }
int g(void) { static int value = f(); return value; }
C
if "$ccx" --emit=obj "$tmp/bad_static.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'expected integer constant expression' "$tmp/error"
test ! -e "$tmp/rejected"

printf 'int counter = 41;\nint increment(int value) { return value + 1; }\n' > "$tmp/data_reloc_defs.c"
"$ccx" --emit=obj "$tmp/data_reloc_defs.c" -o "$tmp/data_reloc_defs.o"
"$ccx" --emit=obj tests/data_relocations.c -o "$tmp/data_reloc.o"
"$ccx" --emit=ir tests/data_relocations.c -o "$tmp/data_reloc.ir"
grep -q 'reloc @address, 0, @counter;' "$tmp/data_reloc.ir"
grep -q 'reloc @entries, 8, @increment;' "$tmp/data_reloc.ir"
"$ccx" --emit=obj "$tmp/data_reloc.ir" -o "$tmp/data_reloc_from_ir.o"
cmp "$tmp/data_reloc.o" "$tmp/data_reloc_from_ir.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/data_reloc.o" "$tmp/data_reloc_defs.o" -o "$tmp/data_reloc"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/data_reloc_defs.o" "$tmp/data_reloc_from_ir.o" -o "$tmp/data_reloc_reversed"
cat "$tmp/data_reloc_defs.c" tests/data_relocations.c > "$tmp/direct_data_reloc.c"
"$ccx" --emit=exe "$tmp/direct_data_reloc.c" -o "$tmp/data_reloc_direct"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/data_reloc.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'undefined linked symbol: counter' "$tmp/error"
cat > "$tmp/bad_data_reloc.ir" <<'IR'
ir 1
target riscv64-linux-lp64
global @x data 4, 4 = {42};
global @ptr rodata 8, 8;
reloc @ptr, 1, @x;
IR
if "$ccx" --emit=obj "$tmp/bad_data_reloc.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'data relocation exceeds initialized storage' "$tmp/error"
sed '/^reloc.absolute /d' targets/riscv64-linux-lp64.target > "$tmp/no_data_reloc.target"
if "$ccx" --target-file="$tmp/no_data_reloc.target" --emit=obj "$tmp/data_reloc.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'target lacks an absolute data relocation' "$tmp/error"
test ! -e "$tmp/rejected"

"$ccx" --emit=ir tests/aggregate_returns.c -o "$tmp/aggregate_returns.ir"
grep -q 'call byval(16, 8) %[a-z0-9]*, @pair' "$tmp/aggregate_returns.ir"
grep -q 'icall byval(3, 1)' "$tmp/aggregate_returns.ir"
"$ccx" --emit=exe "$tmp/aggregate_returns.ir" -o "$tmp/aggregate_returns_from_ir"
"$ccx" --emit=exe tests/aggregate_returns.c -o "$tmp/aggregate_returns"
(printf '#define CALLER_ONLY 1\n'; cat tests/aggregate_returns.c) > "$tmp/aggregate_caller.c"
(printf '#define CALLEE_ONLY 1\n'; cat tests/aggregate_returns.c) > "$tmp/aggregate_callee.c"
"$ccx" --emit=obj "$tmp/aggregate_caller.c" -o "$tmp/aggregate_caller.o"
"$ccx" --emit=obj "$tmp/aggregate_callee.c" -o "$tmp/aggregate_callee.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/aggregate_caller.o" "$tmp/aggregate_callee.o" -o "$tmp/aggregate_linked"

cat > "$tmp/mismatched_aggregate.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @pair(%a: i32, %b: i32) -> ptr {
entry:
  ret 0
}
IR
"$ccx" --emit=obj "$tmp/mismatched_aggregate.ir" -o "$tmp/mismatched_aggregate.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/aggregate_caller.o" "$tmp/mismatched_aggregate.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'incompatible linked function signatures: pair' "$tmp/error"
test ! -e "$tmp/rejected"

"$ccx" --emit=ir tests/byval.c -o "$tmp/byval.ir"
grep -q 'byval(12, 4)' "$tmp/byval.ir"
grep -q 'icall i32 .*byval(2, 1)' "$tmp/byval.ir"
"$ccx" --emit=exe "$tmp/byval.ir" -o "$tmp/byval_from_ir"
"$ccx" --emit=exe tests/byval.c -o "$tmp/byval"
cmp "$tmp/byval" "$tmp/byval_from_ir"

cat > "$tmp/byval_caller.ir" <<'IR'
ir 1
target riscv64-linux-lp64
extern @callee(%arg: byval(12, 4)) -> i32;
func @main() -> i32 {
entry:
  %object = alloc 12, 4
  %answer = call i32 @callee(%object)
  ret %answer
}
IR
cat > "$tmp/byval_callee.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @callee(%arg: byval(16, 8)) -> i32 {
entry:
  ret 42
}
IR
"$ccx" --emit=obj "$tmp/byval_caller.ir" -o "$tmp/byval_caller.o"
"$ccx" --emit=obj "$tmp/byval_callee.ir" -o "$tmp/byval_callee.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/byval_caller.o" "$tmp/byval_callee.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "incompatible linked function signatures: callee" "$tmp/error"
sed 's/byval(16, 8)/byval(16, 3)/' "$tmp/byval_callee.ir" > "$tmp/byval_invalid.ir"
if "$ccx" --emit=obj "$tmp/byval_invalid.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "invalid byval size or alignment" "$tmp/error"

cat > "$tmp/stop.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @stop() -> void {
entry:
  unreachable
}
IR
"$ccx" --emit=ir tests/noreturn.c -o "$tmp/noreturn.ir"
grep -q '^  unreachable$' "$tmp/noreturn.ir"
"$ccx" --emit=obj "$tmp/noreturn.ir" -o "$tmp/noreturn.o"
"$ccx" --emit=obj "$tmp/stop.ir" -o "$tmp/stop.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/noreturn.o" "$tmp/stop.o" -o "$tmp/noreturn"
printf '_Noreturn void stop(void) { return; }\n' > "$tmp/invalid_noreturn.c"
if "$ccx" --emit=obj "$tmp/invalid_noreturn.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "_Noreturn function cannot return" "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/trap.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @trap() -> void {
entry:
  unreachable
}
IR
"$ccx" build tools/parse.ccx --emit=obj -o "$tmp/own_parse.o"
"$ccx" -Iruntime/include --emit=obj src/main.c -o "$tmp/own_main.o"
"$ccx" -Iruntime/include --emit=obj src/pp.c -o "$tmp/own_pp.o"
cat > "$tmp/string_runtime.ccx" <<'MANIFEST'
target targets/riscv64-linux-lp64.target
module runtime.string runtime/string.ccx
MANIFEST
"$ccx" build "$tmp/string_runtime.ccx" --emit=obj -o "$tmp/runtime_string.o"
"$ccx" build tests/modules/bytes_host.ccx --emit=obj -o "$tmp/runtime_bytes.o"
"$ccx" build tools/ir_write.ccx --emit=obj -o "$tmp/own_ir_write.o"
"$ccx" -Iruntime/include --emit=obj src/ir.c -o "$tmp/own_ir.o"
"$ccx" -Iruntime/include --emit=obj src/target.c -o "$tmp/own_target.o"
"$ccx" -Iruntime/include --emit=obj tests/macros.c -o "$tmp/macros.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/macros.o" "$tmp/runtime_string.o" "$tmp/runtime_bytes.o" -o "$tmp/macros"
cat > "$tmp/macro_errors.c" <<'C'
#define JOIN(a, b) a ## b
int bad = JOIN(+, *);
C
if "$ccx" --emit=obj "$tmp/macro_errors.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'macro paste does not form a preprocessing token' "$tmp/error"
printf '#define F(a, a) a\n' > "$tmp/macro_errors.c"
if "$ccx" --emit=obj "$tmp/macro_errors.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'duplicate macro parameter' "$tmp/error"
printf '#define F(a, b) a+b\nint bad = F(1);\n' > "$tmp/macro_errors.c"
if "$ccx" --emit=obj "$tmp/macro_errors.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'wrong number of macro arguments' "$tmp/error"
printf '#define V(a, ...) a\nint bad = V(1);\n' > "$tmp/macro_errors.c"
if "$ccx" --emit=obj "$tmp/macro_errors.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'wrong number of macro arguments' "$tmp/error"
printf '#define F(a) a\nint bad = F(1;\n' > "$tmp/macro_errors.c"
if "$ccx" --emit=obj "$tmp/macro_errors.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'unterminated macro invocation' "$tmp/error"
cat > "$tmp/macro_line.c" <<'C'
#define F(a) a
int main(void) {
    return F
        (1)
        + unknown_name;
}
C
if "$ccx" --emit=obj "$tmp/macro_line.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'macro_line.c:5:.*unknown_name' "$tmp/error"
test ! -e "$tmp/rejected"
"$ccx" --emit=exe tests/pp_condition.c -o "$tmp/pp_condition"
printf '#if 1 / 0\n#endif\n' > "$tmp/bad_condition.c"
if "$ccx" --emit=obj "$tmp/bad_condition.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'division by zero in preprocessor condition' "$tmp/error"
printf '#if defined()\n#endif\n' > "$tmp/bad_condition.c"
if "$ccx" --emit=obj "$tmp/bad_condition.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'defined requires a macro identifier' "$tmp/error"
printf '#if 1 << 64\n#endif\n' > "$tmp/bad_condition.c"
if "$ccx" --emit=obj "$tmp/bad_condition.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'invalid shift count in preprocessor condition' "$tmp/error"
test ! -e "$tmp/rejected"
"$ccx" -Iruntime/include -Isrc --emit=obj tests/parser_bootstrap.c -o "$tmp/own_test.o"
"$ccx" --emit=obj "$tmp/trap.ir" -o "$tmp/trap.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/own_test.o" "$tmp/own_parse.o" "$tmp/runtime_string.o" "$tmp/runtime_bytes.o" "$tmp/trap.o" -o "$tmp/parser_bootstrap"
cat > "$tmp/linux_runtime.ccx" <<'MANIFEST'
target targets/riscv64-linux-lp64.target
module ccx.location src/location.ccx
module runtime.linux runtime/linux.ccx
entry runtime.linux
MANIFEST
"$ccx" build "$tmp/linux_runtime.ccx" --emit=obj -o "$tmp/runtime_linux.o"
"$ccx" build "$tmp/linux_runtime.ccx" --emit=host-c -o "$tmp/linux_host.c"
grep -Fq 'syscall3((64), fd' "$tmp/linux_host.c"
grep -Fq '#include "linux_host.c.deps.h"' "$tmp/linux_host.c"
grep -Fq '} Location;' "$tmp/linux_host.c.deps.h"
"$ccx" build "$tmp/linux_runtime.ccx" --target-file=targets/x86-64-linux-lp64.target --emit=host-c -o "$tmp/linux_host_x86.c"
grep -Fq 'syscall3((1), fd' "$tmp/linux_host_x86.c"
cat > "$tmp/target_runtime.ccx" <<'MANIFEST'
target targets/riscv64-linux-lp64.target
include runtime/include
include src
source tests/runtime_bootstrap.c
module ccx.types src/types.ccx
module ccx.abi src/abi.ccx
module ccx.lexer src/parse.ccx
source src/pp.c
source src/ir.c
module runtime.string runtime/string.ccx
module runtime.bytes runtime/bytes.ccx
module ccx.location src/location.ccx
module runtime.linux runtime/linux.ccx
MANIFEST
"$ccx" -Iruntime/include -Isrc --emit=obj tests/runtime_bootstrap.c -o "$tmp/own_runtime_test.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/own_runtime_test.o" "$tmp/own_pp.o" "$tmp/own_parse.o" "$tmp/own_ir.o" "$tmp/runtime_linux.o" "$tmp/runtime_string.o" "$tmp/runtime_bytes.o" -o "$tmp/runtime_bootstrap"
cat > "$tmp/bad_syscall.ir" <<'IR'
ir 1
target riscv64-linux-lp64
extern @__ccx_syscall6(%n: i32) -> i32;
func @main() -> i32 {
entry:
  %x = call i32 @__ccx_syscall6(93)
  ret %x
}
IR
if "$ccx" --emit=exe "$tmp/bad_syscall.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'invalid runtime syscall signature' "$tmp/error"
test ! -e "$tmp/rejected"

printf 'int manifest_value(void) { return 42; }\n' > "$tmp/manifest callee.c"
cat > "$tmp/manifest_main.c" <<'C'
#include <stdint.h>
int manifest_value(void);
int main(void) { return manifest_value() + UINT64_C(0); }
C
cat > "$tmp/build.ccx" <<EOF
# Include order and source order are preserved.

target targets/riscv64-linux-lp64.target
include runtime/include
source $tmp/manifest_main.c
source $tmp/manifest callee.c
output $tmp/manifest_default
EOF
"$ccx" build "$tmp/build.ccx" -o "$tmp/manifest_override"
test ! -e "$tmp/manifest_default"
"$ccx" build "$tmp/build.ccx"
cmp "$tmp/manifest_default" "$tmp/manifest_override"
printf '# invalid manifest\nunknown option\n' > "$tmp/bad_build.ccx"
if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'bad_build.ccx:2:1: unknown manifest directive: unknown' "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/main_args.c" <<'C'
int main(int argc, char **argv)
{
    if (argc < 1 || !argv || !argv[0] || !argv[0][0] || argv[argc])
        return 1;
    if (argc > 1 && argv[1][0] != 'a')
        return 2;
    return 42;
}
C
"$ccx" --emit=exe "$tmp/main_args.c" -o "$tmp/main_args"
"$ccx" --emit=obj "$tmp/main_args.c" -o "$tmp/main_args.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/main_args.o" -o "$tmp/main_args_linked"

printf 'int main(int argc) { return argc; }\n' > "$tmp/bad_main.c"
if "$ccx" --emit=exe "$tmp/bad_main.c" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'executable entry requires main() or main(i32, ptr) returning i32' "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/dead_edge.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @main() -> i32 {
entry:
  br join
dead:
  %unavailable = add.wrap.i32 40, 2
  br join
join:
  ret %unavailable
}
IR
if "$ccx" --emit=obj "$tmp/dead_edge.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "SSA definition does not dominate use" "$tmp/error"

for profile in aarch64-linux-lp64 x86-64-linux-lp64; do
    case $profile in
        aarch64-*) arch=arm; expected=400580d2c0035fd6 ;;
        x86-*) arch=x86; expected=4881c4f8ffffff4c89a4240000000048c7c02a0000004c8ba424000000004881c408000000c3 ;;
    esac
    "$ccx" target check "targets/$profile.target"
    "$ccx" build "$tmp/mixed.ccx" --target-file="targets/$profile.target" -o "$tmp/${arch}_modules"
    "$ccx" build tests/modules/platform_build.ccx --target-file="targets/$profile.target" -o "$tmp/${arch}_modules_platform"
    "$ccx" build tests/modules/abi_build.ccx --target-file="targets/$profile.target" -o "$tmp/${arch}_modules_abi"
    "$ccx" build tests/modules/bytes_target.ccx --target-file="targets/$profile.target" -o "$tmp/${arch}_modules_bytes"
    "$ccx" build "$tmp/target_runtime.ccx" --target-file="targets/$profile.target" -o "$tmp/${arch}_runtime_bootstrap"
    sed "s/riscv64-linux-lp64/$profile/" "$tmp/constant.ir" > "$tmp/${arch}_constant.ir"
    "$ccx" --emit=bin "$tmp/${arch}_constant.ir" -o "$tmp/${arch}_constant.bin"
    bytes=$(od -An -tx1 -v "$tmp/${arch}_constant.bin" | tr -d '[:space:]')
    test "$bytes" = "$expected"
    "$ccx" --target="$profile" --emit=ir tests/members.c -o "$tmp/${arch}_members.ir"
    "$ccx" --emit=exe "$tmp/${arch}_members.ir" -o "$tmp/${arch}_members_from_ir"
    "$ccx" --target="$profile" --emit=exe tests/members.c -o "$tmp/${arch}_members"
    "$ccx" --target="$profile" --emit=exe tests/bitwise.c -o "$tmp/${arch}_bitwise"
    "$ccx" -Iruntime/include --target="$profile" --emit=exe tests/boolean.c -o "$tmp/${arch}_boolean"
    "$ccx" -Iruntime/include --target="$profile" --emit=exe tests/integer_widths.c -o "$tmp/${arch}_integer_widths"
    "$ccx" -Iruntime/include --target="$profile" --emit=exe tests/layout_c11.c -o "$tmp/${arch}_layout_c11"
    "$ccx" -Iruntime/include --target="$profile" --emit=exe tests/unions.c -o "$tmp/${arch}_unions"
    sed "s/riscv64-linux-lp64/$profile/" "$tmp/unaligned_volatile.ir" > "$tmp/${arch}_memory_alignment.ir"
    "$ccx" --emit=exe "$tmp/${arch}_memory_alignment.ir" -o "$tmp/${arch}_memory_alignment"
    "$ccx" --target="$profile" --emit=exe tests/volatile.c -o "$tmp/${arch}_volatile"
    "$ccx" --target="$profile" --emit=exe tests/goto.c -o "$tmp/${arch}_goto"
    "$ccx" --target="$profile" --emit=exe tests/aggregate_returns.c -o "$tmp/${arch}_aggregate"
    "$ccx" --target="$profile" --emit=exe "$tmp/main_args.c" -o "$tmp/${arch}_main_args"
    "$ccx" build "$tmp/build.ccx" --target-file="targets/$profile.target" -o "$tmp/${arch}_manifest"
    "$ccx" --target="$profile" --emit=obj tests/data_relocations.c -o "$tmp/${arch}_reloc.o"
    "$ccx" --target="$profile" --emit=obj "$tmp/data_reloc_defs.c" -o "$tmp/${arch}_reloc_defs.o"
    "$ccx" --target="$profile" --emit=exe "$tmp/${arch}_reloc.o" "$tmp/${arch}_reloc_defs.o" -o "$tmp/${arch}_linked"
done

run_target()
{
    bin=$1
    status=0
    if [ -n "$runner" ]; then
        "$runner" "$bin" || status=$?
    else
        "$bin" || status=$?
    fi
    test "$status" = 42
}

runner=${QEMU_RISCV64:-}
if [ -n "${QEMU_RISCV64:-}" ] || { [ "$(uname -s)" = Linux ] && [ "$(uname -m)" = riscv64 ]; }; then
    run_target "$tmp/main"
    run_target "$tmp/linked"
    run_target "$tmp/reversed"
    run_target "$tmp/members"
    run_target "$tmp/members_from_ir"
    run_target "$tmp/method_linked"
    run_target "$tmp/global_linked"
    run_target "$tmp/global_direct"
    run_target "$tmp/callbacks"
    run_target "$tmp/static_linked"
    run_target "$tmp/lp64"
    run_target "$tmp/signed_char"
    run_target "$tmp/includes_test"
    run_target "$tmp/arrays"
    run_target "$tmp/array_initializers"
    run_target "$tmp/array_initializers_from_ir"
    run_target "$tmp/bitwise"
    run_target "$tmp/boolean"
    run_target "$tmp/integer_widths"
    run_target "$tmp/layout_c11"
    run_target "$tmp/unions"
    run_target "$tmp/switch"
    run_target "$tmp/switch_from_ir"
    run_target "$tmp/volatile"
    run_target "$tmp/memory_alignment"
    run_target "$tmp/modules"
    run_target "$tmp/modules_platform"
    run_target "$tmp/modules_abi"
    run_target "$tmp/modules_bytes"
    run_target "$tmp/goto"
    run_target "$tmp/block_static"
    run_target "$tmp/block_static_from_ir"
    run_target "$tmp/data_reloc"
    run_target "$tmp/data_reloc_reversed"
    run_target "$tmp/data_reloc_direct"
    run_target "$tmp/byval"
    run_target "$tmp/aggregate_returns"
    run_target "$tmp/aggregate_returns_from_ir"
    run_target "$tmp/aggregate_linked"
    run_target "$tmp/noreturn"
    run_target "$tmp/parser_bootstrap"
    run_target "$tmp/runtime_bootstrap"
    run_target "$tmp/macros"
    run_target "$tmp/pp_condition"
    run_target "$tmp/main_args"
    run_target "$tmp/manifest_override"
    run_target "$tmp/main_args_linked"
fi

for machine in aarch64 x86_64; do
    case $machine in
        aarch64) arch=arm; runner=${QEMU_AARCH64:-} ;;
        x86_64) arch=x86; runner=${QEMU_X86_64:-} ;;
    esac
    if [ -n "$runner" ] || { [ "$(uname -s)" = Linux ] && [ "$(uname -m)" = "$machine" ]; }; then
        for fixture in members members_from_ir bitwise boolean integer_widths layout_c11 unions volatile memory_alignment modules modules_platform modules_abi modules_bytes runtime_bootstrap goto aggregate main_args manifest linked; do
            run_target "$tmp/${arch}_$fixture"
        done
    fi
done
