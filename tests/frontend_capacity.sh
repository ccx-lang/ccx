#!/bin/sh
set -eu

ccx=$1
target=$2
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

write_provider()
{
    awk -v records="$1" -v enums="$2" 'BEGIN {
        print "module capacity.provider;"
        for (i = 1; i <= records; ++i) {
            # Restoring the eighth record reads its nested ninth record before the last field.
            if (i == 8 && records > 8) {
                print "export struct R8 { int head; struct { long value; } inner; short tail; };"
                ++i
            } else {
                printf "export struct R%d { int value; };\n", i
            }
        }
        for (i = 1; i <= enums; ++i)
            printf "export enum E%d { V%d = %d };\n", i, i, i
    }' > "$tmp/provider.ccx"
}

reject()
{
    diagnostic=$1
    shift
    status=0
    "$ccx" "$@" -o "$tmp/rejected" > "$tmp/out" 2> "$tmp/diagnostic" || status=$?
    if [ "$status" -ne 1 ] || ! grep -Fq "$diagnostic" "$tmp/diagnostic"; then
        cat "$tmp/diagnostic" >&2
        printf 'expected rejection with %s\n' "$diagnostic" >&2
        exit 1
    fi
    test ! -e "$tmp/rejected"
}

for count in 192 193 256; do
    write_provider "$count" "$count"
    "$ccx" --target="$target" --emit=ir "$tmp/provider.ccx" -o "$tmp/accepted.ir"
done
write_provider 257 0
"$ccx" --target="$target" --emit=ir "$tmp/provider.ccx" -o "$tmp/accepted.ir"
write_provider 385 0
reject 'too many structure types: ccx.module.capacity.provider.R385' --target="$target" --emit=ir "$tmp/provider.ccx"
write_provider 0 257
reject 'duplicate enum or too many enum types: ccx.module.capacity.provider.E257' --target="$target" --emit=ir "$tmp/provider.ccx"

write_provider 384 256
cat >> "$tmp/provider.ccx" <<'SOURCE'
export int read_last(const struct R384 *value, enum E256 tag) {
    return value->value + tag - 256;
}
SOURCE
cat > "$tmp/entry.ccx" <<'SOURCE'
module capacity.entry;
import capacity.provider as p;
export int read_cached(const struct p::R384 *value, enum p::E256 tag) {
    return p::read_last(value, tag);
}
int main(void) {
    struct p::R384 value = {42};
    struct p::R8 nested = {3, {10}, 7};
    enum p::E256 tag = p::V256;
    enum p::E1 first = p::V1;
    if (first != 1 || nested.head != 3 || nested.inner.value != 10 || nested.tail != 7)
        return 1;
    return tag == 256 && read_cached(&value, tag) == 42 ? 42 : 1;
}
SOURCE
cat > "$tmp/capacity.build" <<MANIFEST
target targets/$target.target
module capacity.provider $tmp/provider.ccx
module capacity.entry $tmp/entry.ccx
entry capacity.entry
MANIFEST
"$ccx" build "$tmp/capacity.build" --cache-dir="$tmp/cache" --stats="$tmp/cold.stats" -o "$tmp/cold"
"$ccx" build "$tmp/capacity.build" --cache-dir="$tmp/cache" --stats="$tmp/warm.stats" -o "$tmp/warm"
grep -Fxq 'reused 2' "$tmp/warm.stats"
cmp "$tmp/cold" "$tmp/warm"
for report in "$tmp/cold.stats" "$tmp/warm.stats"; do
    grep -Fxq 'capacity records 384 384' "$report"
    grep -Fxq 'capacity enums 256 256' "$report"
    awk '$1 == "capacity" {
        if ($3 < 0 || $3 > $4 || ++seen[$2] != 1)
            exit 1
    }
    END {
        if (!seen["records"] || !seen["enums"] || !seen["types"] ||
            !seen["prototypes"] || !seen["functions"] || !seen["globals"])
            exit 1
    }' "$report"
done
# Force the consumer to resolve both high-numbered types from the cached provider.
sed 's/read_cached(&value, tag) == 42/read_cached(\&value, tag) + 1 == 43/' \
    "$tmp/entry.ccx" > "$tmp/entry-edited.ccx"
mv "$tmp/entry-edited.ccx" "$tmp/entry.ccx"
"$ccx" build "$tmp/capacity.build" --cache-dir="$tmp/cache" --stats="$tmp/mixed.stats" -o "$tmp/mixed"
grep -Fxq 'module capacity.provider reused' "$tmp/mixed.stats"
grep -Fxq 'module capacity.entry generated' "$tmp/mixed.stats"
"$ccx" build "$tmp/capacity.build" -o "$tmp/clean"
cmp "$tmp/clean" "$tmp/mixed"

# This root is parsed first. The provider's independent cache key remains valid.
cp "$tmp/capacity.build" "$tmp/overflow.build"
printf 'module capacity.a_prefix %s\nlink capacity.a_prefix\n' "$tmp/prefix.ccx" >> "$tmp/overflow.build"
printf 'module capacity.a_prefix;\nexport struct R { int value; };\n' > "$tmp/prefix.ccx"
reject 'too many structure types: ccx.module.capacity.provider.R384' \
    build "$tmp/overflow.build" --cache-dir="$tmp/record-overflow-cache"
reject "$tmp/provider.ccx:1:1: too many structure types: ccx.module.capacity.provider.R384" \
    build "$tmp/overflow.build" --cache-dir="$tmp/cache"
printf 'module capacity.a_prefix;\nexport enum E { V };\n' > "$tmp/prefix.ccx"
reject "$tmp/provider.ccx:1:1: too many enum types: ccx.module.capacity.provider.E256" \
    build "$tmp/overflow.build" --cache-dir="$tmp/cache"

# Distinct extents fill the shared type table across modules. Export void so the cache restores
# both scalar types that the cold build interns along with the 2046 array types.
printf 'target targets/%s.target\n' "$target" > "$tmp/types.build"
for batch in 0 1 2 3 4; do
    unit=capacity.types_$batch
    source="$tmp/types-$batch.ccx"
    awk -v unit="$unit" -v batch="$batch" 'BEGIN {
        print "module " unit ";"
        for (i = batch * 500 + 1; i <= (batch + 1) * 500 && i <= 2046; ++i)
            printf "export typedef int Array%d[%d];\n", i, i
    }' > "$source"
    printf 'module %s %s\n' "$unit" "$source" >> "$tmp/types.build"
    if [ "$batch" -lt 4 ]; then
        printf 'link %s\n' "$unit" >> "$tmp/types.build"
    else
        printf 'export typedef void Unit;\nint main(void) { return 42; }\n' >> "$source"
        printf 'entry %s\n' "$unit" >> "$tmp/types.build"
    fi
done
for pass in cold warm; do
    "$ccx" build "$tmp/types.build" --cache-dir="$tmp/type-cache" \
        --stats="$tmp/types-$pass.stats" -o "$tmp/types-$pass"
    grep -Fxq 'capacity types 2048 2048' "$tmp/types-$pass.stats"
done
grep -Fxq 'analyzed 5' "$tmp/types-cold.stats"
grep -Fxq 'analyzed 0' "$tmp/types-warm.stats"
cmp "$tmp/types-cold" "$tmp/types-warm"

cp "$tmp/types.build" "$tmp/type-overflow.build"
printf 'module capacity.a_prefix %s\nlink capacity.a_prefix\n' "$tmp/prefix.ccx" >> "$tmp/type-overflow.build"
printf 'module capacity.a_prefix;\nexport typedef int Extra[4096];\n' > "$tmp/prefix.ccx"
reject 'too many C types' build "$tmp/type-overflow.build" --cache-dir="$tmp/type-overflow-cache"
reject "$tmp/types-4.ccx:2:1: too many C types" \
    build "$tmp/type-overflow.build" --cache-dir="$tmp/type-cache"

awk 'BEGIN {
    print "module capacity.functions;"
    print "static int pad0(void) { return 0; }"
    for (i = 1; i < 1500; ++i)
        printf "static int pad%d(void) { return pad%d(); }\n", i, i - 1
    print "export extern \"C\" int late(int n) { return n + 6 + (n < 0 ? pad1499() : 0); }"
    print "static int (*volatile selected)(int) = late;"
    print "export int indirect(int n) { return selected(n); }"
}' > "$tmp/functions.ccx"
cat > "$tmp/caller.ccx" <<'SOURCE'
module capacity.caller;
import capacity.functions as f;
int main(void) { return f::late(14) + f::indirect(16); }
SOURCE
cat > "$tmp/functions.build" <<MANIFEST
target targets/$target.target
module capacity.functions $tmp/functions.ccx
module capacity.caller $tmp/caller.ccx
entry capacity.caller
MANIFEST
"$ccx" build "$tmp/functions.build" -O1 --cache-dir="$tmp/cache" -o "$tmp/functions-cold"
"$ccx" build "$tmp/functions.build" -O1 --cache-dir="$tmp/cache" --stats="$tmp/functions.stats" -o "$tmp/functions-warm"
grep -Fxq 'reused 2' "$tmp/functions.stats"
cmp "$tmp/functions-cold" "$tmp/functions-warm"

# The first heap subscript adds the 33rd function while parsing the call's arguments.
cat > "$tmp/growing-call.ccx" <<'SOURCE'
module capacity.growth;
static int combine(int left, int right) { return left * 5 + right; }
static heap int[] make_values(void) {
    heap int values[1] = {8};
    return values;
}
SOURCE
awk 'BEGIN { for (i = 0; i < 26; ++i) printf "extern \"C\" int pad%d(void);\n", i }' >> "$tmp/growing-call.ccx"
cat >> "$tmp/growing-call.ccx" <<'SOURCE'
int main(void) {
    heap int values[] = make_values();
    return combine(values[0], 2);
}
SOURCE
"$ccx" --target="$target" --emit=ir "$tmp/growing-call.ccx" -o "$tmp/growing-call.ir"
test "$(awk '/^(local )?(func|extern) @/ {
    if ($0 ~ /^extern @__ccx_heap_at\(/) { print count; exit }
    ++count
}' "$tmp/growing-call.ir")" -eq 32
grep -Eq 'call i32 @ccx\.module\.capacity\.growth\.combine\(%v[0-9]+, 2\)' "$tmp/growing-call.ir"

# The first indirect argument introduces the 17th callable type.
cat > "$tmp/growing-prototype.ccx" <<'SOURCE'
module capacity.prototypes;
typedef int (*Combine)(int left, int right);
static int combine(int left, int right) { return left * 5 + right; }
SOURCE
awk 'BEGIN {
    ptr = ""
    for (i = 1; i <= 15; ++i) {
        ptr = ptr "*"
        printf "typedef int (*Pad%d)(int %s value);\n", i, ptr
    }
}' >> "$tmp/growing-prototype.ccx"
cat >> "$tmp/growing-prototype.ccx" <<'SOURCE'
static Combine volatile selected = combine;
int main(void) {
    return selected(((int (*)(long))nullptr == nullptr) ? 8 : 0, 2);
}
SOURCE
"$ccx" --target="$target" --emit=exe "$tmp/growing-prototype.ccx" -o "$tmp/growing-prototype"

if [ "${3:-}" = --run ]; then
    shift 3
    for executable in "$tmp/mixed" "$tmp/types-warm" "$tmp/functions-warm" "$tmp/growing-prototype"; do
        status=0
        "$@" "$executable" || status=$?
        test "$status" -eq 42
    done
fi
