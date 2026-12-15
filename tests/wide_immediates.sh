#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=aarch64-macos-lp64
fixture=tests/ir/wide_immediates.ir

cat > "$tmp/driver.c" <<'SOURCE'
#include <assert.h>
#include <stdint.h>

extern uint64_t literal_zero(void), literal_word(void), literal_top(void);
extern uint64_t literal_sparse(void), literal_all_ones(void), literal_inverted(void);
extern uint64_t literal_tie(void), literal_full(void);
extern int32_t literal_i32(void);

int main(void)
{
    assert(literal_zero() == 0);
    assert(literal_word() == 0xFFFF);
    assert(literal_top() == UINT64_C(0x8000000000000000));
    assert(literal_sparse() == UINT64_C(0x0012000000000340));
    assert(literal_all_ones() == UINT64_MAX);
    assert(literal_inverted() == UINT64_C(0xFFFF0000FFFF1234));
    assert(literal_tie() == UINT64_C(0xFFFF0000ABCD1234));
    assert(literal_full() == UINT64_C(0x9E3779B185EBCA87));
    assert(literal_i32() == INT32_MIN);
}
SOURCE

cat > "$tmp/expected.s" <<'SOURCE'
.text
    movz x0, #0
    ret
    movz x0, #65535
    ret
    movz x0, #32768, lsl #48
    ret
    movz x0, #0x340
    movk x0, #0x12, lsl #48
    ret
    movn x0, #0
    ret
    movn x0, #0xEDCB
    movk x0, #0, lsl #32
    ret
    movz x0, #0x1234
    movk x0, #0xABCD, lsl #16
    movk x0, #0xFFFF, lsl #48
    ret
    movz x0, #0xCA87
    movk x0, #0x85EB, lsl #16
    movk x0, #0x79B1, lsl #32
    movk x0, #0x9E37, lsl #48
    ret
    movn x0, #0xFFFF
    movk x0, #0x8000, lsl #16
    ret
SOURCE

run_object() {
    ${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 "$tmp/driver.c" "$1" -o "$tmp/run"
    "$tmp/run"
}

for opt in O0 O1; do
    "$ccx" --target="$target" --emit=obj "-$opt" "$fixture" -o "$tmp/$opt.o"
    run_object "$tmp/$opt.o"
done

${CC:-cc} -arch arm64 -mmacosx-version-min=11.0 -c "$tmp/expected.s" -o "$tmp/expected.o"
otool -s __TEXT __text "$tmp/O1.o" | sed '1d' > "$tmp/actual.bytes"
otool -s __TEXT __text "$tmp/expected.o" | sed '1d' > "$tmp/expected.bytes"
cmp "$tmp/expected.bytes" "$tmp/actual.bytes"

cp targets/aarch64-linux-lp64.target targets/libsystem.imports "$tmp/"
sed '/^opt\.move\.wide /,/^}$/d' "targets/$target.target" > "$tmp/legacy.target"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O0 "$fixture" -o "$tmp/legacy-O0.o"
cmp "$tmp/O0.o" "$tmp/legacy-O0.o"
"$ccx" --target-file="$tmp/legacy.target" --emit=obj -O1 "$fixture" -o "$tmp/legacy-O1.o"
run_object "$tmp/legacy-O1.o"

# Wide move rules can be enabled without an allocation declaration.
sed '/^abi\.leaf\.registers /,$d' "targets/$target.target" > "$tmp/plain.target"
sed -n '/^opt\.move\.wide /,/^}$/p' "targets/$target.target" > "$tmp/wide.rules"
cat "$tmp/plain.target" "$tmp/wide.rules" > "$tmp/wide-only.target"
"$ccx" --target-file="$tmp/plain.target" --emit=obj -O0 "$fixture" -o "$tmp/plain-O0.o"
"$ccx" --target-file="$tmp/wide-only.target" --emit=obj -O0 "$fixture" -o "$tmp/wide-only-O0.o"
cmp "$tmp/plain-O0.o" "$tmp/wide-only-O0.o"
"$ccx" --target-file="$tmp/wide-only.target" --emit=obj -O1 "$fixture" -o "$tmp/wide-only-O1.o"
run_object "$tmp/wide-only-O1.o"
otool -s __TEXT __text "$tmp/wide-only-O1.o" | sed '1d' > "$tmp/wide-only.bytes"
cmp "$tmp/expected.bytes" "$tmp/wide-only.bytes"

# Only base rules are inherited. The source and the importing target can
# each declare the same optional wide rules independently.
awk '/^insn / { emit = 1 } /^rule / { exit } emit' targets/aarch64-linux-lp64.target > "$tmp/shared.insns"
awk '/^abi\.leaf\.registers / { exit } /^rule / { emit = 1 } emit' \
    targets/aarch64-linux-lp64.target > "$tmp/shared.rules"
awk -v insns="$tmp/shared.insns" -v rules="$tmp/shared.rules" '
    /^target / { $2 = "wide-base" }
    /^rules.from / {
        while ((getline line < insns) > 0) print line
        close(insns)
        next
    }
    !core_rules && /^rule / {
        while ((getline line < rules) > 0) print line
        close(rules)
        core_rules = 1
    }
    /^opt\.move\.wide / {
        print "abi.leaf.registers 12 13;"
        print "abi.direct.instructions addi;"
    }
    { print }
' "$tmp/wide-only.target" > "$tmp/wide-base.target"
sed 's/^rules\.from aarch64-linux-lp64;/rules.from wide-base;/; /^insn br /d; /^rule import\./d' \
    "$tmp/wide-only.target" > "$tmp/wide-derived.target"
"$ccx" --target-file="$tmp/wide-derived.target" --emit=obj -O1 "$fixture" -o "$tmp/wide-derived.o"
run_object "$tmp/wide-derived.o"
otool -s __TEXT __text "$tmp/wide-derived.o" | sed '1d' > "$tmp/wide-derived.bytes"
cmp "$tmp/expected.bytes" "$tmp/wide-derived.bytes"

# Keep wide move in its normal order so the platform check rejects it.
sed '/^opt\.loop\.align /,/^}$/d' targets/aarch64-linux-lp64.target > "$tmp/unsupported.target"
cat "$tmp/wide.rules" >> "$tmp/unsupported.target"
if "$ccx" --target-file="$tmp/unsupported.target" --emit=obj -O1 "$fixture" -o "$tmp/unsupported.o" 2>"$tmp/error"; then
    exit 1
fi
grep -Fq 'optional optimization rules require AArch64 Darwin' "$tmp/error"

sed '/^  insn movk\.wide /s/u 2 0/u 1 0/; /^  insn movk\.wide /s/21 2 2 0/21 1 2 0/' \
    "targets/$target.target" > "$tmp/invalid.target"
if "$ccx" --target-file="$tmp/invalid.target" --emit=obj -O1 "$fixture" -o "$tmp/invalid.o" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'invalid wide immediate rule.*const.wide.insert' "$tmp/error"

cat > "$tmp/main.ccx" <<'SOURCE'
module tests.wide_immediates;

int main(void)
{
    volatile unsigned long long value = 0x9E3779B185EBCA87ULL;
    return value == 0x9E3779B185EBCA87ULL ? 0 : 1;
}
SOURCE
cat > "$tmp/main.build" <<MANIFEST
target targets/$target.target
module tests.wide_immediates $tmp/main.ccx
entry tests.wide_immediates
MANIFEST
"$ccx" build "$tmp/main.build" -O1 --cache-dir="$tmp/cache" -o "$tmp/cold"
"$ccx" build "$tmp/main.build" -O1 --cache-dir="$tmp/cache" --stats="$tmp/warm.stats" -o "$tmp/warm"
grep -Fxq 'reused 1' "$tmp/warm.stats"
cmp "$tmp/cold" "$tmp/warm"
"$ccx" build "$tmp/main.build" --target-file="$tmp/legacy.target" -O1 \
    --cache-dir="$tmp/cache" --stats="$tmp/legacy.stats" -o "$tmp/legacy"
grep -Fxq 'reused 0' "$tmp/legacy.stats"
"$tmp/cold"
"$tmp/legacy"
"$ccx" --target="$target" --emit=obj -O1 "$tmp/main.ccx" -o "$tmp/main.o"
"$ccx" --target-file="$tmp/legacy.target" --emit=exe "$tmp/main.o" -o "$tmp/legacy-link"
"$tmp/legacy-link"

for opt in O0 O1; do
    "$ccx" build "$tmp/main.build" --target-file="$tmp/plain.target" "-$opt" \
        --cache-dir="$tmp/independent-cache" -o "$tmp/plain-$opt"
    "$ccx" build "$tmp/main.build" --target-file="$tmp/wide-only.target" "-$opt" \
        --cache-dir="$tmp/independent-cache" --stats="$tmp/wide-only.stats" -o "$tmp/wide-only-$opt"
    "$ccx" build "$tmp/main.build" --target-file="$tmp/wide-only.target" "-$opt" \
        --cache-dir="$tmp/independent-cache" --stats="$tmp/wide-only-warm.stats" -o "$tmp/wide-warm"
    if [ "$opt" = O0 ]; then
        grep -Fxq 'reused 1' "$tmp/wide-only.stats"
    else
        grep -Fxq 'reused 0' "$tmp/wide-only.stats"
    fi
    grep -Fxq 'reused 1' "$tmp/wide-only-warm.stats"
    cmp "$tmp/wide-only-$opt" "$tmp/wide-warm"
    "$tmp/plain-$opt"
    "$tmp/wide-only-$opt"
done
cmp "$tmp/plain-O0" "$tmp/wide-only-O0"
if cmp -s "$tmp/plain-O1" "$tmp/wide-only-O1"; then
    exit 1
fi

"$ccx" --target-file="$tmp/wide-only.target" --emit=obj -O1 "$tmp/main.ccx" -o "$tmp/wide-only-main.o"
"$ccx" --target-file="$tmp/plain.target" --emit=exe "$tmp/wide-only-main.o" -o "$tmp/from-wide-only"
"$tmp/from-wide-only"

# Grow both source tables to 128 entries, then grow them again in the importer.
mkdir "$tmp/expanded"
cp targets/libsystem.imports "$tmp/expanded/"
awk '
    /^rule add\.wrap\.i64\.imm / { next }
    /^abi\.leaf\.registers / { exit }
    /^insn / { ++instructions }
    /^rule / {
        if (!rules)
            for (; instructions < 128; ++instructions)
                print "insn pad.shared." instructions " 0xd503201f () { }"
        ++rules
    }
    { print }
    END {
        for (; rules < 128; ++rules)
            print "rule pad.shared." rules " pad.shared.127 ();"
    }
' targets/aarch64-linux-lp64.target > "$tmp/expanded/aarch64-linux-lp64.target"
awk '
    /^rule import\.stub / {
        print "insn addi.wide 0x91000000 (u 5 0, u 5 0, u 12 0) { 0 5 0 0; 5 5 1 0; 10 12 2 0; }"
    }
    /^abi\.leaf\.registers / { print "rule add.wrap.i64.imm addi.wide ($0, $1, $2);" }
    /^abi\.direct\.instructions / { sub(/ addi /, " addi.wide ") }
    { print }
' "targets/$target.target" > "$tmp/expanded/$target.target"
cat > "$tmp/direct.ir" <<'SOURCE'
ir 1
target aarch64-macos-lp64
func @direct_add(%value: i64) -> i64 {
entry:
  %result = add.wrap.i64 %value, 9
  ret %result
}
SOURCE
"$ccx" --target="$target" --emit=bin -O1 "$tmp/direct.ir" -o "$tmp/direct.bin"
"$ccx" --target-file="$tmp/expanded/$target.target" --emit=bin -O1 "$tmp/direct.ir" -o "$tmp/expanded.bin"
cmp "$tmp/direct.bin" "$tmp/expanded.bin"
"$ccx" --target-file="$tmp/expanded/$target.target" --emit=obj -O1 "$fixture" -o "$tmp/expanded-literal.o"
run_object "$tmp/expanded-literal.o"
otool -s __TEXT __text "$tmp/expanded-literal.o" | sed '1d' > "$tmp/expanded.bytes"
cmp "$tmp/expected.bytes" "$tmp/expanded.bytes"

sed '/^abi\.direct\.instructions /s/ addi\.wide / /' "$tmp/expanded/$target.target" > "$tmp/expanded/indirect.target"
"$ccx" --target-file="$tmp/expanded/indirect.target" --emit=bin -O1 "$tmp/direct.ir" -o "$tmp/expanded-indirect.bin"
if cmp -s "$tmp/expanded.bin" "$tmp/expanded-indirect.bin"; then exit 1; fi
"$ccx" build "$tmp/main.build" --target-file="$tmp/expanded/$target.target" -O1 \
    --cache-dir="$tmp/expanded-cache" -o "$tmp/expanded-main"
"$ccx" build "$tmp/main.build" --target-file="$tmp/expanded/indirect.target" -O1 \
    --cache-dir="$tmp/expanded-cache" --stats="$tmp/indirect.stats" -o "$tmp/indirect-main"
grep -Fxq 'reused 0' "$tmp/indirect.stats"
"$tmp/expanded-main"
"$tmp/indirect-main"

# Changing only the rule source's direct instruction list must not affect its importer.
sed '/^opt\.move\.wide /i\
abi.leaf.registers 12 13;
' "$tmp/wide-derived.target" > "$tmp/derived-alloc.target"
"$ccx" --target-file="$tmp/derived-alloc.target" --emit=obj -O1 "$tmp/direct.ir" -o "$tmp/derived-alloc.o"
sed '/^abi\.direct\.instructions /d' "$tmp/wide-base.target" > "$tmp/wide-base-indirect.target"
mv "$tmp/wide-base-indirect.target" "$tmp/wide-base.target"
"$ccx" --target-file="$tmp/derived-alloc.target" --emit=obj -O1 "$tmp/direct.ir" -o "$tmp/derived-alloc-indirect.o"
cmp "$tmp/derived-alloc.o" "$tmp/derived-alloc-indirect.o"

sed '/^abi\.leaf\.registers /i\
rule pad.shared.127 pad.shared.127 ();
' "$tmp/expanded/$target.target" > "$tmp/expanded/duplicate.target"
if "$ccx" --target-file="$tmp/expanded/duplicate.target" --emit=bin -O1 "$tmp/direct.ir" -o "$tmp/duplicate.bin" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'duplicate target rule.*pad.shared.127' "$tmp/error"
