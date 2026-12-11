#!/bin/sh
set -eu

ccx=$1
target=$2
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
clang=${CCX_TEST_CLANG:-cc}
case "$target" in
    aarch64-macos-lp64) arch=arm64 ;;
    x86-64-macos-lp64) arch=x86_64 ;;
    *) printf 'expected a macOS target\n' >&2; exit 1 ;;
esac

project()
{
    "$ccx" build "$1" --target-file="targets/$target.target" --emit=host-c -o "$2.c"
    "$clang" -arch "$arch" -std=c11 -O2 -Wall -Wextra -Wpedantic -Werror "$2.c" -o "$2"
}

expect_42()
{
    status=0
    "$1" || status=$?
    if [ "$status" -ne 42 ]; then
        printf 'expected %s to return 42, got %s\n' "$1" "$status" >&2
        exit 1
    fi
}

"$ccx" test tests/language/managed_heap_macos.build --target-file="targets/$target.target"
"$ccx" test tests/language/managed_heap_macos.build --target-file="targets/$target.target" -O1

reject()
{
    printf 'module tests.invalid;\n%s\n' "$1" > "$tmp/invalid.ccx"
    if "$ccx" --target="$target" --emit=ir "$tmp/invalid.ccx" -o "$tmp/invalid.ir" 2>"$tmp/error"; then
        printf 'expected rejection: %s\n' "$1" >&2
        exit 1
    fi
    if ! grep -Fq "$2" "$tmp/error"; then
        printf 'expected diagnostic: %s\n' "$2" >&2
        cat "$tmp/error" >&2
        exit 1
    fi
    test ! -e "$tmp/invalid.ir"
}

reject 'int main(void) { heap int data[-1]; return 0; }' 'heap allocation size is out of range'
reject 'int main(void) { int n = 2; heap int data[n] = {1}; return 0; }' \
       'expected integer constant expression: n'
reject 'int main(void) { heap int data[0] = {0}; return 0; }' \
       'heap allocation initializer requires a positive bound'
reject 'int main(void) { heap int data[2] = {1, 2, 3}; return 0; }' 'too many array initializers'
reject 'int main(void) { heap int data[2] = 42; return 0; }' 'heap allocation initializer requires braces'
reject 'int main(void) { heap const int data[2] = {1}; data[0] = 2; return 0; }' \
       'assignment requires a modifiable lvalue'
reject 'int main(void) { shared heap int data[2] = {1}; return data[2]; }' 'heap subscript is out of bounds'
reject 'int main(void) { heap int data[2]; return data[-1]; }' 'negative heap subscript'
reject 'int main(void) { heap int data[2]; return data[2]; }' 'heap subscript is out of bounds'
reject 'int main(void) { shared heap int data[2]; return data[2]; }' 'heap subscript is out of bounds'
reject 'int main(void) { heap int data[2]; shared heap int owner = data; return owner[2]; }' \
       'heap subscript is out of bounds'
reject 'int main(void) { shared heap int data[2]; shared heap int copy = data; return copy[2]; }' \
       'heap subscript is out of bounds'
reject 'int main(void) { int data[2] = {0}; span int view = data; return view[2]; }' \
       'span subscript is out of bounds'
reject 'int main(void) { int data[2] = {0}; return span_size(span_sub(data, 3, 0)); }' \
       'span subrange is out of bounds'
reject 'int main(void) { int data[2] = {0}; return span_size(span_sub(data, 1, 2)); }' \
       'span subrange is out of bounds'
reject 'int read(span int data) { return span_size(span_sub(data, 0, -1)); }' \
       'negative span subrange bound'
reject 'int main(void) { heap int data[2]; heap int copy = data; return 0; }' \
       'heap owner requires a matching owning return value'
reject 'int main(void) { weak heap int data; return data[0]; }' \
       'weak heap must be promoted before accessing elements'
reject 'int main(void) { heap int data[1]; int *p = &data[0]; return *p; }' \
       'cannot take the address of a managed object or element'
reject 'extern "C" void *__ccx_heap_data(unsigned long long handle);' \
       'reserved heap runtime symbol: __ccx_heap_data'
reject 'extern "C" void *__ccx_heap_at(unsigned long long handle, unsigned long long index);' \
       'reserved heap runtime symbol: __ccx_heap_at'
reject 'int main(void) { goto next; heap int data[1]; next: return 0; }' \
       'goto skips managed initialization'
reject 'int main(void) { switch (1) { heap int data[1]; case 1: return 1; } return 0; }' \
       'switch label skips managed initialization'
reject 'heap int make(void); int main(void) { heap int data[1]; span int view = data; data = make(); return 0; }' \
       'heap owner is borrowed by a local span'
reject 'int main(void) { span char view = "ccx"; return 0; }' \
       'span element types or qualifiers do not match'
reject 'extern "C" int native(span int view);' 'span parameter is not part of the C ABI'
reject 'struct Owner { heap int data; }; int main(void) { struct Owner x; struct Owner y = x; return 0; }' \
       'managed structure requires a matching owning return value'
reject 'struct Owner { heap int data; }; int use(struct Owner owner);' \
       'managed owners cannot be parameters'
reject 'struct Owner { heap int data; }; struct Owner owners[2];' \
       'arrays of managed structures require heap storage'
reject 'union Owner { heap int data; int ordinary; };' 'union cannot contain a managed field'
reject 'struct Owner { heap int data; }; int main(void) { struct Owner x; return (bool)&x; }' \
       'cannot take the address of a managed object or element'
reject 'struct Owner; typedef struct Owner *Raw; struct Owner { heap int data; };' \
       'raw pointer to a managed structure is not allowed'
reject 'struct Owner { heap int data; }; int main(void) { goto next; struct Owner x; next: return 0; }' \
       'goto skips managed initialization'
reject 'struct Owner { shared heap struct Owner link; }; int main(void) { heap struct Owner a[1]; a[0].link = a; return 0; }' \
       'assignment target depends on the owner being transferred'
reject 'int foreach;' 'keyword cannot be used as an identifier: foreach'
reject 'int main(void) { int data[1]; foreach (item in data) {} return 0; }' \
    'foreach requires a span or a strong heap owner'
reject 'int main(void) { weak heap int data; foreach (item in data) {} return 0; }' \
    'foreach requires a span or a strong heap owner'
reject 'int main(void) { heap int data[1]; foreach (i, item in data) { i = 0; } return 0; }' \
    'assignment requires a modifiable lvalue'
reject 'int main(void) { heap const int data[1]; foreach (item in data) { item = 1; } return 0; }' \
    'assignment requires a modifiable lvalue'
reject 'int main(void) { heap int data[1]; foreach (item in data) { int *p = &item; } return 0; }' \
    'cannot take the address of a managed object or element'
reject 'heap int f(void) { heap int data[1]; foreach (item in data) { return data; } return data; }' \
    'heap owner is borrowed by foreach'
reject 'int main(void) { int data[1]; span int view = data; goto inside; foreach (item in view) { inside: return item; } return 0; }' \
    'goto skips managed initialization'
reject 'int main(void) { int data[1]; span int view = data; switch (1) { foreach (item in view) { case 1: return item; } } return 0; }' \
    'switch label skips managed initialization'

cat > "$tmp/foreach-ir.ccx" <<'EOF'
module tests.foreach_ir;
export int sum_current(void)
{
    heap int items[2];
    int sum = 0;
    foreach (i, item in items) {
        item = 21;
        sum += items[i];
    }
    return sum;
}
export int sum_checked(int offset)
{
    heap int items[2];
    heap int other[2];
    int sum = 0;
    foreach (i, item in items)
        sum += items[i + offset] + other[i];
    return sum;
}
export int sum_span(span const int view)
{
    int sum = 0;
    foreach (i, item in view)
        sum += view[i] + item;
    return sum;
}
EOF
"$ccx" --target="$target" --emit=ir -O1 "$tmp/foreach-ir.ccx" -o "$tmp/foreach-ir.ir"
sed -n '/@ccx.module.tests.foreach_ir.sum_current(/,/^}/p' "$tmp/foreach-ir.ir" > "$tmp/foreach-current.ir"
grep -Fq 'call i64 @__ccx_heap_length' "$tmp/foreach-current.ir"
test "$(grep -Fc 'call ptr @__ccx_heap_data' "$tmp/foreach-current.ir")" -eq 1
if grep -Fq 'call ptr @__ccx_heap_at' "$tmp/foreach-current.ir"; then
    printf 'current foreach element must reuse its checked address\n' >&2
    exit 1
fi
sed -n '/@ccx.module.tests.foreach_ir.sum_checked(/,/^}/p' "$tmp/foreach-ir.ir" > "$tmp/foreach-checked.ir"
test "$(grep -Fc 'call ptr @__ccx_heap_at' "$tmp/foreach-checked.ir")" -eq 2
sed -n '/@ccx.module.tests.foreach_ir.sum_span(/,/^}/p' "$tmp/foreach-ir.ir" > "$tmp/foreach-span.ir"
test "$(grep -Fc 'cmp lt.u i64' "$tmp/foreach-span.ir")" -eq 1
if grep -Fq 'unreachable' "$tmp/foreach-span.ir"; then
    printf 'current foreach span element must reuse its loop check\n' >&2
    exit 1
fi

cat > "$tmp/view.ccx" <<'EOF'
module tests.view;
int read_byte(span const unsigned char data) { return data[1]; }
int main(void) {
    unsigned char bytes[3] = {0, 42, 0};
    return read_byte(bytes);
}
EOF
"$ccx" --target="$target" --emit=ir "$tmp/view.ccx" -o "$tmp/view.ir"
if grep -Fq '__ccx_heap_' "$tmp/view.ir"; then
    printf 'array-backed span uses a heap runtime symbol\n' >&2
    exit 1
fi
"$ccx" --target="$target" --emit=exe "$tmp/view.ccx" -o "$tmp/view"
expect_42 "$tmp/view"
cat > "$tmp/view.build" <<EOF
target targets/$target.target
module tests.view $tmp/view.ccx
entry tests.view
EOF
project "$tmp/view.build" "$tmp/projected-view"
expect_42 "$tmp/projected-view"

allocator_manifest=tests/language/managed_heap_allocator.build
"$ccx" build "$allocator_manifest" --target-file="targets/$target.target" -o "$tmp/drop_order"
expect_42 "$tmp/drop_order"
project "$allocator_manifest" "$tmp/projected-order"
expect_42 "$tmp/projected-order"

cat > "$tmp/cache.ccx" <<'EOF'
module tests.cached_owner;
import tests.heap_owner as owner;

int main(void)
{
    struct owner::Box box = owner::create_box(2);
    weak heap int first = box.inner.data;
    box = owner::create_box(1);
    int sum = 0;
    foreach (value in box.inner.data)
        sum += value;
    return !first && sum == 42 ? sum : 1;
}
EOF
cat > "$tmp/cache.build" <<EOF
target targets/$target.target
module runtime.managed_heap runtime/managed_heap.ccx
module runtime.heap_clear runtime/heap_clear_darwin.ccx
module runtime.heap_abi runtime/heap_abi.ccx
module runtime.heap_hosted runtime/heap_hosted.ccx
module tests.heap_owner tests/language/heap_owner.ccx
module tests.cached_owner $tmp/cache.ccx
link runtime.heap_abi
link runtime.heap_hosted
entry tests.cached_owner
EOF
"$ccx" build "$tmp/cache.build" --cache-dir="$tmp/cache" -o "$tmp/cold"
"$ccx" build "$tmp/cache.build" --cache-dir="$tmp/cache" --stats="$tmp/warm.stats" -o "$tmp/warm"
grep -Fxq 'reused 6' "$tmp/warm.stats"
cmp "$tmp/cold" "$tmp/warm"
expect_42 "$tmp/warm"
project "$tmp/cache.build" "$tmp/projected-cache"
expect_42 "$tmp/projected-cache"

cat > "$tmp/abi.ccx" <<'EOF'
module tests.managed_abi;

struct Small { unsigned char value; };
struct Pair { long first, second; };
struct Wide { long first, second, third; };

extern "C" struct Small c_small(struct Small value);
extern "C" struct Pair c_pair(struct Pair value);
extern "C" int c_check_wide(void);

static struct Pair (*transform)(struct Pair) = c_pair;
static const char text[] = "x42";
static const char *hint = text + 1;

extern "C" struct Wide ccx_wide(struct Wide value)
{
    heap int delta[1];
    if (delta)
        delta[0] = 7;
    value.third += delta[0];
    return value;
}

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
           from_callback.second == 42 && hint[0] == '4' && c_check_wide() ? 42 : 1;
}
EOF
cat > "$tmp/abi_native.c" <<'EOF'
struct Small { unsigned char value; };
struct Pair { long first, second; };
struct Wide { long first, second, third; };

extern struct Wide ccx_wide(struct Wide value);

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
module runtime.heap_clear runtime/heap_clear_darwin.ccx
module runtime.heap_abi runtime/heap_abi.ccx
module runtime.heap_hosted runtime/heap_hosted.ccx
module tests.managed_abi $tmp/abi.ccx
link runtime.heap_abi
link runtime.heap_hosted
entry tests.managed_abi
EOF
"$clang" -target "$arch"-apple-macos11.0 -std=c11 -O2 -fno-stack-protector \
    -c "$tmp/abi_native.c" -o "$tmp/abi_native.o"
"$ccx" build "$tmp/abi.build" --emit=obj -o "$tmp/abi.o"
"$ccx" --target="$target" --emit=exe "$tmp/abi.o" "$tmp/abi_native.o" -o "$tmp/abi"
expect_42 "$tmp/abi"
"$ccx" build "$tmp/abi.build" --emit=host-c -o "$tmp/projected-abi.c"
"$clang" -arch "$arch" -std=c11 -O2 -Wall -Wextra -Wpedantic -Werror \
    "$tmp/projected-abi.c" "$tmp/abi_native.o" -o "$tmp/projected-abi"
expect_42 "$tmp/projected-abi"

cat > "$tmp/trap.build" <<EOF
target targets/$target.target
module runtime.managed_heap runtime/managed_heap.ccx
module runtime.heap_clear runtime/heap_clear_darwin.ccx
module runtime.heap_abi runtime/heap_abi.ccx
module runtime.heap_hosted runtime/heap_hosted.ccx
module tests.trap $tmp/trap.ccx
link runtime.heap_abi
link runtime.heap_hosted
entry tests.trap
EOF

run_trap()
{
    printf 'module tests.trap;\n%s\n' "$1" > "$tmp/trap.ccx"
    "$ccx" build "$tmp/trap.build" -o "$tmp/trap"
    project "$tmp/trap.build" "$tmp/projected-trap"
    python3 - "$tmp/trap" "$tmp/projected-trap" <<'PY'
import signal
import subprocess
import sys

for program in sys.argv[1:]:
    result = subprocess.run([program]).returncode
    if result not in (-signal.SIGILL, -signal.SIGTRAP):
        raise SystemExit(f"expected a bounds or size trap from {program}, got {result}")
PY
}

run_trap 'int main(int argc, char **argv) { heap int data[1]; return data[argc]; }'
run_trap 'int main(int argc, char **argv) { heap int data[1]; foreach (i, item in data) { return data[i + argc]; } return 0; }'
run_trap 'int main(int argc, char **argv) { int data[1] = {0}; span int view = data; foreach (i, item in view) { return view[i + argc]; } return 0; }'
run_trap 'int main(int argc, char **argv) { heap char data[-argc]; return 1; }'
run_trap 'int main(int argc, char **argv) { int a[1] = {0}; span int view = a; return view[argc]; }'
run_trap 'int main(int argc, char **argv) { int a[1] = {0}; span int view = span_sub(a, argc, 1); return 0; }'
