#!/bin/sh
set -eu

ccx=$1
. tests/runner.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

cat > "$tmp/proven" <<'IR'
global @table data 1, 1 = {42};
func @bounded(%i: i64) -> i32 {
entry:
  %within = cmp lt.u i64 %i, 4
  cbr i32 %within, narrowed, fallback
narrowed:
  %checked = cmp lt.u i64 %i, 8
  cbr i32 %checked, success, trap
success:
  ret 42
fallback:
  ret 43
trap:
  unreachable
}
func @extent(%p: ptr) -> i32 {
entry:
  %n = load volatile i8u %p
  %checked = cmp lt.u i32 %n, 256
  cbr i32 %checked, success, trap
success:
  ret %n
trap:
  unreachable
}
func @main() -> i32 {
entry:
  %p = addr @table
  %n = call i32 @extent(%p)
  %m = call i32 @bounded(3)
  %answer = add.wrap.i32 %n, %m
  ret %answer
}
IR

cat > "$tmp/required" <<'IR'
func @check(%i: i64 !fact.range(0..3), %c: i32) -> i32 {
entry:
  %within = cmp lt.u i64 %i, 4
  cbr i32 %within, guarded, alternate
guarded:
  cbr i32 %c, check, otherwise
alternate:
  br check
otherwise:
  ret 43
check:
  %checked = cmp lt.u i64 %i, 8
  cbr i32 %checked, success, trap !fact.guard(true)
success:
  ret 42
trap:
  unreachable
}
func @main() -> i32 {
entry:
  %result = call i32 @check(9, 1)
  ret %result
}
IR

cat > "$tmp/claims" <<'IR'
func @check(%i: i32 !fact.range(0..1)) -> i32 {
entry:
  br next(%i)
next(%n: i32 !fact.range(0..1)):
  %checked = cmp eq i32 %n, 42
  cbr i32 %checked, success, fallback !fact.guard(true)
success:
  ret 42
fallback:
  ret 43
}
func @main() -> i32 {
entry:
  %result = call i32 @check(42)
  ret %result
}
IR

cat > "$tmp/guard" <<'IR'
func @main() -> i32 {
entry:
  cbr i32 0, fallback, success !fact.guard(true)
fallback:
  ret 43
success:
  ret 42
}
IR

# The function already has 256 blocks. Its audit must fit even though adding
# one more IR block would exceed the ordinary control-flow budget.
cat > "$tmp/full" <<'IR'
func @capacity(%x: i32 !fact.range(-1..2147483650), %y: i32, %flag: i64) -> i32 {
entry:
  br check(%y)
check(%received: i32 !fact.range(40..50)):
  %answer !fact.range(41..48) = add.wrap.i32 %received, 1 !fact.range(42..51)
  cbr i64 %flag, other, b3 !fact.guard(false)
other:
  ret 37
IR
awk 'BEGIN {
    for (i = 3; i < 255; ++i)
        printf "b%d:\n  br b%d\n", i, i + 1;
    print "b255:\n  ret %answer\n}";
}' >> "$tmp/full"
cat >> "$tmp/full" <<'IR'
func @run(%test: i32) -> i32 {
entry:
  %first = cmp eq i32 %test, 1
  cbr i32 %first, bad_input, check_block
bad_input:
  %a = call i32 @capacity(-2, 41, 0)
  ret %a
check_block:
  %second = cmp eq i32 %test, 2
  cbr i32 %second, bad_block, check_instruction
bad_block:
  %b = call i32 @capacity(-1, 51, 0)
  ret %b
check_instruction:
  %third = cmp eq i32 %test, 3
  cbr i32 %third, bad_instruction, check_guard
bad_instruction:
  %c = call i32 @capacity(-1, 40, 0)
  ret %c
check_guard:
  %fourth = cmp eq i32 %test, 4
  cbr i32 %fourth, bad_guard, check_wrap
bad_guard:
  %d = call i32 @capacity(-1, 41, 4294967296)
  ret %d
check_wrap:
  %fifth = cmp eq i32 %test, 5
  cbr i32 %fifth, wrap, check_definition
wrap:
  %e = call i32 @capacity(-2147483647, 41, 0)
  ret %e
check_definition:
  %sixth = cmp eq i32 %test, 6
  cbr i32 %sixth, bad_definition, success
bad_definition:
  %f = call i32 @capacity(-1, 50, 0)
  ret %f
success:
  %g = call i32 @capacity(-1, 41, 0)
  ret %g
}
func @main(%argc: i32, %argv: ptr) -> i32 {
entry:
  %test = sub.wrap.i32 %argc, 1
  %code = call i32 @run(%test)
  ret %code
}
IR

cat > "$tmp/accepted.ccx" <<'CCX'
module tests.accepted;
export int read_at(span int values, unsigned n) { return values[n]; }
CCX
cat > "$tmp/rejected.ccx" <<'CCX'
module tests.rejected;
int main(void) { int data[2] = {0}; span int view = data; return view[2]; }
CCX

run_outputs()
{
    python3 - "$tmp" "$@" <<'PY'
import pathlib
import resource
import signal
import subprocess
import sys

resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
directory = pathlib.Path(sys.argv[1])
runner = sys.argv[2:]
for level in (0, 1):
    for name, expected in {
        "proven": 84, "proven-audit": 84, "claims": 42, "guard": 42,
        "claims-audit": None, "guard-audit": None, "required": None,
    }.items():
        path = directory / f"{name}-{level}"
        status = subprocess.run([*runner, path], timeout=10).returncode
        allowed = {-signal.SIGILL, -signal.SIGTRAP} if expected is None else {expected}
        if status not in allowed:
            raise SystemExit(f"{name} -O{level}: expected {sorted(allowed)}, got {status}")
    for name in ("full-plain", "full-audit"):
        for test, expected in enumerate((42, 42, 52, 41, 37, 42, 51)):
            path = directory / f"{name}-{level}"
            status = subprocess.run([*runner, path, *(["argument"] * test)], timeout=10).returncode
            trapped = name == "full-audit" and test not in (0, 5)
            allowed = {-signal.SIGILL, -signal.SIGTRAP} if trapped else {expected}
            if status not in allowed:
                raise SystemExit(f"{name} -O{level} case {test}: expected {sorted(allowed)}, got {status}")
PY
}

for target in riscv64-linux-lp64 aarch64-linux-lp64 x86-64-linux-lp64 aarch64-macos-lp64 x86-64-macos-lp64; do
    for fixture in proven required claims guard full; do
        printf 'ir 1\ntarget %s\n' "$target" > "$tmp/$fixture.ir"
        cat "$tmp/$fixture" >> "$tmp/$fixture.ir"
    done
    sed 's/ !fact\.[a-z]*([^)]*)//g' "$tmp/required.ir" > "$tmp/stripped.ir"
    for level in 0 1; do
        "$ccx" --target="$target" "-O$level" --emit=ir --ir-meta=none "$tmp/accepted.ccx" -o "$tmp/accepted-core.ir"
        "$ccx" --target="$target" "-O$level" --emit=ir --ir-meta=all --check-facts "$tmp/accepted.ccx" -o "$tmp/accepted-meta.ir"
        for meta in none all; do
            set --
            if [ "$meta" = all ]; then set -- --check-facts; fi
            if "$ccx" --target="$target" "-O$level" --emit=ir --ir-meta="$meta" "$@" "$tmp/rejected.ccx" \
                -o "$tmp/rejected.ir" 2>"$tmp/rejected-$meta"; then
                exit 1
            fi
            grep -Fxq "$tmp/rejected.ccx:2:70: span subscript is out of bounds" "$tmp/rejected-$meta"
            test ! -e "$tmp/rejected.ir"
        done
        cmp "$tmp/rejected-none" "$tmp/rejected-all"

        "$ccx" "-O$level" --emit=ir --ir-meta=all "$tmp/proven.ir" -o "$tmp/proven-out.ir"
        grep -Fq '%n !fact.range(0..255) = load volatile i8u' "$tmp/proven-out.ir"
        trap_count=$(grep -c '^  unreachable$' "$tmp/proven-out.ir" || true)
        test "${trap_count:-0}" -eq "$((2 - 2 * level))"
        "$ccx" "-O$level" --emit=exe "$tmp/required.ir" -o "$tmp/required-$level"
        "$ccx" "-O$level" --emit=exe "$tmp/stripped.ir" -o "$tmp/stripped-$level"
        cmp "$tmp/required-$level" "$tmp/stripped-$level"
        for fixture in proven claims guard; do
            "$ccx" "-O$level" --emit=exe "$tmp/$fixture.ir" -o "$tmp/$fixture-$level"
            "$ccx" "-O$level" --emit=exe --check-facts "$tmp/$fixture.ir" -o "$tmp/$fixture-audit-$level"
        done
        "$ccx" "-O$level" --emit=exe "$tmp/full.ir" -o "$tmp/full-plain-$level"
        "$ccx" "-O$level" --check-facts --emit=ir --ir-meta=none "$tmp/full.ir" -o "$tmp/full-audit.ir"
        test "$(grep -c '^  check\.' "$tmp/full-audit.ir")" -eq 5
        "$ccx" "-O$level" --emit=ir --ir-meta=none "$tmp/full-audit.ir" -o "$tmp/full-roundtrip.ir"
        cmp "$tmp/full-audit.ir" "$tmp/full-roundtrip.ir"
        "$ccx" "-O$level" --emit=obj "$tmp/full-roundtrip.ir" -o "$tmp/full-audit.o"
        "$ccx" --target="$target" --input=obj --emit=exe "$tmp/full-audit.o" -o "$tmp/full-audit-$level"
    done
    "$ccx" -O1 --emit=ir --check-facts "$tmp/proven.ir" -o "$tmp/audit.ir"
    grep -Fq 'cmp lt.s i32 255, %n' "$tmp/audit.ir"
    grep -Eq 'cbr i32 %checked, ccx\.fact\.block\.[0-9]+, ccx\.fact\.block\.[0-9]+' "$tmp/audit.ir"
    "$ccx" -O0 --emit=ir --ir-meta=all "$tmp/proven.ir" -o "$tmp/published.ir"
    "$ccx" -O1 --emit=ir --check-facts "$tmp/published.ir" -o "$tmp/reaudited.ir"
    grep -Fq 'load volatile i32 %ccx.fact.value.' "$tmp/reaudited.ir"
    grep -Eq 'cmp (lt\.s i32 255, %ccx\.fact\.value\.|gt\.s i32 %ccx\.fact\.value\.[0-9]+, 255)' "$tmp/reaudited.ir"
    case "$target" in
        riscv64-linux-lp64) if find_linux_runner riscv64; then run_outputs ${linux_runner:+"$linux_runner"}; fi ;;
        aarch64-linux-lp64) if find_linux_runner aarch64; then run_outputs ${linux_runner:+"$linux_runner"}; fi ;;
        x86-64-linux-lp64) if find_linux_runner x86_64; then run_outputs ${linux_runner:+"$linux_runner"}; fi ;;
        aarch64-macos-lp64) if find_macos_runner arm64; then run_outputs /usr/bin/arch -arm64; fi ;;
        x86-64-macos-lp64) if find_macos_runner x86_64; then run_outputs /usr/bin/arch -x86_64; fi ;;
    esac
done

printf 'ir 1\ntarget wasm32-none\n' > "$tmp/full.ir"
cat "$tmp/full" >> "$tmp/full.ir"
for level in 0 1; do
    "$ccx" "-O$level" --check-facts --emit=obj "$tmp/full.ir" -o "$tmp/full-wasm.o"
    "$ccx" --target=wasm32-none --input=obj --emit=exe --wasm-export=run=run "$tmp/full-wasm.o" -o "$tmp/full-$level.wasm"
done
if command -v "${CCX_WASM_NODE:-node}" >/dev/null 2>&1; then
    "${CCX_WASM_NODE:-node}" - "$tmp" <<'JS'
const fs = require('node:fs');
for (const level of [0, 1]) {
    const module = new WebAssembly.Module(fs.readFileSync(process.argv[2] + '/full-' + level + '.wasm'));
    const run = new WebAssembly.Instance(module).exports.run;
    for (let test = 0; test <= 6; ++test) {
        const shouldTrap = test !== 0 && test !== 5;
        let result;
        try {
            result = run(test);
        } catch (error) {
            if (shouldTrap && error instanceof WebAssembly.RuntimeError) continue;
            throw error;
        }
        if (shouldTrap || result !== 42)
            throw new Error('unexpected audited Wasm result for case ' + test + ' at -O' + level);
    }
}
JS
fi

# Valid targets may omit optional bitwise rules. Auditing an interval
# must add only operations the target already provides.
sed '/^rule or\.i32\.reg /d; /^rule and\.i32\.reg /d' targets/aarch64-linux-lp64.target > "$tmp/minimal.target"
printf 'ir 1\ntarget aarch64-linux-lp64\n' > "$tmp/minimal.ir"
cat "$tmp/claims" >> "$tmp/minimal.ir"
for level in 0 1; do
    "$ccx" --target-file="$tmp/minimal.target" "-O$level" --emit=obj --check-facts "$tmp/minimal.ir" -o "$tmp/minimal.o"
done

check_host_projection()
{
    case "$(uname -s)-$(uname -m)" in
        Darwin-arm64) host_target=aarch64-macos-lp64 ;;
        Darwin-x86_64) host_target=x86-64-macos-lp64 ;;
        Linux-aarch64) host_target=aarch64-linux-lp64 ;;
        Linux-x86_64) host_target=x86-64-linux-lp64 ;;
        Linux-riscv64) host_target=riscv64-linux-lp64 ;;
        *) return 0 ;;
    esac
    clang=${CCX_TEST_CLANG:-clang}
    if ! command -v "$clang" >/dev/null 2>&1; then
        skip_check clang "no Clang for projecting core checks"
        return 0
    fi
    sed '/^test /d; /^test-source /d; /^module tests\./d' tests/native/ir/optimize.build > "$tmp/project.build"
    case "$host_target" in
        *-linux-*) printf 'link runtime.linux\nlink runtime.string\nlink runtime.bytes\n' >> "$tmp/project.build" ;;
        *-macos-*) printf 'link runtime.host\nlink runtime.host_platform\nlink runtime.host_darwin\n' >> "$tmp/project.build" ;;
    esac
    printf 'module audit.project %s/project.ccx\nentry audit.project\n' "$tmp" >> "$tmp/project.build"
    cat > "$tmp/project.ccx" <<'CCX'
module audit.project;
import ccx.abi as abi;
import ccx.types as types;

int main(int argc, char **argv)
{
    static types::Target target;
    static types::Module module;
    types::Parser parser;
    if (argc != 4)
        return 1;
    char *description = abi::host_read(argv[1]);
    abi::parser_init(&parser, argv[1], description);
    abi::target_parse(&target, &parser);
    char *source = abi::host_read(argv[2]);
    abi::parser_init(&parser, argv[2], source);
    abi::ir_parse(&module, &parser);
    abi::ir_prepare(&module, &target, types::OPT_NONE);
    abi::ir_write_host_c(&module, &target, argv[3]);
    abi::ir_free_module(&module);
    abi::host_resize(source, 0);
    abi::host_resize(description, 0);
    return 0;
}
CCX
    "$ccx" build "$tmp/project.build" --target-file="targets/$host_target.target" -o "$tmp/project"
    for expected in true false; do
        cat > "$tmp/frame.ir" <<IR
ir 1
target $host_target
func @main() -> i32 {
entry:
  check.$expected ptr %slot
  %slot = alloc 8, 8
  ret 42
}
IR
        "$tmp/project" "targets/$host_target.target" "$tmp/frame.ir" "$tmp/frame.c"
        "$clang" -std=c11 -O2 -Werror -Wall -Wextra -Wpedantic "$tmp/frame.c" -o "$tmp/frame-$expected"
    done
    python3 - "$tmp" <<'PY'
import pathlib
import resource
import signal
import subprocess
import sys

resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
directory = pathlib.Path(sys.argv[1])
assert subprocess.run([directory / "frame-true"], timeout=10).returncode == 42
assert subprocess.run([directory / "frame-false"], timeout=10).returncode in (-signal.SIGILL, -signal.SIGTRAP)
PY
}

check_host_projection
