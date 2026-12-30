#!/bin/sh
set -eu

ccx=$1
mode=${2:-native}
. tests/runner.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM
fixture="$work/aggregate_words.ccx"
cat > "$fixture" <<'CCX'
module tests.aggregate_words;

static void fill(void *object, unsigned size, unsigned char first, int varying)
{
    unsigned char *bytes = object;
    for (unsigned i = 0; i < size; ++i)
        bytes[i] = first + (varying ? i : 0);
}

static int matches(const void *object, unsigned size, unsigned char first, int varying)
{
    const unsigned char *bytes = object;
    for (unsigned i = 0; i < size; ++i)
        if (bytes[i] != (unsigned char)(first + (varying ? i : 0)))
            return 0;
    return 1;
}
CCX

variant()
{
    name=$1
    field=$2
    tail=$3
    alignment=$4
    size=$5
    cat >> "$fixture" <<CCX

struct Value_$name { $field first; unsigned char bytes[$tail]; };
struct Frame_$name { unsigned char before[$alignment]; struct Value_$name values[3]; unsigned char after[8]; };
static_assert(alignof(struct Value_$name) == $alignment);
static_assert(sizeof(struct Value_$name) == $size);
static_assert(offsetof(struct Frame_$name, values) == $alignment);
static_assert(offsetof(struct Frame_$name, after) == $alignment + 3 * $size);

extern "C" void copy_$name(struct Value_$name *to, const struct Value_$name *from)
{
    *to = *from;
}

extern "C" int clear_$name(void)
{
    struct Value_$name value = {};
    return matches(&value, sizeof value, 0, 0);
}

static int prefill_$name(struct Frame_$name *frame)
{
    fill(frame->values, sizeof frame->values, 0x93, 0);
    fill(frame->after, sizeof frame->after, 0xb7, 0);
    return 17;
}

static int check_$name(void)
{
    struct Frame_$name frame;
    fill(&frame, sizeof frame, 0x6d, 0);
    fill(&frame.values[0], sizeof frame.values[0], 21, 1);
    copy_$name(&frame.values[2], &frame.values[0]);
    copy_$name(&frame.values[2], &frame.values[2]);
    if (!matches(frame.before, sizeof frame.before, 0x6d, 0) ||
        !matches(&frame.values[0], sizeof frame.values[0], 21, 1) ||
        !matches(&frame.values[1], sizeof frame.values[1], 0x6d, 0) ||
        !matches(&frame.values[2], sizeof frame.values[2], 21, 1) ||
        !matches(frame.after, sizeof frame.after, 0x6d, 0))
        return 0;

    struct Frame_$name cleared = {{53}, {{prefill_$name(&cleared)}, {}},
                                 {matches(cleared.after, sizeof cleared.after, 0xb7, 0)}};
    return cleared.before[0] == 53 && cleared.values[0].first == 17 && cleared.after[0] == 1 &&
           matches(&cleared.values[1], 2 * sizeof cleared.values[1], 0, 0) && clear_$name();
}
CCX
}

variant w8 'unsigned long long' 65 8 80
variant w4_multiple 'unsigned' 68 4 72
variant w4_remainder 'unsigned' 64 4 68
variant w2_multiple 'unsigned short' 70 2 72
variant w2_remainder 'unsigned short' 64 2 66
variant w1_multiple 'unsigned char' 71 1 72
variant w1_remainder 'unsigned char' 64 1 65

cat >> "$fixture" <<'CCX'

extern "C" void copy_volatile_source(struct Value_w8 *to, const volatile struct Value_w8 *from)
{
    *to = *from;
}

extern "C" void copy_volatile_dest(volatile struct Value_w8 *to, const struct Value_w8 *from)
{
    *to = *from;
}

extern "C" void clear_volatile(void)
{
    volatile struct Value_w8 value = {};
}

/* Each loop covers 72 bytes, so an incorrect alignment of 8 would widen it. */
extern "C" int clear_array_tail(void)
{
    unsigned short values[37] = {1};
    return values[0] == 1 && matches(values + 1, sizeof values - sizeof values[0], 0, 0);
}

extern "C" int clear_empty_array(void)
{
    unsigned short values[36] = {};
    return matches(values, sizeof values, 0, 0);
}

extern "C" int copy_array_string(void)
{
    char values[72] = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA";
    return matches(values, sizeof values - 1, 'A', 0) && values[71] == 0;
}

union Tail { unsigned char first; unsigned long long words[9]; };
struct TailFrame { unsigned long long before; union Tail tail; unsigned long long after; };

static unsigned char prefill_tail(struct TailFrame *frame)
{
    fill(&frame->tail, sizeof frame->tail, 0xd9, 0);
    frame->after = 39;
    return 23;
}

static int tail_cleared(const struct TailFrame *frame)
{
    const unsigned char *bytes = (const unsigned char *)&frame->tail;
    return frame->before == 71 && bytes[0] == 23 &&
           matches(bytes + 1, sizeof frame->tail - 1, 0, 0) && frame->after == 39;
}

static int check_tail(void)
{
    struct TailFrame frame = {71, {prefill_tail(&frame)}, tail_cleared(&frame)};
    return frame.after == 1;
}
CCX

if [ "$mode" = native ]; then
    cat >> "$fixture" <<'CCX'

struct Nested { union Tail head; struct Value_w4_remainder value; };

static struct Nested round_trip(struct Nested value)
{
    value.head.words[0] = 31;
    return value;
}

static int check_by_value(void)
{
    struct Nested original;
    struct Nested expected;
    fill(&original, sizeof original, 71, 1);
    struct Nested result = round_trip(original);
    fill(&expected, sizeof expected, 71, 1);
    expected.head.words[0] = 31;
    const unsigned char *actual = (const unsigned char *)&result;
    const unsigned char *bytes = (const unsigned char *)&expected;
    for (unsigned i = 0; i < sizeof result; ++i)
        if (actual[i] != bytes[i])
            return 0;
    return matches(&original, sizeof original, 71, 1);
}
CCX
    by_value=' || !check_by_value()'
else
    by_value=
fi

cat >> "$fixture" <<CCX

int main(void)
{
    if (!check_w8() || !check_w4_multiple() || !check_w4_remainder() ||
        !check_w2_multiple() || !check_w2_remainder() || !check_w1_multiple() ||
        !check_w1_remainder() || !check_tail() || !clear_array_tail() ||
        !clear_empty_array() || !copy_array_string()$by_value)
        return 1;
    return 42;
}
CCX

check_memory()
{
    awk -v name="$1" -v load_op="$2" -v store_op="$3" -v width="$4" -v stride="$5" '
        $0 ~ "^func @" name "\\(" { inside = 1; found = 1 }
        inside && /^}/ { inside = 0; loop = 0 }
        inside && /^b[0-9]+[( :]/ { loop = ($0 ~ /^b[0-9]+[(]/) }
        loop && / = load / {
            ++loads
            if (!load_op || $0 !~ (" = load " load_op " .*align " width "$")) bad = 1
        }
        loop && /^  store / {
            ++stores
            if ($0 !~ ("^  store " store_op " .*align " width "$")) bad = 1
        }
        loop && $0 ~ (" = " stride " .*, " width "$") { ++steps }
        END {
            if (!found || bad || loads != (load_op != "") || stores != 1 || steps != 1) {
                printf "%s: unexpected memory width or stride\n", name > "/dev/stderr"
                exit 1
            }
        }' "$work/aggregate.ir"
}

ir_target=riscv64-linux-lp64
set --
if [ "$mode" = wasm ]; then
    ir_target=wasm32-none
    set -- --wasm-export=run=tests.aggregate_words::main
fi
"$ccx" --target="$ir_target" "$@" -O0 --emit=ir "$fixture" -o "$work/aggregate.ir"
check_memory copy_w8 i64 i64 8 'add.wrap.i64'
check_memory clear_w8 '' i64 8 ptradd
for name in w4_multiple w4_remainder; do
    check_memory "copy_$name" i32 i32 4 'add.wrap.i64'
    check_memory "clear_$name" '' i32 4 ptradd
done
for name in w2_multiple w2_remainder w1_multiple w1_remainder; do
    check_memory "copy_$name" i8u i8 1 'add.wrap.i64'
    check_memory "clear_$name" '' i8 1 ptradd
done
check_memory copy_volatile_source 'volatile i8u' i8 1 'add.wrap.i64'
check_memory copy_volatile_dest i8u 'volatile i8' 1 'add.wrap.i64'

check_memory clear_volatile '' 'volatile i8' 1 ptradd
check_memory clear_array_tail '' i8 1 ptradd
check_memory clear_empty_array '' i8 1 ptradd
check_memory copy_array_string i8u i8 1 'add.wrap.i64'
if [ "$mode" = wasm ]; then
    for opt in O0 O1; do
        "$ccx" --target=wasm32-none "-$opt" --wasm-export=run=tests.aggregate_words::main --emit=exe "$fixture" -o "$work/check.wasm"
        "${CCX_WASM_NODE:-node}" -e '
            const bytes = require("fs").readFileSync(process.argv[1]);
            const instance = new WebAssembly.Instance(new WebAssembly.Module(bytes));
            if (instance.exports.run() !== 42) process.exit(1);
        ' "$work/check.wasm"
    done
    exit 0
fi

for target in riscv64-linux-lp64 aarch64-linux-lp64 x86-64-linux-lp64 aarch64-macos-lp64 x86-64-macos-lp64; do
    run=0
    case $target in
        *-linux-*)
            machine=$(printf '%s\n' "$target" | sed 's/-linux-.*//;s/-/_/')
            if find_linux_runner "$machine"; then run=1; fi
            if [ -n "$linux_runner" ]; then set -- "$linux_runner"; else set --; fi
            ;;
        *-macos-*)
            arch=arm64
            if [ "$target" = x86-64-macos-lp64 ]; then arch=x86_64; fi
            if find_macos_runner "$arch"; then run=1; fi
            set -- /usr/bin/arch "-$arch"
            ;;
    esac
    for opt in O0 O1; do
        "$ccx" --target="$target" "-$opt" --emit=exe "$fixture" -o "$work/check"
        if [ "$run" -eq 1 ]; then
            result=0
            "$@" "$work/check" || result=$?
            if [ "$result" -ne 42 ]; then
                printf '%s -%s: expected 42, got %s\n' "$target" "$opt" "$result" >&2
                exit 1
            fi
        fi
    done
done
