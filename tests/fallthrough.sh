#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=${2:-aarch64-macos-lp64}
fixture=$tmp/fallthrough.ir
sed "s/^target aarch64-macos-lp64$/target $target/" tests/ir/fallthrough.ir > "$fixture"

cat > "$tmp/driver.c" <<'SOURCE'
#include <stdint.h>
#if __STDC_HOSTED__
#include <assert.h>
#else
#define assert(condition) do { if (!(condition)) __builtin_trap(); } while (0)
#endif

extern uint64_t adjacent_args(uint64_t *, uint64_t, uint64_t);
extern uint64_t true_next(uint64_t *, uint64_t, uint64_t, int64_t);
extern uint64_t false_next(uint64_t *, uint64_t, uint64_t, int);
extern uint64_t terminal_order(uint64_t *, uint64_t, uint64_t, int);
extern int terminal_call(int);
extern uint64_t hinted_terminal(uint64_t *, uint64_t, uint64_t, int);
extern uint64_t hinted_flags(uint64_t *, uint64_t, uint64_t, int);
extern uint64_t same_next(uint64_t *, uint64_t, uint64_t, uint64_t);
extern uint64_t nonadjacent(uint64_t *, uint64_t, uint64_t, int);
extern uint64_t reenter(uint64_t *);
extern int far_conditional(uint64_t *, int, uint64_t, uint64_t);

static unsigned observations;

void observe_far(uint64_t value)
{
    assert(value == 73);
    ++observations;
}

#ifdef CCX_RV64_BRANCH_LIMITS
extern int rv_forward_limit(uint64_t *, int, uint64_t);
extern int rv_forward_retry(uint64_t *, int, uint64_t);
extern int rv_backward_limit(uint64_t *, int, uint64_t);
extern int rv_backward_retry(uint64_t *, int, uint64_t);

static void check_limit(int (*branch)(uint64_t *, int, uint64_t), uint64_t on_zero)
{
    uint64_t out = 0;
    unsigned before = observations;
    assert(branch(&out, 0, 73) == -7 && out == on_zero && observations == before);
    assert(branch(&out, 1, 73) == 42 && out == 1 && observations == before + 1);
}
#endif

int main(void)
{
    const uint64_t a = UINT64_C(0xFEDCBA9876543210), b = UINT64_C(0x119876543210FEDC);
    uint64_t out[] = {0, 0};
    assert(adjacent_args(out, a, b) == a && out[0] == a && out[1] == b);
    assert(true_next(out, a, b, INT64_MIN) == a && out[0] == b);
    assert(true_next(out, a, b, 0) == b && out[0] == a);
    assert(false_next(out, a, b, 1) == a && out[0] == b);
    assert(false_next(out, a, b, 0) == b && out[0] == a);
    assert(terminal_order(out, a, b, 1) == a && out[0] == b);
    assert(terminal_order(out, a, b, 0) == b && out[0] == a);
    assert(hinted_terminal(out, a, b, 1) == a && out[0] == b);
    assert(hinted_terminal(out, a, b, 0) == b && out[0] == a);
    assert(hinted_flags(out, a, b, -1) == a && out[0] == b);
    assert(hinted_flags(out, a, b, 0) == b && out[0] == a);
    assert(same_next(out, a, b, UINT64_MAX) == b && out[0] == a);
    assert(same_next(out, a, b, 0) == a && out[0] == b);
    assert(nonadjacent(out, a, b, 1) == a && out[0] == b);
    assert(nonadjacent(out, a, b, 0) == b && out[0] == a);
    for (uint64_t count = 1; count <= 5; ++count) {
        out[0] = count;
        assert(reenter(out) == 0 && out[0] == 0);
    }
    assert(far_conditional(out, 0, 73, 12) == -7 && out[0] == 0 && observations == 0);
    assert(far_conditional(out, 1, 73, 12) == 42 && out[0] == 12 && observations == 1);
    assert(terminal_call(0) == -7 && observations == 1);
    assert(terminal_call(1) == 42 && observations == 2);
#ifdef CCX_RV64_BRANCH_LIMITS
    check_limit(rv_forward_limit, 0);
    check_limit(rv_forward_retry, 0);
    check_limit(rv_backward_limit, 1);
    check_limit(rv_backward_retry, 1);
#endif
    return 0;
}
SOURCE


rv64_branch_limits() {
    # Volatile stores supply the padding. The wider constants vary it in four-byte steps.
    awk '
        function stores(count, first, second, i) {
            printf "  store volatile i64 %%out, %d, align 8\n", first
            printf "  store volatile i64 %%out, %d, align 8\n", second
            for (i = 2; i < count; ++i)
                print "  store volatile i64 %out, 1, align 8"
        }

        function forward(name, first) {
            printf "func @%s(%%out: ptr, %%flag: i32, %%value: i64) -> i32 {\n", name
            print "entry:\n  cbr i32 %flag, near, far\nnear:"
            stores(338, first, 1)
            print "  call void @observe_far(%value)\n  ret 42\nfar:\n  ret -7\n}"
        }

        function backward(name, second) {
            printf "func @%s(%%out: ptr, %%flag: i32, %%value: i64) -> i32 {\n", name
            print "entry:\n  br body\nfar:\n  ret -7\nbody:"
            stores(339, 4097, second)
            print "  cbr i32 %flag, near, far\nnear:\n  call void @observe_far(%value)\n  ret 42\n}"
        }

        BEGIN {
            print "ir 1\ntarget riscv64-linux-lp64\nextern @observe_far(%value: i64) -> void;"
            forward("rv_forward_limit", 4096)
            forward("rv_forward_retry", 4097)
            backward("rv_backward_limit", 1)
            backward("rv_backward_retry", 4096)
        }
    ' > "$tmp/limits.ir"
    "$ccx" --target="$target" --emit=obj -O1 "$tmp/limits.ir" -o "$tmp/limits.o"
    if [ -z "$objdump" ]; then
        return
    fi
    "$objdump" -dr --no-show-raw-insn "$tmp/limits.o" > "$tmp/limits.s"
    python3 - "$tmp/limits.s" <<'PYTHON'
import re
import sys

# Four-byte RV64IM instructions make +4092 and -4096 the last encodable distances.
# The two relaxed branches use a local conditional branch and a separate long-range jump.
expected = {
    "rv_forward_limit": (4092, None),
    "rv_forward_retry": (8, 4096),
    "rv_backward_limit": (-4096, None),
    "rv_backward_retry": (8, -4100),
}
names = []
branches = {}
jumps = {}
calls = {}
with open(sys.argv[1]) as stream:
    for line in stream:
        if symbol := re.search(r"<(rv_(?:forward|backward)_(?:limit|retry))>:\s*$", line):
            names.append(symbol[1])
        elif branch := re.match(r"\s*([0-9a-f]+):\s+beqz\s+\w+,\s+0x([0-9a-f]+)", line):
            branches[names[-1]] = tuple(int(item, 16) for item in branch.groups())
        elif jump := re.match(r"\s*([0-9a-f]+):\s+j\s+0x([0-9a-f]+)", line):
            jumps.setdefault(names[-1], {})[int(jump[1], 16)] = int(jump[2], 16)
        elif re.search(r"R_RISCV_CALL(?:_PLT)?\s+observe_far\b", line):
            calls[names[-1]] = calls.get(names[-1], 0) + 1

assert set(names) == set(expected), names
for name, (conditional, distant) in expected.items():
    address, destination = branches[name]
    assert destination - address == conditional, (name, branches[name])
    assert calls.get(name) == 1, (name, calls)
    if distant is not None:
        actual = jumps[name][destination] - address
        if distant > 0:
            assert actual >= distant, (name, actual)
        else:
            assert actual <= distant, (name, actual)
PYTHON
}

check_linux() {
    . tests/runner.sh
    clang=${CCX_TEST_CLANG:-$(command -v clang || true)}
    case "$target" in
        riscv64-linux-lp64)
            arch=riscv64
            backend=riscv64
            jump=j
            set -- -march=rv64im -mabi=lp64 -mno-relax -mcmodel=medany -DCCX_RV64_BRANCH_LIMITS
            ;;
        aarch64-linux-lp64)
            arch=aarch64
            backend=aarch64
            jump=b
            set --
            ;;
        x86-64-linux-lp64)
            arch=x86_64
            backend=x86-64
            jump='jmpq?'
            set --
            ;;
    esac
    if [ -z "$clang" ] || ! "$clang" --print-targets | grep -q "^[[:space:]]*$backend[[:space:]]"; then
        skip_check clang "no Clang for $arch fallthrough objects; set CCX_TEST_CLANG"
        return
    fi
    objdump=$(dirname "$clang")/llvm-objdump
    if [ ! -x "$objdump" ]; then
        objdump=$(command -v llvm-objdump || true)
    fi
    if [ -z "$objdump" ]; then
        skip_check clang "no llvm-objdump for $arch fallthrough encoding; set CCX_TEST_CLANG"
    fi
    runnable=1
    find_linux_runner "$arch" || runnable=0
    "$clang" --target="$arch-linux-gnu" -O2 -ffreestanding -fno-pic -fno-pie -fno-stack-protector \
        "$@" -c "$tmp/driver.c" -o "$tmp/driver.o"
    set --
    if [ "$arch" = riscv64 ]; then
        rv64_branch_limits
        set -- "$tmp/limits.o"
    elif [ "$arch" = x86_64 ]; then
        # A custom short JZ forces one branch to grow. The call displacement
        # must be a multiple of four, which requires the all-long layout
        # with the original copy encoding.
        sed -e '/^insn call /s/(s 32 0)/(s 32 2)/' \
            -e 's/^insn jz .*$/insn jz 0x74 size 2 (s 8 0) { 8 8 0 0; }/' \
            -e '/^opt\.register\.move /d' \
            "targets/$target.target" > "$tmp/aligned-call.target"
        "$ccx" --target-file="$tmp/aligned-call.target" --emit=bin -O1 tests/ir/branch_aligned_call.ir \
            -o "$tmp/aligned-call.bin"
    fi
    for opt in O0 O1; do
        "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/$opt.o"
        "$ccx" --target="$target" --emit=exe "$tmp/$opt.o" "$tmp/driver.o" "$@" -o "$tmp/run"
        if [ "$runnable" = 1 ]; then
            if [ -n "$linux_runner" ]; then
                "$linux_runner" "$tmp/run"
            else
                "$tmp/run"
            fi
        fi
        if [ -n "$objdump" ]; then
            "$objdump" -d --no-show-raw-insn --disassemble-symbols=adjacent_args,far_conditional,terminal_order,terminal_call \
                "$tmp/$opt.o" > "$tmp/$opt.s"
            awk -v jump="$jump" -v opt="$opt" -v target="$target" '
                /<adjacent_args>:/ { symbol = "adjacent"; found[symbol] = 1 }
                /<far_conditional>:/ { symbol = "conditional"; found[symbol] = 1 }
                /<terminal_order>:/ { symbol = "terminal"; found[symbol] = 1 }
                /<terminal_call>:/ { symbol = "call"; found[symbol] = 1 }
                symbol && $2 ~ ("^" jump "$") { ++jumps[symbol] }
                END {
                    if (!found["adjacent"] || !found["conditional"] || !found["terminal"] || !found["call"] ||
                        jumps["adjacent"] + 0 != (opt == "O0") ||
                        jumps["terminal"] + 0 != (opt == "O0" ? 2 : 0) ||
                        jumps["call"] + 0 != (opt == "O0" ? 2 : 1) ||
                        (opt == "O1" && jumps["conditional"])) {
                        printf "%s -%s unexpected jump counts (adjacent %d, conditional %d, terminal %d, call %d)\n", \
                            target, opt, jumps["adjacent"], jumps["conditional"], jumps["terminal"], jumps["call"] > "/dev/stderr"
                        exit 1
                    }
                }
            ' "$tmp/$opt.s"
        fi
    done
}

case "$target" in
    riscv64-linux-lp64|aarch64-linux-lp64|x86-64-linux-lp64)
        check_linux
        exit 0
        ;;
    aarch64-macos-lp64) ;;
    *) exit 2 ;;
esac

run_object() {
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$1" -o "$tmp/run"
    "$tmp/run"
    otool -tvV "$1" > "$2"
}

count_jumps() {
    actual=$(awk -v symbol="_$2:" '
        $1 == symbol { found = 1; next }
        found && $1 ~ /^_/ { exit }
        found && $2 == "b" { jumps++ }
        END { if (!found) exit 1; print jumps+0 }
    ' "$1")
    if [ "$actual" -ne "$3" ]; then
        printf 'expected %s unconditional jumps in %s, found %s\n' "$3" "$2" "$actual" >&2
        exit 1
    fi
}

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/$opt.o"
    run_object "$tmp/$opt.o" "$tmp/$opt.s"
done

count_jumps "$tmp/O0.s" adjacent_args 1
count_jumps "$tmp/O0.s" same_next 2
count_jumps "$tmp/O0.s" terminal_order 2
count_jumps "$tmp/O1.s" adjacent_args 0
count_jumps "$tmp/O1.s" true_next 1
count_jumps "$tmp/O1.s" false_next 1
count_jumps "$tmp/O1.s" terminal_order 0
count_jumps "$tmp/O1.s" terminal_call 1
count_jumps "$tmp/O1.s" same_next 1
count_jumps "$tmp/O1.s" nonadjacent 2
count_jumps "$tmp/O1.s" reenter 0
count_jumps "$tmp/O1.s" far_conditional 0
sed -n '/^_true_next:/,/^_false_next:/p' "$tmp/O1.s" | grep -Eq 'b\.lt[[:space:]]'
sed -n '/^_false_next:/,/^_same_next:/p' "$tmp/O1.s" | grep -Eq 'cbz[[:space:]]'
"$ccx" --target="$target" --emit=ir -O1 "$fixture" -o "$tmp/optimized.ir"
sed -n '/^func @reenter(/,/^}/p' "$tmp/optimized.ir" > "$tmp/entry.ir"
grep -Eq '^  cbr i32 .*, entry, done$' "$tmp/entry.ir"

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed '/^abi\.leaf\.registers /,$d' "targets/$target.target" > "$tmp/stack.target"
"$ccx" --target-file="$tmp/stack.target" --emit=obj -O1 "$fixture" -o "$tmp/stack.o"
run_object "$tmp/stack.o" "$tmp/stack.s"
count_jumps "$tmp/stack.s" adjacent_args 0
count_jumps "$tmp/stack.s" true_next 2
count_jumps "$tmp/stack.s" false_next 1
count_jumps "$tmp/stack.s" terminal_order 0
count_jumps "$tmp/stack.s" same_next 1

# Restrict CBZ to a signed seven-bit byte displacement. The near block exceeds
# that range, while the local skip over the edge copies and jump still fits.
sed '/^insn cbz /s/(u 5 0, s 21 2) { 0 5 0 0; 5 19 1 2; }/(u 5 0, s 7 2) { 0 5 0 0; 5 5 1 2; }/' \
    targets/aarch64-linux-lp64.target > "$tmp/aarch64-linux-lp64.target"
"$ccx" --target-file="$tmp/stack.target" --emit=obj -O1 "$fixture" -o "$tmp/short.o"
run_object "$tmp/short.o" "$tmp/short.s"
count_jumps "$tmp/short.s" far_conditional 2
count_jumps "$tmp/short.s" terminal_order 1
