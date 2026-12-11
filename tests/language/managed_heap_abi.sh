#!/bin/sh
set -eu

ccx=$1
target=$2
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
clang=${CCX_TEST_CLANG:-clang}
case "$target" in
    aarch64-macos-lp64) triple=arm64-apple-macos11.0; set -- ;;
    x86-64-macos-lp64) triple=x86_64-apple-macos11.0; set -- ;;
    aarch64-linux-lp64) triple=aarch64-linux-gnu; set -- -fno-pic -fno-pie ;;
    x86-64-linux-lp64) triple=x86_64-linux-gnu; set -- -fno-pic -fno-pie ;;
    riscv64-linux-lp64) triple=riscv64-linux-gnu; set -- -fno-pic -fno-pie -march=rv64im -mabi=lp64 -mno-relax ;;
    *) printf 'unsupported managed heap ABI test target: %s\n' "$target" >&2; exit 1 ;;
esac

expect_42()
{
    status=0
    "$1" || status=$?
    if [ "$status" -ne 42 ]; then
        printf 'expected %s to return 42, got %s\n' "$1" "$status" >&2
        exit 1
    fi
}

cat > "$tmp/abi.ccx" <<'EOF'
module tests.managed_abi;

struct Small { unsigned char value; };
struct Pair { long first, second; };
struct Wide { long first, second, third; };
typedef int (*Callback)(int);

extern "C" Callback c_get_callback(void);
extern "C" struct Small c_small(struct Small value);
extern "C" struct Pair c_pair(struct Pair value);
extern "C" int c_check_wide(void);

static struct Pair (*transform)(struct Pair) = c_pair;
static const char text[] = "x42";
static const char *hint = text + 1;

static unsigned long long storage[128];
static unsigned used;

extern "C" void *__ccx_heap_resize(void *old, unsigned long long bytes)
{
    if (old || !bytes || bytes > sizeof storage)
        return 0;
    unsigned words = (unsigned)((bytes + 7) / 8);
    if (words > sizeof storage / sizeof storage[0] - used)
        return 0;
    void *result = &storage[used];
    used += words;
    return result;
}

extern "C" struct Wide ccx_wide(struct Wide value)
{
    heap int delta[1];
    if (delta)
        delta[0] = 7;
    value.third += delta[0];
    return value;
}

extern "C" int ccx_callback(int value)
{
    return value + 2;
}

static Callback callback = ccx_callback;

static struct Small increment(struct Small input)
{
    input.value += 2;
    return input;
}

static struct Small (*local_callback)(struct Small) = increment;

int main(void)
{
    struct Small small = {37};
    struct Pair pair = {11, 21};
    struct Small from_c = c_small(small);
    struct Small from_local = local_callback(from_c);
    struct Pair from_callback = transform(pair);
    return from_c.value == 40 && from_local.value == 42 && from_callback.first == 12 &&
           from_callback.second == 42 && hint[0] == '4' && c_check_wide() &&
           c_get_callback() == ccx_callback && c_get_callback() == callback && callback(40) == 42 ? 42 : 1;
}
EOF
cat > "$tmp/abi_native.c" <<'EOF'
struct Small { unsigned char value; };
struct Pair { long first, second; };
struct Wide { long first, second, third; };

extern struct Wide ccx_wide(struct Wide value);
extern int ccx_callback(int value);

int (*c_get_callback(void))(int) { return ccx_callback; }

struct Small c_small(struct Small value) {
    value.value += 3;
    return value;
}

struct Pair c_pair(struct Pair value) {
    value.first += 1;
    value.second *= 2;
    return value;
}

int c_check_wide(void) {
    struct Wide value = {9, 11, 35};
    value = ccx_wide(value);
    return value.first == 9 && value.second == 11 && value.third == 42;
}
EOF
cat > "$tmp/abi.build" <<EOF
target targets/$target.target
module runtime.managed_heap runtime/managed_heap.ccx
module runtime.heap_clear runtime/heap_clear.ccx
module runtime.heap_abi runtime/heap_abi.ccx
module tests.managed_abi $tmp/abi.ccx
link runtime.heap_abi
entry tests.managed_abi
EOF
"$clang" --target="$triple" "$@" -std=c11 -O2 -fno-stack-protector \
    -c "$tmp/abi_native.c" -o "$tmp/abi_native.o"
"$ccx" build "$tmp/abi.build" --emit=obj -o "$tmp/abi.o"
"$ccx" --target="$target" --emit=exe "$tmp/abi.o" "$tmp/abi_native.o" -o "$tmp/abi"
expect_42 "$tmp/abi"
"$ccx" build "$tmp/abi.build" --emit=host-c -o "$tmp/projected-abi.c"
"$clang" --target="$triple" -std=c11 -O2 -Wall -Wextra -Wpedantic -Werror \
    "$tmp/projected-abi.c" "$tmp/abi_native.o" -o "$tmp/projected-abi"
expect_42 "$tmp/projected-abi"
