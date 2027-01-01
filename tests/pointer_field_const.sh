#!/bin/sh
set -eu

ccx=$1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM

cat > "$work/header" <<'SOURCE'
module tests.pointer_field_const;
struct Item { int value; int arr[4]; };
struct Scalar { int value; int bump(void); };
int Scalar::bump(void) { return ++self->value; }
struct Plain { struct Item *item; };
struct Large { int data[32]; };
struct ArrayOnly { int data[2]; };
union Storage { int value; int data[4]; };
struct Matrix { const int (*m)[3]; };
struct Rows { int (*m)[3]; };
struct CallbackOnly { int (*read)(int); };
struct ReadonlyHolder { const struct Item *item; };
union Choice { struct Item *item; const struct Item *readonly; };
struct Node {
    struct Item *item;
    struct Item *items[2];
    struct Item **nested;
    union Choice choice;
    int (*report)(int);
    struct Large *large;
    struct ArrayOnly *array;
    union Storage *storage;
    struct Plain plain;
    struct Plain plains[2];
    struct Node *next;
    int *data;
    struct Scalar np;
};
struct Outer { heap Node node; };
SOURCE

cat "$work/header" > "$work/accepted.ccx"
cat >> "$work/accepted.ccx" <<'SOURCE'
static int report(int value) { return value; }
static int depth(const int (*m)[3]) { return (*m)[0]; }
export int array_field(const struct Matrix *m, heap const Matrix h)
{
    const int (*q)[3] = m->m;
    q = h.m;
    struct Matrix local = *m;
    return depth(q) + depth(local.m) + depth(m->m);
}
static int by_value(const struct Plain p);
static int by_value(const struct Plain p) { return p.item->value; }
static int scalar_by_value(struct Scalar p);
static int scalar_by_value(const struct Scalar p) { return p.value; }
export int function_compatibility(const struct Plain p, struct Scalar s)
{
    int (*a)(const struct Plain) = by_value;
    int (*b)(const struct Scalar) = scalar_by_value;
    return by_value(p) + a(p) + scalar_by_value(s) + b(s);
}
export int explicitly_convert(struct Plain p)
{
    int (*read)(struct Plain) = (int (*)(struct Plain))by_value;
    return read(p);
}
export int copy_callbacks(const struct CallbackOnly *p)
{
    struct CallbackOnly local = *p;
    return local.read(42);
}
export const void *readonly_array_address(const struct Rows *p, const int (*matrix)[3], void *other, int yes)
{
    const void *first = p->m;
    const void *second = matrix;
    const int (*restored)[3] = second;
    return yes ? (first ? p->m : other) : restored;
}
export const void *readonly_array_second(const int (*p)[3], void *q, int yes)
{
    return yes ? q : p;
}
export long deep_pointer_operands(int **first, const int *const *last)
{
    return (last - first) + (first - last) + (first == last) + (last == first) +
           (first < last) + (last < first);
}
export int readonly_local_fields(heap const Node node)
{
    const struct Item *list[1] = {node.item};
    struct ReadonlyHolder holder = {node.item};
    return list[0]->value + holder.item->value;
}
export int scalar_temporary(const struct Scalar *a, const struct Scalar *b, int yes)
{
    return (yes ? *a : *b).bump();
}
export long difference(const struct Node *p, struct Item *q)
{
    volatile struct Item *other = q;
    return (p->item - q) + (q - p->item) + (p->item - other);
}
export int pointer_branches(const struct Node *p, struct Item *q, int yes)
{
    const struct Item *first = yes ? p->item : q;
    const struct Item *second = yes ? q : p->item;
    const volatile struct Item *item = p->item;
    return first->value + second->value + item->value;
}
export struct Plain volatile_choice(struct Plain *left, volatile struct Plain *right, int flag)
{
    struct Plain result = flag ? *left : *right;
    return result;
}
static int read_only(const struct Node node) { return node.item->value; }
static const struct Node read_return(const struct Node *node) { return *node; }
static int read_path(const struct Node *node)
{
    const struct Node copy = *node;
    const struct Node result = read_return(node);
    const struct Item *item = node->items[0];
    const struct Item *const *nested = node->nested;
    int (*callback)(int) = node->report;
    return item->value + nested[0]->value + callback(read_only(copy)) + result.choice.item->value;
}
static struct Item *find_item(heap Node node) { return node.item; }
export int read_heap_result(heap const Node node)
{
    const struct Item *item = find_item(node);
    return item->value;
}
int main(void)
{
    struct Item item = {6};
    struct Item *p = &item;
    struct Item **pp = &p;
    const struct Item *const *both = pp;
    struct Item *const *slot = pp;
    struct Item *const binding = p;
    binding->value = 8;
    slot[0]->value = both[0]->value + 2;
    struct Node data = {p, {p, p}, pp, {p}, report};
    const struct Node *node = &data;
    ((struct Item *)node->item)->value = 10;
    return read_path(node) + 2;
}
SOURCE

reject()
{
    cat "$work/header" > "$work/rejected.ccx"
    printf '%s\n' "$body" >> "$work/rejected.ccx"
    rm -f "$work/rejected.ir"
    result=0
    "$ccx" --target="$target" "$opt" --emit=ir "$work/rejected.ccx" -o "$work/rejected.ir" \
        > "$work/stdout" 2> "$work/stderr" || result=$?
    if [ "$result" -ne 1 ] || [ -e "$work/rejected.ir" ] || ! grep -Fq "$diagnostic" "$work/stderr"; then
        printf '%s %s %s: expected %s\n' "$case_name" "$target" "$opt" "$diagnostic" >&2
        cat "$work/stderr" >&2
        exit 1
    fi
    if [ "$case_name" = ternary_member_different ]; then
        if ! grep -Eq ':[0-9]+:[0-9]+: write through a pointer field of a read-only object$' "$work/stderr"; then
            printf '%s %s %s: expected no field name in the diagnostic\n' "$case_name" "$target" "$opt" >&2
            cat "$work/stderr" >&2
            exit 1
        fi
    elif [ -n "$detail" ] && ! grep -Fq "$detail" "$work/stderr"; then
        printf '%s %s %s: expected diagnostic detail %s\n' "$case_name" "$target" "$opt" "$detail" >&2
        cat "$work/stderr" >&2
        exit 1
    fi
}

for target in riscv64-linux-lp64 aarch64-linux-lp64 x86-64-linux-lp64 aarch64-macos-lp64 x86-64-macos-lp64; do
    for opt in -O0 -O1; do
        "$ccx" --target="$target" "$opt" --emit=ir "$work/accepted.ccx" -o "$work/accepted.ir"
        awk '
            /^func @ccx[.]module[.]tests[.]pointer_field_const[.]volatile_choice[(]/ {
                in_choice = 1
                found = 1
            }
            in_choice && / = load volatile / { ++loads }
            in_choice && /^  store volatile / { ++stores }
            in_choice && /^}/ { in_choice = 0 }
            END { if (!found || loads != 1 || stores != 0) exit 1 }
        ' "$work/accepted.ir" || {
            printf '%s %s: expected only the original volatile load in volatile_choice\n' "$target" "$opt" >&2
            exit 1
        }
        while IFS='|' read -r case_name diagnostic detail body; do
            reject
        done <<'CASES'
assignment|write through a pointer field of a read-only object||export void f(const struct Node *p) { p->item->value = p->items[0]->value; }
array_increment|write through a pointer field of a read-only object||export void f(const struct Node *p) { p->items[0]->value++; }
nested|write through a pointer field of a read-only object||export void f(const struct Node *p) { p->nested[0]->value = 1; }
union|write through a pointer field of a read-only object||export void f(const struct Node *p) { p->choice.item->value = 1; }
aggregate_member|write through a pointer field of a read-only object|: next|export void f(const struct Node *p, const struct Node *q, int yes) { (yes ? *p->next : *q).np.value = 1; }
address_member|write through a pointer field of a read-only object|: next|export void f(const struct Node *p) { (&p->next->np)->value = 1; }
comma_member|write through a pointer field of a read-only object|: item|export void f(const struct Node *p) { (0, p->item)->value = 1; }
ternary_member_first|write through a pointer field of a read-only object|: item|export void f(const struct Node *p, struct Item *q, int yes) { (yes ? p->item : q)->value = 1; }
ternary_member_same|write through a pointer field of a read-only object|: item|export void f(const struct Node *p, const struct Node *q, int yes) { (yes ? p->item : q->item)->value = 1; }
ternary_member_different|write through a pointer field of a read-only object||export void f(const struct Node *p, int yes) { (yes ? p->item : p->items[0])->value = 1; }
volatile_void_to_array|discarded volatile qualifier||typedef const int (*RowsPointer)[3]; export RowsPointer f(const volatile void *p) { return p; }
array_plain|incompatible C types||export void f(const int (*p)[3]) { int (*q)[3] = p; }
deep_void|incompatible C types||export void **f(int **p) { return p; }
function_void|incompatible C types||export void *f(int (*p)(void)) { return p; }
mutable_binding|conversion discards const from a read-only pointer field||export struct Item *f(const struct Node *p) { struct Item *q = p->item; return q; }
unsafe_conversion|incompatible C types||export const int **f(int **p) { return p; }
copy|by-value copy from a read-only structure||export int f(const struct Node *p) { struct Node value = *p; return value.item->value; }
argument|by-value copy from a read-only structure||static int get(struct Node value) { return value.item->value; } export int f(const struct Node *p) { return get(*p); }
return|by-value copy from a read-only structure||export struct Node f(const struct Node *p, struct Node *q, int yes) { return yes ? *p : *q; }
local_with_heap|write through a pointer field of a read-only object||export void f(heap Node node) { const struct Outer outer = {node}; outer.node.item->value = 1; }
span_with_heap|write through a pointer field of a read-only object||export void f(span const struct Outer values) { values[0].node.item->value = 1; }
heap_with_heap|write through a pointer field of a read-only object||export void f(heap const Outer outer) { outer.node.item->value = 1; }
heap_alias|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { struct Item *p = node.item; p->value = 7; } export void f(heap const Node node) { mutate(node); }
heap_late_alias|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { struct Item *p = nullptr; for (int i = 0; i < 2; ++i) { if (p) p->value = 7; p = node.item; } } export void f(heap const Node node) { mutate(node); }
heap_late_uninitialized|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { struct Item *p; for (int i = 0; i < 2; ++i) { if (i) p->value = 7; p = node.item; } } export void f(heap const Node node) { mutate(node); }
heap_return|cannot use a read-only heap result as mutable||static struct Item *find_item(heap Node node) { return node.item; } export void f(heap const Node node) { find_item(node)->value = 7; }
heap_writable_argument|read-only heap argument cannot satisfy mutable parameter||static void update(struct Item *p) { p->value = 1; } static void mutate(heap Node node) { update(node.item); } export void f(heap const Node node) { mutate(node); }
heap_global|read-only heap argument cannot satisfy mutable parameter||export struct Item *sink; static void escape(heap Node node) { sink = node.item; } export void f(heap const Node node) { escape(node); }
heap_static|read-only heap argument cannot satisfy mutable parameter||static int escape(heap Node node) { static struct Item *sink; sink = node.item; return sink->value; } export int f(heap const Node node) { return escape(node); }
heap_field|read-only heap argument cannot satisfy mutable parameter||static void escape(heap Node node, struct Node *out) { out->item = node.item; } export void f(heap const Node node, struct Node *out) { escape(node, out); }
heap_array|read-only heap argument cannot satisfy mutable parameter||static void escape(heap Node node, struct Item **out) { out[0] = node.item; } export void f(heap const Node node, struct Item **out) { escape(node, out); }
heap_indirect|read-only heap argument cannot satisfy mutable parameter||static void escape(heap Node node, struct Item **out) { *out = node.item; } export void f(heap const Node node, struct Item **out) { escape(node, out); }
heap_address|read-only heap argument cannot satisfy mutable parameter||static void escape(heap Node node) { struct Item *p = node.item; struct Item **address = &p; (void)address; } export void f(heap const Node node) { escape(node); }
heap_address_before_assignment|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { struct Item *p = nullptr; struct Item **a = &p; p = node.item; (*a)->value = 1; } export void f(heap const Node node) { mutate(node); }
heap_goto_alias|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { struct Item *p = nullptr; int count = 0; again: if (p) p->value = 1; p = node.item; if (++count < 2) goto again; } export void f(heap const Node node) { mutate(node); }
heap_rotating_alias|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { struct Item *previous = nullptr; struct Item *current = nullptr; for (int i = 0; i < 3; ++i) { if (previous) previous->value = 1; previous = current; current = node.item; } } export void f(heap const Node node) { mutate(node); }
ternary_record|write through a pointer field of a read-only object|: item|export void f(const struct Node *p, const struct Node *q, int yes) { (yes ? *p : *q).item->value = 1; }
comma_record|write through a pointer field of a read-only object|: item|export void f(const struct Node *p) { (0, *p).item->value = 1; }
large_store|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node, struct Large value) { *node.large = value; } export void f(heap const Node node, struct Large value) { mutate(node, value); }
large_indexed_store|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node, struct Large value) { node.large[1] = value; } export void f(heap const Node node, struct Large value) { mutate(node, value); }
union_store|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node, union Storage value) { *node.storage = value; } export void f(heap const Node node, union Storage value) { mutate(node, value); }
array_only_store|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node, struct ArrayOnly value) { *node.array = value; } export void f(heap const Node node, struct ArrayOnly value) { mutate(node, value); }
heap_ternary_record|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node, int yes) { struct Plain z = yes ? node.plain : node.plains[1]; z.item->value = 1; } export void f(heap const Node node, int yes) { mutate(node, yes); }
heap_ternary_return|read-only heap argument cannot satisfy mutable parameter||static struct Plain get(heap Node node, int yes) { return yes ? node.plain : node.plains[1]; } export int f(heap const Node node, int yes) { const struct Plain value = get(node, yes); return value.item->value; }
heap_ternary_argument|read-only heap argument cannot satisfy mutable parameter||static void write(struct Plain p) { p.item->value = 1; } static void mutate(heap Node node, int yes) { write(yes ? node.plain : node.plains[1]); } export void f(heap const Node node, int yes) { mutate(node, yes); }
array_pointer_mutation|write through a pointer field of a read-only object|: m|export void f(const struct Matrix *m) { (*m->m)[0] = 1; }
parameter_body|write through a pointer field of a read-only object|: item|static int read(const struct Plain p); static int read(const struct Plain p) { p.item->value = 1; return p.item->value; }
parameter_direct|inconsistent const qualification on a by-value function parameter|parameter 1 of|export void direct(const struct Plain p); export void direct(struct Plain p) { p.item->value = 7; } export void use(const struct Plain p) { direct(p); }
parameter_direct_reverse|inconsistent const qualification on a by-value function parameter|parameter 2 of|export int read(int n, struct Plain p); export int read(int n, const struct Plain p) { return n + p.item->value; }
parameter_indirect|inconsistent const qualification on a by-value function parameter|parameter 1|static void indirect(struct Plain p) { p.item->value = 9; } export void use(const struct Plain p) { void (*call)(const struct Plain) = indirect; call(p); }
parameter_indirect_reverse|inconsistent const qualification on a by-value function parameter|parameter 2|static int read(int n, const struct Plain p) { return n + p.item->value; } export void use(struct Plain p) { int (*call)(int, struct Plain) = read; (void)call(1, p); }
parameter_global_pointer|inconsistent const qualification on a by-value function parameter|parameter 1|static int read(const struct Plain p) { return p.item->value; } export int (*call)(struct Plain) = read;
parameter_argument|by-value copy from a read-only structure||static int read(struct Plain p) { return p.item->value; } export int f(const struct Plain *p) { int (*call)(struct Plain) = read; return call(*p); }
return_identity|incompatible function declaration||struct Plain value(const struct Plain p); const struct Plain value(const struct Plain p) { return p; }
return_pointer_identity|incompatible C types||static const struct Plain value(const struct Plain p) { return p; } export void f(void) { struct Plain (*call)(const struct Plain) = value; }
init_list|conversion discards const from a read-only pointer field|field item: expected|export struct Plain f(const struct Node *p) { struct Plain local = {p->item}; return local; }
init_single|by-value copy from a read-only structure||struct Wrapped { struct Plain data; }; export struct Wrapped f(const struct Plain p) { struct Wrapped local = {p}; return local; }
init_braced_pointer|conversion discards const from a read-only pointer field|field item: expected|export struct Item *f(const struct Node *p) { struct Item *q = {p->item}; return q; }
heap_braced_binding|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { struct Item *p = node.item; struct Item *q = {p}; q->value = 1; } export void f(heap const Node node) { mutate(node); }
copy_assignment|by-value copy from a read-only structure||export int f(const struct Plain p) { struct Plain local; local = p; return local.item->value; }
method_receiver|conversion discards const from a read-only pointer field|field item: expected|struct Writable { int value; void write(void); }; void Writable::write(void) { self->value = 3; } struct Receiver { struct Writable *item; }; export void f(const struct Receiver *p) { p->item->write(); }
pointer_arithmetic|write through a pointer field of a read-only object|: data|export void f(const struct Node *p) { *(p->next->data + 3) = 1; }
pointer_indexed_field|write through a pointer field of a read-only object|: item|export void f(const struct Node *p) { p->item->arr[2] = 1; }
heap_pointer_arithmetic|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { *(node.data + 3) = 1; } export void f(heap const Node node) { mutate(node); }
heap_pointer_indexed_field|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { node.item->arr[2] = 1; } export void f(heap const Node node) { mutate(node); }
discard_volatile|discarded volatile qualifier||export const struct Item *f(const volatile struct Item *p) { return p; }
discard_deep_const|conversion discards const from a read-only pointer field|field nested: expected|export struct Item *const *f(const struct Node *p) { return p->nested; }
plain_address|discarded const qualifier||export int *f(const struct Item *p) { return &p->value; }
array_void_initialize|conversion discards const from a read-only pointer field|field m: expected|export void f(const struct Rows *p) { void *v = p->m; ((int *)v)[0] = 1; }
array_void_argument|conversion discards const from a read-only pointer field|field m: expected|extern "C" void consume(void *p); export void f(const struct Rows *p) { consume(p->m); }
array_void_return|conversion discards const from a read-only pointer field|field m: expected|export void *f(const struct Rows *p) { return p->m; }
declared_array_void|discarded const qualifier||export void *f(const int (*p)[3]) { return p; }
void_to_array|discarded const qualifier||typedef int (*RowsPointer)[3]; export RowsPointer f(const void *p) { return p; }
heap_comma_record|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { (0, node.plain).item->value = 1; } export void f(heap const Node node) { mutate(node); }
heap_conditional_null_last|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { (node.data ? node.item : nullptr)->value = 1; } export void f(heap const Node node) { mutate(node); }
heap_conditional_null_first|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { (node.data ? nullptr : node.item)->value = 1; } export void f(heap const Node node) { mutate(node); }
heap_method_receiver|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { node.next->np.bump(); } export void f(heap const Node node) { mutate(node); }
heap_nested_const_binding|read-only heap argument cannot satisfy mutable parameter||static void mutate(heap Node node) { struct Item *const *pp = node.nested; pp[1]->value = 1; } export void f(heap const Node node) { mutate(node); }
heap_local_pointer_array|read-only heap argument cannot satisfy mutable parameter||static int read(heap Node node) { struct Item *local[1] = {node.item}; return local[0]->value; } export int f(heap const Node node) { return read(node); }
heap_local_pointer_field|read-only heap argument cannot satisfy mutable parameter||static int read(heap Node node) { struct Plain local = {node.item}; return local.item->value; } export int f(heap const Node node) { return read(node); }
ternary_pointer_reverse|write through a pointer field of a read-only object|: item|export void f(const struct Node *p, struct Item *q, int yes) { (yes ? q : p->item)->value = 1; }
CASES
    done
done

# Reading the element qualifier can intern a type and move the type table.
pads=0
while [ "$pads" -le 130 ]; do
    {
        printf 'module tests.type_growth;\ntypedef int Row[3];\n'
        awk -v count="$pads" 'BEGIN { for (i = 0; i < count; ++i) printf "extern int a%d[%d];\n", i, i + 4 }'
        printf 'export const void *f(const Row *p, void *q, int yes) { return yes ? p : q; }\n'
    } > "$work/type_growth.ccx"
    "$ccx" --target=riscv64-linux-lp64 --emit=ir "$work/type_growth.ccx" -o "$work/type_growth.ir"
    pads=$((pads + 1))
done

# A call in the comma expression must retain the branch coverage site.
cat > "$work/comma_coverage.ccx" <<'SOURCE'
module tests.comma_coverage;
static int cond(void) { return 0; }
int main(void)
{
    while ((cond(), 1))
        return 42;
    return 0;
}
SOURCE
"$ccx" --target=riscv64-linux-lp64 --emit=exe --coverage-map="$work/comma_coverage.map" \
    "$work/comma_coverage.ccx" -o "$work/comma_coverage"
"${PYTHON:-python3}" -B - "$work/comma_coverage.map" <<'PYTHON'
from pathlib import Path
import sys

from tools.coverage import BRANCH, mapping

_, sites, _ = mapping(Path(sys.argv[1]).read_bytes())
condition = [site.kind for site in sites if (site.function, site.line, site.column) == ("main", 5, 12)]
if condition != [BRANCH]:
    raise SystemExit(f"comma condition must have a branch coverage site, got {condition}")
PYTHON

if command -v clang >/dev/null 2>&1; then
    cat > "$work/host.ccx" <<'SOURCE'
module tests.pointer_field_host;
int main(void)
{
    int value = 42;
    int *p = &value;
    int **pp = &p;
    const int *const *q = pp;
    return q[0][0];
}
SOURCE
    printf 'target targets/riscv64-linux-lp64.target\nmodule tests.pointer_field_host %s/host.ccx\nentry tests.pointer_field_host\n' "$work" > "$work/host.build"
    "$ccx" build "$work/host.build" --emit=host-c -o "$work/host.c"
    clang -std=c11 -pedantic-errors -Werror "$work/host.c" -o "$work/host"
    result=0
    "$work/host" || result=$?
    test "$result" -eq 42
fi

cat > "$work/signatures.ccx" <<'SOURCE'
module tests.pointer_field_signatures;
struct Item { int value; };
struct Plain { struct Item *item; };
struct Scalar { int value; };
export int read_scalar(struct Scalar p) { return p.value; }
export int read_const_scalar(const struct Scalar p) { return p.value; }
export int read_pointer(struct Plain *p) { return p->item->value; }
export int read_const_binding(struct Plain *const p) { return p->item->value; }
export int read_integer(int n) { return n; }
export int read_const_integer(const int n) { return n; }
export int read_mutable(struct Plain p) { return p.item->value; }
export int read_const(const struct Plain p) { return p.item->value; }
export int read_callback(int (*read)(struct Plain), struct Plain p) { return read(p); }
export int read_const_callback(int (*read)(const struct Plain), struct Plain p) { return read(p); }
export struct Plain return_mutable(struct Plain p) { return p; }
export const struct Plain return_const(struct Plain p) { return p; }
export struct Scalar return_scalar(struct Scalar p) { return p; }
export const struct Scalar return_const_scalar(struct Scalar p) { return p; }
SOURCE
"$ccx" --target=riscv64-linux-lp64 --emit=ir "$work/signatures.ccx" -o "$work/signatures.ir"
abi_shape()
{
    awk -v name="$1" '
        $1 == "func" && $2 ~ ("^@ccx[.]module[.]tests[.]pointer_field_signatures[.]" name "[(]") {
            for (i = 3; i < NF; i++)
                if ($i == "abi") { print $(i + 1); found = 1; exit }
        }
        END { if (!found) exit 1 }
    ' "$work/signatures.ir"
}
read_mutable=$(abi_shape read_mutable)
read_const=$(abi_shape read_const)
read_callback=$(abi_shape read_callback)
read_const_callback=$(abi_shape read_const_callback)
return_mutable=$(abi_shape return_mutable)
return_const=$(abi_shape return_const)
return_scalar=$(abi_shape return_scalar)
return_const_scalar=$(abi_shape return_const_scalar)
read_scalar=$(abi_shape read_scalar)
read_const_scalar=$(abi_shape read_const_scalar)
read_pointer=$(abi_shape read_pointer)
read_const_binding=$(abi_shape read_const_binding)
read_integer=$(abi_shape read_integer)
read_const_integer=$(abi_shape read_const_integer)
test "$read_mutable" != "$read_const"
test "$read_callback" != "$read_const_callback"
test "$read_scalar" = "$read_const_scalar"
test "$read_pointer" = "$read_const_binding"
test "$read_integer" = "$read_const_integer"
test "$return_mutable" != "$return_const"
test "$return_scalar" = "$return_const_scalar"

# Keep the record definition identical on the caller and provider sides.
cat > "$work/link_types.ccx" <<'SOURCE'
module tests.const_link;
struct Item { int value; };
struct Plain { struct Item *item; };
SOURCE
cat "$work/link_types.ccx" > "$work/link_caller.ccx"
cat >> "$work/link_caller.ccx" <<'SOURCE'
extern "C" int get_value(const struct Plain p);
int main(void)
{
    struct Item item = {42};
    const struct Plain p = {&item};
    return get_value(p);
}
SOURCE
cat "$work/link_types.ccx" > "$work/link_matching.ccx"
cat >> "$work/link_matching.ccx" <<'SOURCE'
extern "C" int get_value(const struct Plain p) { return p.item->value; }
SOURCE
sed 's/get_value(const struct Plain/get_value(struct Plain/' "$work/link_matching.ccx" > "$work/link_mismatch.ccx"
"$ccx" --target=riscv64-linux-lp64 --emit=obj "$work/link_caller.ccx" -o "$work/link_caller.o"
"$ccx" --target=riscv64-linux-lp64 --emit=obj "$work/link_matching.ccx" -o "$work/link_matching.o"
"$ccx" --target=riscv64-linux-lp64 --emit=obj "$work/link_mismatch.ccx" -o "$work/link_mismatch.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$work/link_caller.o" "$work/link_matching.o" -o "$work/linked"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$work/link_caller.o" "$work/link_mismatch.o" -o "$work/rejected-link" 2>"$work/stderr"; then
    printf '%s\n' 'mismatched by-value parameter const qualified signatures linked' >&2
    exit 1
fi
grep -Fq 'incompatible linked function signatures: get_value' "$work/stderr"
test ! -e "$work/rejected-link"

cat > "$work/const_api.ccx" <<'SOURCE'
module tests.const_api;
export struct Item { int value; };
export struct Plain { struct Item *item; };
SOURCE
cat > "$work/const_caller.ccx" <<'SOURCE'
module tests.const_caller;
import tests.const_api as api;
extern "C" int get_value(const struct api::Plain p);
int main(void)
{
    struct api::Item item = {42};
    const struct api::Plain p = {&item};
    return get_value(p);
}
SOURCE
cat > "$work/const_provider.ccx" <<'SOURCE'
module tests.const_provider;
import tests.const_api as api;
extern "C" int get_value(const struct api::Plain p) { return p.item->value; }
SOURCE
cat > "$work/const_modules.build" <<MANIFEST
target targets/riscv64-linux-lp64.target
module tests.const_api $work/const_api.ccx
module tests.const_caller $work/const_caller.ccx
module tests.const_provider $work/const_provider.ccx
link tests.const_provider
entry tests.const_caller
MANIFEST
"$ccx" build "$work/const_modules.build" -o "$work/const_modules"
sed 's/get_value(const struct api::Plain/get_value(struct api::Plain/' "$work/const_provider.ccx" > "$work/new_provider"
mv "$work/new_provider" "$work/const_provider.ccx"
if "$ccx" build "$work/const_modules.build" -o "$work/rejected-modules" 2>"$work/stderr"; then
    printf '%s\n' 'mismatched by-value parameter const qualified signatures linked across modules' >&2
    exit 1
fi
grep -Eq 'inconsistent const qualification on a by-value function parameter|incompatible linked function signatures: get_value' "$work/stderr"
test ! -e "$work/rejected-modules"

cat > "$work/provider.ccx" <<'SOURCE'
module tests.pointer_field_provider;
export struct Item { int value; };
export struct Node { struct Item *item; };
export struct Item *find(heap Node node) { return node.item; }
SOURCE
cat > "$work/importer.ccx" <<'SOURCE'
module tests.pointer_field_importer;
import tests.pointer_field_provider as lib;
extern "C" void *__ccx_heap_resize(void *old, unsigned long long bytes) { return nullptr; }
int main(void)
{
    heap const lib::Node node = nullptr;
    const struct lib::Item *result = lib::find(node);
    return result->value;
}
SOURCE
cat > "$work/cache.build" <<MANIFEST
target targets/riscv64-linux-lp64.target
module runtime.managed_heap runtime/managed_heap.ccx
module runtime.heap_clear runtime/heap_clear.ccx
module runtime.heap_abi runtime/heap_abi.ccx
module tests.pointer_field_provider $work/provider.ccx
module tests.pointer_field_importer $work/importer.ccx
link runtime.heap_abi
entry tests.pointer_field_importer
MANIFEST
"$ccx" build "$work/cache.build" --cache-dir="$work/cache" -o "$work/cold"
"$ccx" build "$work/cache.build" --cache-dir="$work/cache" --stats="$work/warm.stats" -o "$work/warm"
grep -Fxq 'reused 5' "$work/warm.stats"
cmp "$work/cold" "$work/warm"

if command -v clang >/dev/null 2>&1; then
    printf 'target targets/riscv64-linux-lp64.target\nmodule tests.pointer_field_projection %s/projection.ccx\nentry tests.pointer_field_projection\n' "$work" > "$work/projection.build"
    while IFS='|' read -r label declaration expression; do
        cat > "$work/projection.ccx" <<SOURCE
module tests.pointer_field_projection;
struct Item { int value; };
struct Node { struct Item *item; struct Item *items[2]; struct Item **nested; };
$declaration
int main(void)
{
    struct Item item = {42};
    struct Item *slot = &item;
    struct Node node = {&item, {&item, &item}, &slot};
    const struct Node *p = &node;
    const struct Item *const *valid = (const struct Item *const *)&slot;
    $expression
}
SOURCE
        "$ccx" build "$work/projection.build" --emit=host-c -o "$work/projection.c"
        clang -std=c11 -pedantic-errors -Werror "$work/projection.c" -o "$work/projection"
        status=0
        "$work/projection" || status=$?
        if [ "$status" -ne 42 ]; then
            printf '%s: host C returned %s\n' "$label" "$status" >&2
            exit 1
        fi
        if [ "$label" = shallow ]; then
            grep -Fq 'return p->items[0]->value;' "$work/projection.c"
        fi
    done <<'CASES'
nested||const struct Item *const *q = p->nested; return q[0]->value;
array||const struct Item *const *q = p->items; return q[0]->value;
address||const struct Item *const *q = &p->item; return q[0]->value;
argument|static int read(const struct Item *const *p) { return p[0]->value; }|return read(p->nested);
return|static const struct Item *const *read(const struct Node *p) { return p->nested; }|return read(p)[0]->value;
comparison||return p->nested == valid ? 42 : 1;
conditional||const struct Item *const *q = p->item ? p->nested : valid; return q[0]->value;
conditional_fields||const struct Item *const *q = p->item ? p->nested : p->nested; return q[0]->value;
shallow||return p->items[0]->value;
CASES
fi
