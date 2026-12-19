#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=${2:-aarch64-macos-lp64}
fixture=tests/ir/compare_branches.ir

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>
#include <stdint.h>

extern uint64_t unsigned_words(uint32_t, uint32_t, uint64_t, uint64_t);
extern int signed_words(int32_t, int32_t);
extern int signed_longs(int64_t, int64_t);
extern int unsigned_longs(uint64_t, uint64_t);
extern int equal_pointers(const void *, const void *);
extern int unequal_longs(uint64_t, uint64_t);
extern int used_on_edge(uint64_t, uint64_t);
extern int used_in_successor(int64_t, int64_t, uint64_t);
extern int separated_by_call(uint64_t, uint64_t);
extern uint64_t loop_true(uint64_t *, uint64_t, uint64_t, uint64_t);
extern uint64_t loop_false(uint64_t *, int, uint64_t);
extern uint64_t loop_side_entry(uint64_t *, int, uint64_t);
extern void loop_with_call(uint64_t);

static int observations;

void observe(int value)
{
    observations = 2 * observations + value;
}

int main(void)
{
    const uint64_t a = UINT64_C(0xFEDCBA9876543210), b = UINT64_C(0x119876543210FEDC);
    const int32_t words[] = {INT32_MIN, INT32_MAX, -1, 0, 1};
    const int64_t longs[] = {INT64_MIN, INT64_MAX, -1, 0, 1};
    for (unsigned i = 0; i < 5; ++i) {
        for (unsigned j = 0; j < 5; ++j) {
            assert(unsigned_words((uint32_t)words[i], (uint32_t)words[j], a, b) ==
                   ((uint32_t)words[i] < (uint32_t)words[j] ? a - b : b - a));
            assert(signed_words(words[i], words[j]) == (words[i] < words[j] ? 42 : -7));
            assert(signed_longs(longs[i], longs[j]) == (longs[i] >= longs[j] ? 42 : -7));
            assert(unsigned_longs((uint64_t)longs[i], (uint64_t)longs[j]) ==
                   ((uint64_t)longs[i] >= (uint64_t)longs[j] ? 42 : -7));
            assert(unequal_longs((uint64_t)longs[i], (uint64_t)longs[j]) == (i != j ? 42 : -7));
        }
    }
    assert(equal_pointers(&a, &a) == 42 && equal_pointers(&a, &b) == -7);
    assert(equal_pointers(0, 0) == 42 && equal_pointers(0, &b) == -7);
    assert(used_on_edge(a, b) == -7 && used_on_edge(b, a) == 43 && used_on_edge(a, a) == -7);
    assert(used_in_successor(-1, 1, 0) == 1 && observations == 0);
    assert(used_in_successor(41, -1, 42) == 0 && observations == 1);
    assert(used_in_successor(41, -1, 40) == 42 && observations == 3);
    assert(separated_by_call(b, a) == 42 && observations == 23);
    assert(separated_by_call(a, b) == -7 && observations == 63);
    for (unsigned n = 0; n <= 5; ++n) {
        uint64_t out[] = {0, 77};
        assert(loop_true(out, n, a, b) == (n % 2 ? b : a));
        assert(out[0] == n && out[1] == (n ? (n % 2 ? a : b) : 77));
        assert(loop_false(out, 0, n) == 20 + n && out[0] == 20 + n);
        assert(loop_false(out, 1, n) == 81 && out[0] == 20 + n);
    }
    uint64_t out = 0;
    assert(loop_side_entry(&out, 0, 0) == 30 && out == 30);
    assert(loop_side_entry(&out, 0, 2) == 91 && out == 91);
    assert(loop_side_entry(&out, 1, 0) == 91 && out == 91);
    loop_with_call(0);
    assert(observations == 63);
    loop_with_call(2);
    assert(observations == 303);
    return 0;
}
SOURCE

if [ "$target" = aarch64-linux-lp64 ]; then
    . tests/runner.sh
    find_linux_runner aarch64 || exit 0
    clang=${CCX_TEST_CLANG:-$(command -v clang || true)}
    if [ -z "$clang" ]; then
        skip_check clang "no Clang for AArch64 ELF compare branch tests"
        exit 0
    fi
    objdump=${CCX_LLVM_OBJDUMP:-$(dirname "$clang")/llvm-objdump}
    if [ ! -x "$objdump" ]; then objdump=$(command -v llvm-objdump || true); fi
    if [ -z "$objdump" ]; then
        skip_check clang "no llvm-objdump for AArch64 ELF compare branch tests"
        exit 0
    fi
    sed 's/^target .*/target aarch64-linux-lp64/' "$fixture" > "$tmp/branches.ir"
    fixture=$tmp/branches.ir
    sed 's/^#include <assert.h>$/#define assert(test) ((test) ? (void)0 : __builtin_trap())/' \
        "$tmp/driver.c" > "$tmp/elf-driver.c"
    "$clang" --target=aarch64-linux-gnu -O2 -ffreestanding -fno-pic -fno-stack-protector \
        -c "$tmp/elf-driver.c" -o "$tmp/driver.o"
    cp "targets/$target.target.reloc" "$tmp/legacy.target.reloc"

    run_program() { ${linux_runner:+"$linux_runner"} "$@"; }
    run_object() {
        "$ccx" --target="$target" --emit=exe "$tmp/driver.o" "$1" -o "$tmp/run"
        run_program "$tmp/run"
    }
    disassemble() { "$objdump" -d --no-show-raw-insn "$1"; }
else
    run_program() { "$@"; }
    run_object() {
        ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$1" -o "$tmp/run"
        run_program "$tmp/run"
    }
    disassemble() { otool -tvV "$1"; }
    cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
fi

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/$opt.o"
    run_object "$tmp/$opt.o"
done

disassemble "$tmp/O1.o" > "$tmp/direct.s"
sed -nE '/(_unsigned_words:|<unsigned_words>:)/,/(_used_on_edge:|<used_on_edge>:)/p' "$tmp/direct.s" > "$tmp/fused.s"
for condition in hs ge lt lo ne eq; do
    grep -Eq "b\.$condition[[:space:]]" "$tmp/fused.s"
done
awk '$2 ~ /^b\./ && previous != "cmp" { exit 1 } { previous = $2 }' "$tmp/fused.s"
if grep -Eq '(cset|cbz)[[:space:]]' "$tmp/fused.s"; then exit 1; fi
sed -nE '/(_used_on_edge:|<used_on_edge>:)/,$p' "$tmp/direct.s" > "$tmp/shared.s"
test "$(grep -Ec 'cset[[:space:]]' "$tmp/shared.s")" -ge 3
disassemble "$tmp/O0.o" | grep -Eq 'cset[[:space:]]'

python3 - "$tmp/direct.s" <<'PYTHON'
import re
import sys

loops = {name: [] for name in ("loop_true", "loop_false", "loop_side_entry", "loop_with_call")}
symbol = None
for line in open(sys.argv[1]):
    label = re.fullmatch(r"(?:[0-9a-f]+ <([^>]+)>|_([a-z_]+)):\s*", line)
    if label:
        symbol = label[1] or label[2]
        continue
    if symbol not in loops:
        continue
    transfer = re.match(r"\s*([0-9a-f]+):?\s+(b(?:\.[a-z]+)?|cbn?z)\s+(?:[xw]\d+,\s*)?0x([0-9a-f]+)\b", line)
    if transfer:
        address, mnemonic, destination = transfer.groups()
        loops[symbol].append((int(address, 16), mnemonic, int(destination, 16)))

for name in ("loop_true", "loop_false"):
    branches = loops[name]
    conditions = [branch for branch in branches if branch[1] in ("b.ne", "cbnz") and branch[2] < branch[0]]
    assert len(conditions) == 1, (name, branches)
    condition, _, body = conditions[0]
    assert body < condition, (name, branches)
    assert any(address < body < head <= condition
               for address, mnemonic, head in branches if mnemonic == "b"), (name, branches)
    assert all(address < destination
               for address, mnemonic, destination in branches if mnemonic == "b"), (name, branches)

for name in ("loop_side_entry", "loop_with_call"):
    branches = loops[name]
    conditions = [branch for branch in branches if branch[1] in ("b.eq", "cbz") and
                  any(head <= branch[0] < address for address, mnemonic, head in branches if mnemonic == "b")]
    assert len(conditions) == 1, (name, branches)
    condition, _, exit_block = conditions[0]
    assert condition < exit_block, (name, branches)
    assert any(head <= condition < address
               for address, mnemonic, head in branches if mnemonic == "b"), (name, branches)
PYTHON

sed -E '/^opt\.compare\.(branch|zero) /,/^}$/d' "targets/$target.target" > "$tmp/legacy.target"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O0 "$fixture" -o "$tmp/legacy-O0.o"
cmp "$tmp/O0.o" "$tmp/legacy-O0.o"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O1 "$fixture" -o "$tmp/legacy-O1.o"
run_object "$tmp/legacy-O1.o"
disassemble "$tmp/legacy-O1.o" | grep -Eq 'cset[[:space:]]'

cat > "$tmp/main.ccx" <<'SOURCE'
module tests.compare_branches;

int main(int argc, char **argv)
{
    if (argc != 2)
        return 1;
    return 0;
}
SOURCE
cat > "$tmp/main.build" <<MANIFEST
target targets/$target.target
module tests.compare_branches $tmp/main.ccx
entry tests.compare_branches
MANIFEST
"$ccx" build "$tmp/main.build" -O1 --cache-dir="$tmp/cache" -o "$tmp/cold"
"$ccx" build "$tmp/main.build" -O1 --cache-dir="$tmp/cache" --stats="$tmp/warm.stats" -o "$tmp/warm"
grep -Fxq 'reused 1' "$tmp/warm.stats"
cmp "$tmp/cold" "$tmp/warm"
"$ccx" build "$tmp/main.build" --target-file="$tmp/legacy.target" -O1 \
    --cache-dir="$tmp/cache" --stats="$tmp/legacy.stats" -o "$tmp/legacy"
grep -Fxq 'reused 0' "$tmp/legacy.stats"
if cmp -s "$tmp/cold" "$tmp/legacy"; then exit 1; fi
run_program "$tmp/cold" argument
run_program "$tmp/legacy" argument

"$ccx" --target="$target" --emit=obj -O1 "$tmp/main.ccx" -o "$tmp/main.o"
"$ccx" --target-file="$tmp/legacy.target" --emit=exe "$tmp/main.o" -o "$tmp/legacy-link"
run_program "$tmp/legacy-link" argument

if [ "$target" = aarch64-linux-lp64 ]; then
    # Stack arguments and large literals put the far edge out of either short branch's range.
    for comparison in lt.s eq; do
        python3 - "$comparison" <<'PYTHON' > "$tmp/far.ir"
import sys

parameters = ", ".join(f"%a{i}: i64" for i in range(32))
arguments = ", ".join(["81985529216486895"] * 31 + ["1"])
print(f"""ir 1
target aarch64-linux-lp64
global @far_calls bss 8, 8;

func @far_branch(%value: i64) -> i32 {{
entry:
  %test = cmp {sys.argv[1]} i64 %value, 0
  cbr i32 %test, near, far
near:""")
for _ in range(2200):
    print(f"  call void @pad({arguments})")
print(f"""  ret 42
far:
  ret -7
}}

func @pad({parameters}) -> void {{
entry:
  %address = addr @far_calls
  %old = load i64 %address, align 8
  %next = add.wrap.i64 %old, %a31
  store i64 %address, %next, align 8
  ret
}}""")
PYTHON
        cat > "$tmp/far.c" <<'SOURCE'
#include <stdint.h>
extern int far_branch(int64_t value);
extern uint64_t far_calls;
int main(void)
{
    if (far_branch(1) != -7 || far_calls != 0)
        return 1;
    if (far_branch(NEAR_VALUE) != 42 || far_calls != 2200)
        return 2;
    return 0;
}
SOURCE
        "$ccx" --emit=obj -O1 "$tmp/far.ir" -o "$tmp/far.o"
        "$objdump" -d --no-show-raw-insn --stop-address=128 "$tmp/far.o" > "$tmp/far.s"
        python3 - "$tmp/far.s" "$comparison" <<'PYTHON'
import re
import sys
from pathlib import Path

assembly = Path(sys.argv[1]).read_text()
condition = r"b\.lt\s+" if sys.argv[2] == "lt.s" else r"cbz\s+x\d+,\s*"
pair = re.search(r"^\s*([0-9a-f]+):\s+" + condition + r"0x([0-9a-f]+)[^\n]*\n"
                 r"\s*([0-9a-f]+):\s+b\s+0x([0-9a-f]+)", assembly, re.M)
assert pair, assembly
conditional, near, jump, far = (int(value, 16) for value in pair.groups())
assert jump == conditional + 4 and near == jump + 4, assembly
assert far - conditional > 1048572, assembly
PYTHON
        near_value=-1
        if [ "$comparison" = eq ]; then near_value=0; fi
        "$clang" --target=aarch64-linux-gnu -O2 -ffreestanding -fno-pic -fno-stack-protector \
            -DNEAR_VALUE="$near_value" -c "$tmp/far.c" -o "$tmp/far-driver.o"
        "$ccx" --target="$target" --emit=exe "$tmp/far-driver.o" "$tmp/far.o" -o "$tmp/far"
        run_program "$tmp/far"
    done
fi
