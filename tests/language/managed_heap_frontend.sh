#!/bin/sh
set -eu

ccx=$1
target=$2
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

reject()
{
    printf 'module tests.invalid;\n%s\n' "$3" > "$tmp/invalid.ccx"
    if "$ccx" --target="$target" --emit=ir "$tmp/invalid.ccx" -o "$tmp/invalid.ir" 2>"$tmp/error"; then
        printf 'expected rejection: %s\n' "$3" >&2
        exit 1
    fi
    if ! grep -Fxq "$tmp/invalid.ccx:$1: $2" "$tmp/error"; then
        printf 'expected diagnostic at %s: %s\n' "$1" "$2" >&2
        cat "$tmp/error" >&2
        exit 1
    fi
    test ! -e "$tmp/invalid.ir"
}

reject 2:27 'heap allocation size is out of range' \
    'int main(void) { heap int data[-1]; return 0; }'
reject 2:43 'expected integer constant expression: n' \
    'int main(void) { int n = 2; heap int data[n] = {1}; return 0; }'
reject 2:27 'heap allocation initializer requires a positive bound' \
    'int main(void) { heap int data[0] = {0}; return 0; }'
reject 2:44 'too many array initializers' \
    'int main(void) { heap int data[2] = {1, 2, 3}; return 0; }'
reject 2:37 'heap allocation initializer requires braces' \
    'int main(void) { heap int data[2] = 42; return 0; }'
reject 2:56 'assignment requires a modifiable lvalue' \
    'int main(void) { heap const int data[2] = {1}; data[0] = 2; return 0; }'
reject 2:18 'unknown C identifier: shared' \
    'int main(void) { shared heap int data[2] = {1}; return 0; }'
reject 2:47 'negative heap subscript' \
    'int main(void) { heap int data[2]; return data[-1]; }'
reject 2:47 'heap subscript is out of bounds' \
    'int main(void) { heap int data[2]; return data[2]; }'
reject 2:77 'heap subscript is out of bounds' \
    'int main(void) { heap int data[2] = {1}; heap int copy[] = data; return copy[2]; }'
reject 2:77 'heap subscript is out of bounds' \
    'int main(void) { heap int data[2]; heap int copy[]; copy = data; return copy[2]; }'
reject 2:70 'span subscript is out of bounds' \
    'int main(void) { int data[2] = {0}; span int view = data; return view[2]; }'
reject 2:54 'span subrange is out of bounds' \
    'int main(void) { int data[2] = {0}; return span_size(span_sub(data, 3, 0)); }'
reject 2:54 'span subrange is out of bounds' \
    'int main(void) { int data[2] = {0}; return span_size(span_sub(data, 1, 2)); }'
reject 2:44 'negative span subrange bound' \
    'int read(span int data) { return span_size(span_sub(data, 0, -1)); }'
reject 2:51 'heap assignment requires a compatible element type' \
    'int main(void) { heap const int data[2]; heap int copy[] = data; return 0; }'
reject 2:55 'weak heap requires a named owner' \
    'heap int[] make(void); int main(void) { weak heap int data[] = make(); return 0; }'
reject 2:32 'weak heap cannot allocate storage' \
    'int main(void) { weak heap int data[2]; return 0; }'
reject 2:51 'weak heap must be promoted before accessing elements' \
    'int main(void) { weak heap int data[]; return data[0]; }'
reject 2:45 'cannot take the address of a managed object or element' \
    'int main(void) { heap int data[1]; int *p = &data[0]; return *p; }'
reject 2:1 'reserved heap runtime symbol: __ccx_heap_data' \
    'extern "C" void *__ccx_heap_data(unsigned long long handle);'
reject 2:1 'reserved heap runtime symbol: __ccx_heap_at' \
    'extern "C" void *__ccx_heap_at(unsigned long long handle, unsigned long long index);'
reject 2:18 'goto skips managed initialization: next' \
    'int main(void) { goto next; heap int data[1]; next: return 0; }'
reject 2:49 'switch label skips managed initialization' \
    'int main(void) { switch (1) { heap int data[1]; case 1: return 1; } return 0; }'
reject 2:99 'switch label skips managed initialization' \
    'struct Owner { heap int data[]; }; int main(void) { switch (1) { typedef struct Owner T; T owner; case 1: return 1; } return 0; }'
reject 2:86 'heap owner is borrowed by a local span: view' \
    'heap int[] make(void); int main(void) { heap int data[1]; span int view = data; data = make(); return 0; }'
reject 2:28 'span element types or qualifiers do not match' \
    'int main(void) { span char view = "ccx"; return 0; }'
reject 2:28 'span element types or qualifiers do not match' \
    'int main(void) { span char view = span_sub(("ccx"), 0, 1); return 0; }'
reject 2:1 'span parameter is not part of the C ABI' \
    'extern "C" int native(span int view);'
reject 2:82 'managed structure requires a matching owning return value' \
    'struct Owner { heap int data[]; }; int main(void) { struct Owner x; struct Owner y = x; return 0; }'
reject 2:44 'managed owners cannot be parameters' \
    'struct Owner { heap int data[]; }; int use(struct Owner owner);'
reject 2:55 'arrays of managed structures require heap storage' \
    'struct Owner { heap int data[]; }; struct Owner owners[2];'
reject 2:15 'union cannot contain a managed field: data' \
    'union Owner { heap int data[]; int ordinary; };'
reject 2:82 'cannot take the address of a managed object or element' \
    'struct Owner { heap int data[]; }; int main(void) { struct Owner x; return (bool)&x; }'
reject 2:75 'raw pointer to a managed structure is not allowed: ccx.module.tests.invalid.Owner' \
    'struct Owner; typedef struct Owner *Raw; struct Owner { heap int data[]; };'
reject 2:53 'goto skips managed initialization: next' \
    'struct Owner { heap int data[]; }; int main(void) { goto next; struct Owner x; next: return 0; }'
reject 2:5 'keyword cannot be used as an identifier: foreach' \
    'int foreach;'
reject 2:48 'foreach requires a span or a strong heap owner' \
    'int main(void) { int data[1]; foreach (item in data) {} return 0; }'
reject 2:57 'foreach requires a span or a strong heap owner' \
    'int main(void) { weak heap int data[]; foreach (item in data) {} return 0; }'
reject 2:66 'assignment requires a modifiable lvalue' \
    'int main(void) { heap int data[1]; foreach (i, item in data) { i = 0; } return 0; }'
reject 2:72 'assignment requires a modifiable lvalue' \
    'int main(void) { heap const int data[1]; foreach (item in data) { item = 1; } return 0; }'
reject 2:70 'cannot take the address of a managed object or element' \
    'int main(void) { heap int data[1]; foreach (item in data) { int *p = &item; } return 0; }'
reject 2:65 'heap owner is borrowed by foreach' \
    'heap int[] f(void) { heap int data[1]; foreach (item in data) { return data; } return data; }'
reject 2:53 'goto skips managed initialization: inside' \
    'int main(void) { int data[1]; span int view = data; goto inside; foreach (item in view) { inside: return item; } return 0; }'
reject 2:91 'switch label skips managed initialization' \
    'int main(void) { int data[1]; span int view = data; switch (1) { foreach (item in view) { case 1: return item; } } return 0; }'

reject 2:71 'managed structure cannot refer to itself in its initializer: x' \
    'struct Owner { heap int data[]; }; int main(void) { struct Owner x = {x.data}; return 0; }'
reject 2:89 'managed structure cannot refer to itself in its initializer: x' \
    'struct Owner { heap int data[]; }; int main(void) { struct Owner x; { struct Owner x = {x.data}; } return 0; }'
reject 2:81 'cannot transfer ownership out of a borrowed element' \
    'struct Entry { heap int data[]; }; heap int[] take(span struct Entry entries) { return entries[0].data; }'
reject 2:51 'heap return requires the declared heap type' \
    'heap int[] take(void) { weak heap int observer[]; return observer; }'
reject 2:37 'span requires a stable array or heap owner' \
    'int main(void) { int a[2]; span int v = *(int (*)[64])&a; return span_size(v); }'
reject 2:37 'span requires a stable array or heap owner' \
    'int main(void) { int a[2]; span int v = ((int (*)[64])&a)[0]; return span_size(v); }'
reject 2:86 'foreach requires a span or a strong heap owner' \
    'struct R { int values[64]; }; struct R make(void); int main(void) { foreach (item in make().values) { return item; } return 0; }'
reject 2:78 'span requires a stable array or heap owner' \
    'struct R { int values[64]; }; struct R make(void); int main(void) { span int v = make().values; return v[0]; }'
reject 2:67 'span requires a stable array or heap owner' \
    'struct R { int values[64]; }; int main(void) { int a[2]; span int v = ((struct R *)&a)->values; return span_size(v); }'
reject 2:99 'managed structure cannot refer to itself in its initializer: x' \
    'struct Owner { unsigned long bytes; heap int data[]; }; int main(void) { struct Owner x = {sizeof x}; return 0; }'
reject 2:36 'heap list initializer requires an explicit length [n]' \
    'int main(void) { heap int data[] = {1}; return 0; }'
reject 2:40 'heap allocation requires a length between brackets' \
    'int main(void) { heap int data[] = int[]; return 0; }'
reject 2:37 'heap allocation must use the destination element type' \
    'int main(void) { heap long data[] = int[1]; return 0; }'
reject 2:36 'heap allocation must use the destination element type' \
    'int main(void) { heap int data[] = const int[1]; return 0; }'
reject 2:42 'weak heap cannot allocate storage' \
    'int main(void) { weak heap int watch[] = int[1]; return 0; }'
reject 2:25 'heap array allocation requires an owning heap destination' \
    'int main(void) { return int[1]; }'
reject 2:87 'heap array element cannot decay to a pointer' \
    'struct Item { int data[2]; }; export int *use(heap struct Item items[]) { return items[0].data; }'
reject 2:29 'heap allocation is only allowed in a local declaration' \
    'struct Owner { heap int data[2]; };'
reject 2:29 'write [] after a heap variable or field name' \
    'int main(void) { heap int[] data; return 0; }'
reject 2:16 'write [] before the function name for a heap return' \
    'heap int make[](void);'
reject 2:33 'heap allocation is only allowed in a local declaration' \
    'struct Holder { heap int (*slot)[]; };'
reject 2:25 'heap allocation is only allowed in a local declaration' \
    'int use(heap int (*slot)[]);'
reject 2:38 'heap allocation is only allowed in a local declaration' \
    'struct Holder { weak heap int (*slot)[]; };'
reject 2:27 'heap allocation is only allowed in a local declaration' \
    'int use(heap int[] (*slot)[]);'
reject 2:61 'expected a visible heap element type (use a typedef or a declared tag): Node' \
    'struct Node { int value; }; int Node; int main(void) { heap Node data[]; return Node; }'
reject 2:80 'expected a visible heap element type (use a typedef or a declared tag): Node' \
    'struct Node { int value; }; int Node(void) { return 7; } int main(void) { heap Node data[]; return Node(); }'
reject 2:17 'expected a visible heap element type (use a typedef or a declared tag): B' \
    'struct A { heap B kids[]; }; struct B { int value; };'
reject 2:23 'expected a visible heap element type (use a typedef or a declared tag): Foo' \
    'int main(void) { heap Foo a; return 0; }'
reject 2:44 'expected a visible heap element type (use a typedef or a declared tag): Kind' \
    'enum Kind { first }; int main(void) { heap Kind k[]; return 0; }'
reject 2:27 'span requires a stable array or heap owner' \
    'int main(void) { span int view = nullptr; return 0; }'
reject 2:48 'span requires a stable array or heap owner' \
    'int main(void) { int a[2] = {20, 22}; span int v = *&a; return v[0]; }'
reject 2:81 'span requires a stable array or heap owner' \
    'struct R { int values[2]; }; int main(void) { struct R r = {{20, 22}}; span int v = (&r)->values; return v[0]; }'

reject 2:27 'single heap object requires a struct or union; use an ordinary variable or add [] for a heap group' \
    'int main(void) { heap int data; return 0; }'
reject 2:29 'single heap object requires a struct or union; use an ordinary variable or add [] for a heap group' \
    'struct Box { weak heap bool flag; };'
reject 2:10 'single heap object requires a struct or union; use an ordinary variable or add [] for a heap group' \
    'heap int make(void);'
reject 2:52 'single heap object requires a struct or union; use an ordinary variable or add [] for a heap group' \
    'enum Tag { first }; int main(void) { heap enum Tag tag; return 0; }'
reject 2:53 'single heap object requires a struct or union; use an ordinary variable or add [] for a heap group' \
    'typedef int *Pointer; int main(void) { heap Pointer data; return 0; }'
reject 2:83 'member access on an empty heap reference' \
    'struct Item { int value; }; int main(void) { heap Item item = nullptr; return item.value; }'
reject 2:50 'heap subscript is out of bounds' \
    'int use(int index) { heap int data[]; return data[index]; }'
reject 2:73 'a single heap object cannot be indexed; access its members with .' \
    'struct Item { int value; }; int main(void) { heap Item item; return item[0].value; }'
reject 2:78 'a heap group requires [i].member' \
    'struct Item { int value; }; int main(void) { heap Item group[1]; return group.value; }'
reject 2:73 'access the members of a single heap object with .' \
    'struct Item { int value; }; int main(void) { heap Item item; return item->value; }'
reject 2:43 'access a heap group with [i]' \
    'int main(void) { heap int data[1]; return *data; }'
reject 2:70 'access the members of a single heap object with .' \
    'struct Item { int value; }; int main(void) { heap Item item; return (*item).value; }'
reject 2:78 'weak heap must be promoted before accessing members' \
    'struct Item { int value; }; int main(void) { weak heap Item item; return item.value; }'
reject 2:82 'foreach requires a heap group; use [] for the group or borrow the object as a span' \
    'struct Item { int value; }; int main(void) { heap Item item; foreach (element in item) {} return 0; }'
reject 2:72 'heap assignment cannot mix a single object and a group; match the source and destination []' \
    'struct Item { int value; }; int main(void) { heap Item item; heap Item group[] = item; return 0; }'
reject 2:91 'heap assignment cannot mix a single object and a group; match the source and destination []' \
    'struct Item { int value; }; int main(void) { heap Item item; weak heap Item group[]; item = group; return 0; }'
reject 2:70 'heap return cannot mix a single object and a group; match the return type'\''s []' \
    'struct Item { int value; }; heap Item[] make(void) { heap Item item; return item; }'
reject 2:63 'heap group allocation requires a destination with []; use T{} for one object' \
    'struct Item { int value; }; int main(void) { heap Item item = Item[1]; return 0; }'
reject 2:66 'heap object allocation requires a destination without []; use T[n] for a group' \
    'struct Item { int value; }; int main(void) { heap Item group[] = Item{}; return 0; }'
reject 2:61 'weak heap cannot allocate storage; initialize from a named owner' \
    'struct Item { int value; }; int main(void) { weak heap Item item = {1}; return 0; }'
reject 2:53 'heap object allocation requires an owning heap destination' \
    'struct Item { int value; }; int main(void) { return Item{}.value; }'
reject 2:46 'goto skips managed initialization: next' \
    'struct Item { int value; }; int main(void) { goto next; heap Item item; next: return 0; }'
reject 2:75 'switch label skips managed initialization' \
    'struct Item { int value; }; int main(void) { switch (1) { heap Item item; case 1: return 1; } return 0; }'

reject 2:45 'heap object allocation requires a complete type; write = nullptr for an empty reference' \
    'struct Opaque; int main(void) { heap Opaque missing; return 0; }'

cat > "$tmp/tags.ccx" <<'EOF'
module tests.tags;
struct Private { int value; };
EOF
cat > "$tmp/imported.ccx" <<'EOF'
module tests.use_tags;
import tests.tags as tags;
int main(void) { heap tags::Private data[]; return 0; }
EOF
cat > "$tmp/imported.build" <<EOF
target targets/$target.target
module tests.tags $tmp/tags.ccx
module tests.use_tags $tmp/imported.ccx
entry tests.use_tags
EOF
if "$ccx" build "$tmp/imported.build" --emit=obj -o "$tmp/imported.o" 2>"$tmp/error"; then
    printf 'expected rejection: private imported heap tag\n' >&2
    exit 1
fi
if ! grep -Fxq "$tmp/imported.ccx:3:23: expected a visible heap element type (use a typedef or a declared tag): Private" "$tmp/error"; then
    cat "$tmp/error" >&2
    exit 1
fi
test ! -e "$tmp/imported.o"

printf 'module tests.single_heap; int main(void) { heap int a[1] = {42}; return a[0]; }\n' > "$tmp/single.ccx"
if "$ccx" --target="$target" --emit=exe "$tmp/single.ccx" -o "$tmp/single" 2>"$tmp/error"; then
    printf 'expected a missing heap runtime diagnostic\n' >&2
    exit 1
fi
grep -Fxq "$tmp/single.ccx:1:53: heap operations require ccx build with a manifest linking runtime.heap_abi and an allocator: __ccx_heap_allocate_fields" "$tmp/error"
test ! -e "$tmp/single"
"$ccx" --target="$target" --emit=obj "$tmp/single.ccx" -o "$tmp/single.o"

cat > "$tmp/parameter-cleanup.ccx" <<'SOURCE'
module tests.parameter_cleanup;
export struct Node { int value; };
export void finish(heap Node node)
{
}
SOURCE
"$ccx" --target="$target" --emit=ir --ir-meta=all "$tmp/parameter-cleanup.ccx" -o "$tmp/parameter-cleanup.ir"
origin=$(sed -n 's/^  heap\.release .* !origin(\(![0-9][0-9]*\))$/\1/p' "$tmp/parameter-cleanup.ir")
test -n "$origin"
grep -F "$origin = distinct src.operation " "$tmp/parameter-cleanup.ir" | grep -Fq "loc: \"$tmp/parameter-cleanup.ccx\":5:1,"
"$ccx" --target="$target" --emit=obj --meta-map="$tmp/parameter-cleanup.map" \
    "$tmp/parameter-cleanup.ccx" -o "$tmp/parameter-cleanup.o"
grep -Fxq 'ccx-meta-map 1' "$tmp/parameter-cleanup.map"
grep -Eq '^[0-9].* 5 1$' "$tmp/parameter-cleanup.map"
printf 'ccx-profile 1\ntarget %s\nsha256 x"%064d"\n' "$target" 0 > "$tmp/parameter-cleanup.profile"
"$ccx" --target="$target" --emit=obj --profile="$tmp/parameter-cleanup.profile" \
    "$tmp/parameter-cleanup.ccx" -o "$tmp/parameter-cleanup-profile.o"
if "$ccx" --target="$target" --emit=exe "$tmp/parameter-cleanup.ccx" -o "$tmp/parameter-cleanup" 2>"$tmp/error"; then
    printf 'expected a missing heap runtime diagnostic for the parameter cleanup\n' >&2
    exit 1
fi
grep -Fxq "$tmp/parameter-cleanup.ccx:5:1: heap operations require ccx build with a manifest linking runtime.heap_abi and an allocator: __ccx_heap_release" "$tmp/error"
test ! -e "$tmp/parameter-cleanup"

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
if grep -Fq ' = heap.at ' "$tmp/foreach-current.ir"; then
    printf 'current foreach element must reuse its checked address\n' >&2
    exit 1
fi
sed -n '/@ccx.module.tests.foreach_ir.sum_checked(/,/^}/p' "$tmp/foreach-ir.ir" > "$tmp/foreach-checked.ir"
test "$(grep -Fc 'cmp lt.u i64' "$tmp/foreach-checked.ir")" -eq 3
test "$(grep -c '^  unreachable$' "$tmp/foreach-checked.ir")" -eq 2
sed -n '/@ccx.module.tests.foreach_ir.sum_span(/,/^}/p' "$tmp/foreach-ir.ir" > "$tmp/foreach-span.ir"
test "$(grep -Fc 'cmp lt.u i64' "$tmp/foreach-span.ir")" -eq 1
if grep -Fq 'unreachable' "$tmp/foreach-span.ir"; then
    printf 'current foreach span element must reuse its loop check\n' >&2
    exit 1
fi

# Heap parameters have a reference shape and require a direct CCX ABI call.
reject 2:7 'single heap parameter requires a struct or union; use T name for a value or span T name or heap T name[] for a group' \
    'int f(heap int n);'
reject 2:7 'single heap parameter requires a struct or union; use T name for a value or span T name or heap T name[] for a group' \
    'int f(heap const int n);'
reject 2:7 'single heap parameter requires a struct or union; use T name for a value or span T name or heap T name[] for a group' \
    'int f(weak heap int n);'
reject 2:28 'single heap parameter requires a struct or union; use T name for a value or span T name or heap T name[] for a group' \
    'typedef int *IntPtr; int f(heap IntPtr n);'
reject 2:24 'single heap parameter requires a struct or union; use T name for a value or span T name or heap T name[] for a group' \
    'enum Kind { k }; int f(heap enum Kind n);'
reject 2:7 'single heap parameter requires a struct or union; use T name for a value or span T name or heap T name[] for a group' \
    'int f(heap bool n);'
reject 2:18 'heap group parameter uses [] without a length' \
    'int f(heap int n[2]);'
reject 2:20 'write [] after a heap variable or field name' \
    'void f(heap int[] m);'
reject 2:1 'heap parameter is not part of the C ABI' \
    'extern "C" int f(heap int n[]);'
reject 2:35 'heap parameter requires a direct function' \
    'typedef int (*Visit)(heap int n[]);'
reject 2:1 'parameter name required in definition: ccx.module.tests.invalid.f' \
    'int f(heap int[]) { return 0; }'

# Read-only paths cannot write members, elements or reference slots.
reject 2:65 'assignment requires a modifiable lvalue' \
    'struct Node { int value; }; void f(heap const Node n) { n.value = 1; }'
reject 2:91 'assignment requires a modifiable lvalue' \
    'struct Node { heap Node next; int value; }; void f(heap const Node n) { n.next.next.value = 1; }'
reject 2:69 'assignment requires a modifiable lvalue' \
    'struct Node { heap Node next; }; void f(heap const Node n) { n.next = n.next.next; }'
reject 2:73 'assignment requires a modifiable lvalue' \
    'struct Node { heap int data[]; }; void f(heap const Node n) { n.data[0] = n.data[1]; }'
reject 2:82 'assignment requires a modifiable lvalue' \
    'struct Node { heap Node children[]; }; void f(heap const Node n) { n.children[0] = n.children[1]; }'
reject 2:110 'assignment requires a modifiable lvalue' \
    'struct Leaf { int value; }; struct Node { heap Leaf children[]; }; void f(heap const Node n) { n.children[0] = n.children[1]; }'
reject 2:69 'assignment requires a modifiable lvalue' \
    'struct Node { heap Node next; }; void f(heap const Node n) { n.next = nullptr; }'
reject 2:79 'assignment requires a modifiable lvalue' \
    'struct Node { heap Node children[]; }; void f(heap const Node n) { n.children = Node[2]; }'
reject 2:65 'assignment requires a modifiable lvalue' \
    'struct Node { int value; }; void f(heap const Node n) { n.value += 1; }'
reject 2:57 'increment requires a modifiable integer or pointer object' \
    'struct Node { int value; }; void f(heap const Node n) { ++n.value; }'

# Copying, borrowing, promoting and calling preserve read-only access.
reject 2:72 'heap assignment requires a compatible element type' \
    'struct Node { heap Node next; }; void f(heap const Node n) { heap Node child = n.next; }'
reject 2:82 'heap assignment requires a compatible element type' \
    'struct Node { heap Node next; }; void f(heap Node a, heap const Node b) { a.next = b.next; }'
reject 2:72 'heap assignment requires a compatible element type' \
    'struct Node { int value; }; void f(weak heap const Node n) { heap Node original = n; }'
reject 2:68 'span element types or qualifiers do not match' \
    'struct Node { int data[2]; }; void f(heap const Node n) { span int view = n.data; }'
reject 2:113 'assignment requires a modifiable lvalue' \
    'struct Node { heap Node next; int value; }; void f(heap const Node nodes[]) { foreach (n in nodes) n.next.value = 1; }'
reject 2:104 'assignment requires a modifiable lvalue' \
    'struct Node { heap Node next; int value; }; void f(span const struct Node nodes) { nodes[0].next.value = 1; }'
reject 2:99 'assignment requires a modifiable lvalue' \
    'struct Node { heap Node next; int value; }; void f(void) { const struct Node n = {}; n.next.value = 1; }'
reject 2:70 'heap return requires the declared heap type' \
    'struct Node { heap Node next; }; heap Node leak(heap const Node n) { return n.next; }'
reject 2:88 "read-only heap argument cannot satisfy mutable parameter: ccx.module.tests.invalid.clear requires a mutable heap argument at $tmp/invalid.ccx:2:29" \
    'struct Node { int value; }; void clear(heap Node n); void f(heap const Node n) { clear(n); }'
reject 2:45 'assignment requires a modifiable lvalue' \
    'void f(heap const int values[]) { values[0] = 1; }'
reject 2:115 'cannot remove const from a managed structure' \
    'struct Node { int value; }; struct Box { heap Node node; }; struct Box f(heap Node n) { const struct Box b = {n}; return b; }'
reject 2:115 'cannot remove const from a managed structure' \
    'struct Node { int value; }; struct Box { heap Node node; }; const struct Box box(void); void f(void) { struct Box b = box(); }'
reject 2:106 'heap assignment requires a compatible element type' \
    'struct Node { int value; }; struct Box { heap Node node; }; void f(heap const Node n) { const struct Box b = {n}; }'

cat > "$tmp/heap_call_const.ccx" <<'SOURCE'
module tests.heap_call_const;
import tests.heap_parameters_lib as lib;
void reject_const(heap const lib::Node node)
{
    lib::unlink(node);
}
SOURCE
printf 'target targets/%s.target\nmodule tests.heap_parameters_lib tests/language/heap_parameters_lib.ccx\nmodule tests.heap_call_const %s/heap_call_const.ccx\nentry tests.heap_call_const\n' \
    "$target" "$tmp" > "$tmp/heap_call_const.build"
if "$ccx" build "$tmp/heap_call_const.build" --emit=host-c -o "$tmp/heap_call_const.c" 2>"$tmp/error"; then
    printf '%s\n' 'expected rejection when passing a const heap reference across modules' >&2
    exit 1
fi
mutation=$(awk '/parent.next = nullptr;/ { line = NR } END { print line }' tests/language/heap_parameters_lib.ccx)
grep -Fxq "$tmp/heap_call_const.ccx:5:17: read-only heap argument cannot satisfy mutable parameter: ccx.module.tests.heap_parameters_lib.unlink requires a mutable heap argument at tests/language/heap_parameters_lib.ccx:$mutation:17" "$tmp/error"
test ! -e "$tmp/heap_call_const.c"


reject_inferred()
{
    printf 'module tests.inference;\n%s\n%s\n' "$1" "$2" > "$tmp/inference.ccx"
    if "$ccx" --target="$target" --emit=ir "$tmp/inference.ccx" -o "$tmp/inference.ir" 2>"$tmp/error"; then
        printf 'expected inference rejection: %s\n%s\n' "$1" "$2" >&2
        exit 1
    fi
    if ! grep -Eq "^$tmp/inference.ccx:3:[0-9]+: $3" "$tmp/error"; then
        cat "$tmp/error" >&2
        exit 1
    fi
    test ! -e "$tmp/inference.ir"
}

requires_mutable()
{
    reject_inferred "$1" "$2" 'read-only heap argument cannot satisfy mutable parameter'
}

requires_mutable \
    'struct Node { int value; }; void clear(heap Node node) { node.value = 0; }' \
    'void call(heap const Node node) { clear(node); }'
requires_mutable \
    'struct Node { heap Node next; }; void deep(heap Node node) { node.next.next = node.next; }' \
    'void call(heap const Node node) { deep(node); }'
requires_mutable \
    'struct Node { heap int values[]; }; void reset(heap Node node) { node.values[0] += node.values[1]; }' \
    'void call(heap const Node node) { reset(node); }'
requires_mutable \
    'struct Pair { int x, y; }; void copy(heap Pair values[]) { values[0] = values[1]; }' \
    'void call(heap const Pair values[]) { copy(values); }'
requires_mutable \
    'struct Node { heap Node next; }; void reset(heap Node node) { node.next = Node{}; }' \
    'void call(heap const Node node) { reset(node); }'
requires_mutable \
    'struct Node { int value; }; void late(heap Node node) { heap Node x = nullptr; heap Node y = nullptr; for (int i = 0; i < 3; ++i) { if (x) x.value++; x = y; y = node; } }' \
    'void call(heap const Node node) { late(node); }'
requires_mutable \
    'struct Node { int value; }; struct Box { heap Node node; }; struct Box wrap(heap Node node) { struct Box b = {node}; return b; }' \
    'void call(heap const Node node) { struct Box b = wrap(node); }'
requires_mutable \
    'struct Node { int value; }; struct Box { weak heap Node node; }; void wrap(heap Node node) { const struct Box b = {node}; }' \
    'void call(heap const Node node) { wrap(node); }'
requires_mutable \
    'struct Node { int value; heap Node next; }; heap Node shallow(heap Node node) { return Node{node.value, node.next}; }' \
    'void call(heap const Node node) { heap Node copy = shallow(node); }'
requires_mutable \
    'struct Node { int value; }; void clear(weak heap Node ref) { heap Node n = ref; if (n) n.value = 0; }' \
    'void call(weak heap const Node ref) { clear(ref); }'
requires_mutable \
    'void borrow(heap int data[]) { span int view = data; }' \
    'void call(heap const int data[]) { borrow(data); }'
requires_mutable \
    'void change(heap int data[]) { foreach (item in data) ++item; }' \
    'void call(heap const int data[]) { change(data); }'
requires_mutable \
    'struct Node { int value; }; void missing(heap Node);' \
    'void call(heap const Node node) { missing(node); }'
requires_mutable \
    'struct Node { int value; }; void second(heap Node n, int d); void first(heap Node n, int d) { if (d) second(n, d - 1); } void second(heap Node n, int d) { if (d) first(n, d - 1); else n.value = 0; }' \
    'void call(heap const Node node) { first(node, 2); }'
requires_mutable \
    'struct Big { int a[40]; }; struct Node { struct Big data; }; void change(heap Node node) { struct Big value = {}; node.data = value; }' \
    'export void call(heap const Node node) { change(node); }'
requires_mutable \
    'union Data { int integer; char bytes[4]; }; struct Node { union Data data; }; void change(heap Node node) { union Data value = {}; node.data = value; }' \
    'export void call(heap const Node node) { change(node); }'
requires_mutable \
    'struct Node { int value; }; struct Box { heap Node child; }; struct Outer { struct Box box; }; struct Box make(void) { struct Box b = {}; return b; } void change(heap Outer outer) { outer.box = make(); }' \
    'export void call(heap const Outer outer) { change(outer); }'
requires_mutable \
    'struct Node { int items[4]; }; void change(heap Node node) { node.items[1] = 1; }' \
    'export void call(heap const Node node) { change(node); }'
requires_mutable \
    'struct Node { int value; }; void change(heap Node nodes[]) { span_sub(nodes, 0, 1)[0].value = 1; }' \
    'export void call(heap const Node nodes[]) { change(nodes); }'
requires_mutable \
    'struct Node { int value; }; void change(heap Node nodes[]) { foreach (item in span_sub(nodes, 0, 1)) item.value = 1; }' \
    'export void call(heap const Node nodes[]) { change(nodes); }'
requires_mutable \
    'struct Node { int items[4]; }; void change(heap Node node) { span_sub(node.items, 0, 2)[0] = 1; }' \
    'export void call(heap const Node node) { change(node); }'
reject_inferred \
    'struct Node { int value; }; struct Editor { int value; }; impl Editor { void clear_value(heap Node node) { node.value = 0; } }' \
    'export void call(heap const Node node) { struct Editor editor = {}; editor.clear_value(node); }' \
    'read-only heap argument cannot satisfy mutable parameter: clear_value requires a mutable heap argument'
reject_inferred \
    'struct Node { heap Node next; }; heap Node find(heap Node node) { heap Node local = node; return local.next; } heap Node forward(heap Node n) { return find(n); }' \
    'void call(heap const Node node) { heap Node result = forward(node); }' \
    'cannot use a read-only heap result as mutable'
reject_inferred \
    'struct Node { int value; }; heap Node select(heap Node a, heap Node b, int pick) { if (pick) return a; return b; }' \
    'void call(heap Node a, heap const Node b) { heap Node result = select(a, b, 1); }' \
    'cannot use a read-only heap result as mutable'
reject_inferred \
    'struct Box { heap int data[]; }; struct Node { struct Box box; };' \
    'void call(heap Node node) { struct Box copy = node.box; }' \
    'managed structure requires a matching owning return value'

requires_mutable \
    'struct Node { int value; }; int clear(heap Node node) { return node.value = 0; } heap Node identity(heap Node node) { return node; }' \
    'int call(heap const Node node) { return sizeof(clear(identity(node))); }'

# Rebuild only the provider, then check when its importer is reused.
cat > "$tmp/effects.ccx" <<'SOURCE'
module tests.effects;
export struct Cell { int value; };
export int read(heap Cell cell);
export heap Cell make(heap Cell cell);
SOURCE

write_effects()
{
    cat > "$tmp/effects-body.ccx" <<SOURCE
module tests.effects;
export int read(heap Cell cell)
{
    $1
}
export heap Cell make(heap Cell cell)
{
    $2
}
SOURCE
}

write_importer()
{
    cat > "$tmp/importer.ccx" <<SOURCE
module tests.importer;
import tests.effects as lib;
extern "C" void *__ccx_heap_resize(void *old, unsigned long long bytes) { return nullptr; }
int main(void)
{
    heap lib::Cell owner = nullptr;
    heap const lib::Cell readonly = owner;
    heap lib::Cell other = lib::make($1);
    return lib::read($1);
}
SOURCE
}

cat > "$tmp/effects.build" <<MANIFEST
target targets/$target.target
module runtime.managed_heap runtime/managed_heap.ccx
module runtime.heap_clear runtime/heap_clear.ccx
module runtime.heap_abi runtime/heap_abi.ccx
module tests.effects $tmp/effects.ccx
module-part tests.effects $tmp/effects-body.ccx
module tests.importer $tmp/importer.ccx
link runtime.heap_abi
entry tests.importer
MANIFEST

build_effects()
{
    "$ccx" build "$tmp/effects.build" --cache-dir="$tmp/effects-cache" \
        --stats="$tmp/effects.stats" "$@"
}

write_effects 'return cell.value;' 'return Cell{cell.value};'
write_importer readonly
build_effects -O0 -o "$tmp/effects-cold"
build_effects -O0 -o "$tmp/effects-warm"
grep -Fxq 'reused 5' "$tmp/effects.stats"
cmp "$tmp/effects-cold" "$tmp/effects-warm"
write_effects 'return cell.value + 1;' 'return Cell{cell.value};'
build_effects -O0 -o "$tmp/effects-warm"
grep -Fxq 'reused 4' "$tmp/effects.stats"

write_effects 'cell.value = 0; return cell.value;' 'return Cell{cell.value};'
if build_effects -O0 -o "$tmp/effects-rejected" 2>"$tmp/error"; then
    printf 'cache reused an importer after a parameter became mutable\n' >&2
    exit 1
fi
mutable_error="$tmp/importer.ccx:9:22: read-only heap argument cannot satisfy mutable parameter: ccx.module.tests.effects.read requires a mutable heap argument at $tmp/effects-body.ccx:4:16"
grep -Fxq "$mutable_error" "$tmp/error"
test ! -e "$tmp/effects-rejected"
write_importer owner
build_effects -O0 -o "$tmp/effects-mutable"
write_importer readonly
if build_effects -O0 -o "$tmp/effects-rejected" 2>"$tmp/error"; then
    printf 'cached provider lost the mutable requirement\n' >&2
    exit 1
fi
grep -Fxq "$mutable_error" "$tmp/error"
test ! -e "$tmp/effects-rejected"

write_effects 'return cell.value;' 'return cell;'
if build_effects -O0 -o "$tmp/effects-rejected" 2>"$tmp/error"; then
    printf 'cache reused an importer after the return became dependent on the argument\n' >&2
    exit 1
fi
grep -Fxq "$tmp/importer.ccx:8:20: cannot use a read-only heap result as mutable" "$tmp/error"
test ! -e "$tmp/effects-rejected"
