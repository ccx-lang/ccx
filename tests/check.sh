#!/bin/sh
set -eu

ccx=$1
. tests/runner.sh
sh tests/test_source.sh "$ccx"
sh tests/module_parts.sh "$ccx"
sh tests/typedef_labels.sh "$ccx"
sh tests/pointer_field_const.sh "$ccx"
sh tests/source_usage.sh "$ccx"
python3 tests/frontend_diagnostics.py "$ccx"
python3 tests/type_diagnostic_cache.py "$ccx"
sh tests/language/managed_heap_interface.sh "$ccx"
python3 tests/file_diagnostics.py "$ccx"
sh tests/copy_order.sh "$ccx"
sh tests/aggregate_temporaries.sh "$ccx"
sh tests/aggregate_words.sh "$ccx"
sh tests/host_c_empty_initializers.sh "$ccx"
sh tests/named_field_initializers.sh "$ccx"
sh tests/leaf_registers.sh "$ccx" aarch64-linux-lp64
sh tests/call_registers.sh "$ccx" aarch64-linux-lp64
sh tests/riscv64_registers.sh "$ccx"
sh tests/compare_branches.sh "$ccx" aarch64-linux-lp64
python3 tests/compare_immediate.py "$ccx"
python3 tests/integer_extensions.py "$ccx"
python3 tests/logical_immediates.py "$ccx"
python3 tests/arithmetic_immediates.py "$ccx"
python3 tests/indexed_memory.py "$ccx"
python3 tests/memory_offsets.py "$ccx"
python3 tests/zero_store.py "$ccx"
for branch_target in riscv64-linux-lp64 aarch64-linux-lp64 x86-64-linux-lp64; do
    sh tests/fallthrough.sh "$ccx" "$branch_target"
    sh tests/span_loop_versioning.sh "$ccx" "$branch_target"
    sh tests/import_inlining.sh "$ccx" "$branch_target"
    sh tests/heap_loop_hoist.sh "$ccx" "$branch_target"
    sh tests/integer_workloads.sh "$ccx" "$branch_target"
done
if find_linux_runner riscv64; then
    if [ -n "$linux_runner" ]; then
        sh tests/frontend_capacity.sh "$ccx" riscv64-linux-lp64 --run "$linux_runner"
    else
        sh tests/frontend_capacity.sh "$ccx" riscv64-linux-lp64 --run
    fi
else
    sh tests/frontend_capacity.sh "$ccx" riscv64-linux-lp64
fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

python3 tests/constant_array_bounds.py "$ccx" "$tmp/array-bounds"
for case in riscv64:riscv64-linux-lp64 aarch64:aarch64-linux-lp64 x86_64:x86-64-linux-lp64; do
    if find_linux_runner "${case%:*}"; then
        for opt in O0 O1; do
            ${linux_runner:+"$linux_runner"} "$tmp/array-bounds/${case#*:}-$opt"
        done
    fi
done
for case in arm64:aarch64-macos-lp64 x86_64:x86-64-macos-lp64; do
    if find_macos_runner "${case%:*}"; then
        for opt in O0 O1; do
            /usr/bin/arch "-${case%:*}" "$tmp/array-bounds/${case#*:}-$opt"
        done
    fi
done

sh tests/bare_elf.sh "$ccx"
sh tests/wasm.sh "$ccx" --compile-only
sh tests/ir_attributes.sh "$ccx"
python3 tests/meta_map.py "$ccx"
python3 tests/meta_profile.py "$ccx"
python3 tests/build_meta_map.py "$ccx"
python3 tests/macho_hot_loop.py "$ccx"
python3 tests/build_profile.py "$ccx"
python3 tests/object_meta_map.py "$ccx"
sh tests/ir_facts.sh "$ccx"

# Argument errors must retain their exit status and diagnostics before reading inputs or
# creating an output. The manifest and source below need not exist.
reject_arguments()
{
    expected_status=$1
    expected_message=$2
    shift 2
    status=0
    "$ccx" "$@" > "$tmp/arguments.out" 2> "$tmp/arguments.err" || status=$?
    if [ "$status" -ne "$expected_status" ] || ! grep -Fq -- "$expected_message" "$tmp/arguments.err"; then
        printf 'ccx %s returned %s\n' "$*" "$status" >&2
        cat "$tmp/arguments.out" "$tmp/arguments.err" >&2
        exit 1
    fi
    test ! -e "$tmp/arguments-rejected"
}
reject_arguments 1 'unsupported or duplicate argument: -o' missing.ccx -o
reject_arguments 1 'unsupported or duplicate argument: --emit=ir' missing.ccx --emit=obj --emit=ir -o "$tmp/arguments-rejected"
reject_arguments 1 'unsupported or duplicate argument: --target' missing.ccx --target riscv64-linux-lp64 -o "$tmp/arguments-rejected"
reject_arguments 1 'unsupported output format' missing.ccx --emit= -o "$tmp/arguments-rejected"
reject_arguments 1 'empty or duplicate bare ELF option: startup' missing.ccx --startup=none --startup=rv64.virt -o "$tmp/arguments-rejected"
reject_arguments 1 'empty or duplicate bare ELF option: memory-layout' missing.ccx --memory-layout= -o "$tmp/arguments-rejected"
reject_arguments 1 'unsupported optimization option; use -O0 or -O1: -O2' missing.ccx -O2 -o "$tmp/arguments-rejected"
reject_arguments 1 'duplicate optimization option: -O2' missing.ccx -O0 -O2 -o "$tmp/arguments-rejected"
reject_arguments 1 'usage: ccx build MANIFEST' build missing.build --emit=obj --emit=host-c -o "$tmp/arguments-rejected"
reject_arguments 1 'usage: ccx build MANIFEST' build missing.build --target-file= -o "$tmp/arguments-rejected"
reject_arguments 1 'usage: ccx build MANIFEST' build missing.build -o
reject_arguments 2 'usage: ccx test MANIFEST' test
reject_arguments 2 'unsupported or duplicate test option: --filter=' test missing.build --filter=
reject_arguments 2 'unsupported or duplicate test option: --min-mutation-score=1' \
    test missing.build --mutate --min-mutation-score=0 --min-mutation-score=1
reject_arguments 2 'mutation controls require --mutate execution' test missing.build --timeout-multiplier=0

# Compile one module without a manifest. It may import target modules only.
cat > "$tmp/single.ccx" <<'EOF'
module example.single;
import target.layout as layout;
static int twice(int value) { return value * 2; }
int main(void) { return layout::CHAR_BIT == 8 ? twice(21) : 1; }
EOF
"$ccx" --emit=exe "$tmp/single.ccx" -o "$tmp/single"
"$ccx" --input=module --target=riscv64-linux-lp64 --emit=ir "$tmp/single.ccx" -o "$tmp/single.ir"
"$ccx" -o "$tmp/single_reordered.ir" "$tmp/single.ccx" --emit=ir --target-file=targets/riscv64-linux-lp64.target
cmp "$tmp/single.ir" "$tmp/single_reordered.ir"
cp "$tmp/single.ccx" "$tmp/custom_suffix.c"
"$ccx" --input=module --emit=ir "$tmp/custom_suffix.c" -o "$tmp/custom_suffix.ir"
cmp "$tmp/single.ir" "$tmp/custom_suffix.ir"
"$ccx" --emit=exe "$tmp/single.ir" -o "$tmp/single_ir"
"$ccx" --emit=obj -O1 "$tmp/single.ccx" -o "$tmp/single.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/single.o" -o "$tmp/single_object"
"$ccx" --emit=exe --coverage-map="$tmp/single.map" "$tmp/single.ccx" -o "$tmp/single_covered"
# The coverage runtime calls main with the arguments that main of the program takes. Its declaration
# carries no ABI shape, so argv may have any pointer type.
printf 'module example.arguments;\nint main(int argc, void *argv) { return argc == 1 && argv ? 42 : 1; }\n' \
    > "$tmp/arguments.ccx"
for id in riscv64-linux-lp64 aarch64-linux-lp64 x86-64-linux-lp64 aarch64-macos-lp64 x86-64-macos-lp64; do
    "$ccx" --target=$id --emit=exe --coverage-map="$tmp/arguments-$id.map" "$tmp/arguments.ccx" -o "$tmp/arguments-$id"
done
single_reject()
{
    message=$1
    shift
    if "$ccx" --emit=exe "$@" -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -Fq "$message" "$tmp/error"
    test ! -e "$tmp/rejected"
}
printf 'module example.importer;\nimport example.single as single;\nint main(void) { return 0; }\n' > "$tmp/importer.ccx"
single_reject 'single-file compilation imports only target modules; use ccx build with a manifest' "$tmp/importer.ccx"
printf 'int main(void) { return 0; }\n' > "$tmp/headless.ccx"
single_reject 'expected token: module' "$tmp/headless.ccx"
printf 'module example.directive;\nint main(void) { return 0; }\n#define VALUE 42\n' > "$tmp/directive.ccx"
single_reject 'directive.ccx:3:1: module directives belong before the declarations in the import list' "$tmp/directive.ccx"
printf 'module target.own;\nint main(void) { return 0; }\n' > "$tmp/reserved.ccx"
single_reject 'module name reserved for target declarations' "$tmp/reserved.ccx"
printf 'module example.unused;\nstatic int unused(void) { return 1; }\nint main(void) { return 0; }\n' > "$tmp/unused.ccx"
single_reject 'unreferenced private definition: unused' "$tmp/unused.ccx"
# target.linux exists only on Linux targets, and a manifest cannot supply it or another target module.
printf 'module example.linux_only;\nimport target.linux as linux;\nint main(void) { return linux::SYS_EXIT > 0 ? 0 : 1; }\n' \
    > "$tmp/linux_only.ccx"
"$ccx" --emit=obj "$tmp/linux_only.ccx" -o "$tmp/linux_only.o"
single_reject 'target module requires a Linux target: target.linux' --target=aarch64-macos-lp64 "$tmp/linux_only.ccx"
printf 'module example.linux_only %s\nentry example.linux_only\n' "$tmp/linux_only.ccx" > "$tmp/linux_only.build"
if "$ccx" build "$tmp/linux_only.build" --target-file=targets/aarch64-macos-lp64.target -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -Fq 'target module requires a Linux target: target.linux' "$tmp/error"
test ! -e "$tmp/rejected"
printf 'module example.unknown_target;\nimport target.missing as missing;\nint main(void) { return 0; }\n' > "$tmp/unknown_target.ccx"
single_reject 'unknown imported module: target.missing' "$tmp/unknown_target.ccx"

# Compile modules in dependency order, whatever order the manifest lists them in.
sed -e '/^module app.main /d' -e '/^module util.counter /a\
module app.main tests/modules/main.ccx
' tests/modules/build.ccx > "$tmp/reordered.ccx"
"$ccx" build tests/modules/build.ccx -o "$tmp/modules"
"$ccx" build "$tmp/reordered.ccx" -o "$tmp/modules_reordered"
cmp "$tmp/modules" "$tmp/modules_reordered"
# C sources need a C compiler. Their objects link with --input=obj.
printf 'int main(void) { return 0; }\n' > "$tmp/legacy.c"
c_input_message='C sources are not compiled by ccx; compile them with a C compiler and link the object'
single_reject "$c_input_message: $tmp/legacy.c" "$tmp/legacy.c"
single_reject "$c_input_message: $tmp/single.ccx" --input=c "$tmp/single.ccx"
{ cat tests/modules/build.ccx; printf 'source %s\n' "$tmp/legacy.c"; } > "$tmp/mixed.ccx"
if "$ccx" build "$tmp/mixed.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
line=$(wc -l < "$tmp/mixed.ccx" | tr -d ' ')
grep -Fq "mixed.ccx:$line:1: manifest source was removed; compile C sources with a C compiler and link the objects" \
    "$tmp/error"
test ! -e "$tmp/rejected"
printf 'target targets/riscv64-linux-lp64.target\n' > "$tmp/no_modules.ccx"
if "$ccx" build "$tmp/no_modules.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -Fq 'manifest requires at least one module' "$tmp/error"
test ! -e "$tmp/rejected"
"$ccx" build tests/modules/platform_build.ccx -o "$tmp/modules_platform"
"$ccx" build tests/modules/abi_build.ccx -o "$tmp/modules_abi"
sed 's/^export //; s/^module legacy.api;/module legacy.private;/' tests/modules/abi_exports.ccx > "$tmp/private_abi.ccx"
sed '/import legacy.api as legacy;/a\
import legacy.private as hidden;
' tests/modules/abi.ccx | sed 's/return legacy::legacy_transform(legacy::legacy_value);/return hidden::legacy_transform(legacy::legacy_value);/' > "$tmp/hidden_abi.ccx"
sed "s|tests/modules/abi.ccx|$tmp/hidden_abi.ccx|" tests/modules/abi_build.ccx > "$tmp/hidden_abi_build.ccx"
printf 'module legacy.private %s\n' "$tmp/private_abi.ccx" >> "$tmp/hidden_abi_build.ccx"
if "$ccx" build "$tmp/hidden_abi_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'module does not export identifier: legacy_transform' "$tmp/error"
test ! -e "$tmp/rejected"
"$ccx" build tests/modules/bytes_target.ccx -o "$tmp/modules_bytes"
"$ccx" build tests/modules/text_builder_example.build -o "$tmp/text_builder_example"
"$ccx" build tests/modules/name_table_example.build -o "$tmp/name_table_example"
"$ccx" build tests/modules/bytes_host.ccx --emit=host-c -o "$tmp/bytes_host.c"
grep -q '^#line 5 "runtime/bytes.ccx"$' "$tmp/bytes_host.c"
grep -q '^extern     void \*ccx_runtime_memmove' "$tmp/bytes_host.c"
sed "s|tests/modules/platform_x86.ccx|$tmp/disabled-source.ccx|" tests/modules/platform_build.ccx > "$tmp/disabled.ccx"
"$ccx" build "$tmp/disabled.ccx" -o "$tmp/modules_disabled"
cmp "$tmp/modules_platform" "$tmp/modules_disabled"

sed 's/target.os/target.typo/g' tests/modules/platform.ccx > "$tmp/bad_platform.ccx"
sed "s|tests/modules/platform.ccx|$tmp/bad_platform.ccx|" tests/modules/platform_build.ccx > "$tmp/bad_platform_build.ccx"
if "$ccx" build "$tmp/bad_platform_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'unknown target configuration key: typo' "$tmp/error"
sed 's/#config\[/#unrecognized[/' tests/modules/platform.ccx > "$tmp/bad_platform.ccx"
if "$ccx" build "$tmp/bad_platform_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'unknown module directive' "$tmp/error"
test ! -e "$tmp/rejected"


sed 's/util.counter as counter/missing as counter/' tests/modules/main.ccx > "$tmp/bad_module.ccx"
sed "s|tests/modules/main.ccx|$tmp/bad_module.ccx|" tests/modules/build.ccx > "$tmp/bad_build.ccx"
if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'unknown imported module: missing' "$tmp/error"

sed '/^module util.counter;/a\
import app.main as app;
' tests/modules/counter.ccx > "$tmp/cycle.ccx"
sed "s|tests/modules/counter.ccx|$tmp/cycle.ccx|" tests/modules/build.ccx > "$tmp/cycle_build.ccx"
if "$ccx" build "$tmp/cycle_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'module import cycle reaches' "$tmp/error"

sed '/^import /p' tests/modules/main.ccx > "$tmp/bad_module.ccx"
if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'duplicate import alias: counter' "$tmp/error"

sed 's/return view->get();/return counter::increment(40, 2);/' tests/modules/main.ccx > "$tmp/bad_module.ccx"
if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'module does not export identifier: increment' "$tmp/error"
sed 's/return view->get();/return token->payload;/' tests/modules/main.ccx > "$tmp/bad_module.ccx"
if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'incomplete structure type: ccx.module.util.counter.Token' "$tmp/error"

sed 's/access(\&value)->add(plan.increment);/view->add(plan.increment);/' tests/modules/main.ccx > "$tmp/bad_module.ccx"
if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'discarded const qualifier' "$tmp/error"
test ! -e "$tmp/rejected"

reject_impl()
{
    cat tests/modules/main.ccx > "$tmp/bad_module.ccx"
    printf '\n%s\n' "$1" >> "$tmp/bad_module.ccx"
    if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -Fq "$2" "$tmp/error"
    test ! -e "$tmp/rejected"
}

expect_trap()
{
    python3 - "$@" <<'PY'
import resource
import signal
import subprocess
import sys

resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
expected = {-getattr(signal, name) for name in sys.argv[1].split(",")}
command = sys.argv[2:]
status = subprocess.run(command, timeout=10).returncode
if status not in expected:
    raise SystemExit(f"{command}: expected trap status {sorted(expected)}, got {status}")
PY
}

reject_impl 'impl counter::Counter { }' 'impl requires a structure owned by this module: counter'
reject_impl 'struct Missing; impl Missing { }' 'impl requires a defined structure tag: Missing'
reject_impl 'union Choice { int value; }; impl Choice { }' 'impl requires a defined structure tag: Choice'
reject_impl 'export impl Counter { }' 'member method linkage follows its structure'
reject_impl 'impl Counter { int unrelated(void) { return 0; } }' 'duplicate structure member: unrelated'
reject_impl 'impl Counter { void reset(void) {} void reset(void) {} }' 'duplicate structure member: reset'
reject_impl 'impl Counter { void reset(void) {} } impl Counter { void reset(void) {} }' 'duplicate structure member: reset'
reject_impl 'impl Counter { void reset(void); }' 'expected token: {'
reject_impl 'impl Counter { void reset(void) {' 'unterminated method body: reset'
reject_impl 'impl Counter {' 'unterminated impl block'
reject_impl 'impl Counter { void reset(int self) {} }' 'method parameter conflicts with self'
reject_impl 'impl Counter { void reset(void) const { self->unrelated = 0; } }' 'assignment requires a modifiable lvalue'

cat > "$tmp/impl_names.ccx" <<'MODULE'
module test.impl_names;
typedef int impl;
struct impl { int value; };
impl impl {
    impl get(void) const { return self->value; }
}
impl impl {
    void set(impl value) {
        if (value != '}') {
            self->value = value;
        }
    }
}
impl main(void) {
    struct impl impl = {0};
    impl.set(42);
    return impl.get();
}
MODULE
cat > "$tmp/impl_names_build.ccx" <<MANIFEST
target targets/riscv64-linux-lp64.target
module test.impl_names $tmp/impl_names.ccx
entry test.impl_names
MANIFEST
"$ccx" build "$tmp/impl_names_build.ccx" -o "$tmp/impl_names"
"$ccx" build "$tmp/impl_names_build.ccx" --emit=host-c -o "$tmp/impl_names.c"
grep -Fq 'impl main(void)' "$tmp/impl_names.c"
"$ccx" build tests/modules/impl_host_build.ccx -o "$tmp/impl_host"

# Exported layouts publish the records they contain and their methods, independent of order.
"$ccx" build tests/modules/layout_build.ccx -o "$tmp/layout"
"$ccx" build tests/modules/layout_build.ccx --cache-dir="$tmp/layout_cache" -o "$tmp/layout_cold"
"$ccx" build tests/modules/layout_build.ccx --cache-dir="$tmp/layout_cache" --stats="$tmp/layout_warm.stats" -o "$tmp/layout_warm"
grep -Fxq 'reused 2' "$tmp/layout_warm.stats"
cmp "$tmp/layout" "$tmp/layout_cold"
cmp "$tmp/layout" "$tmp/layout_warm"
# The edited consumer is analyzed against the cached library interface.
sed 's/{41}/{(int)41}/' tests/modules/layout_main.ccx > "$tmp/layout_main.ccx"
sed "s|tests/modules/layout_main.ccx|$tmp/layout_main.ccx|" tests/modules/layout_build.ccx > "$tmp/layout_consumer.ccx"
"$ccx" build "$tmp/layout_consumer.ccx" --cache-dir="$tmp/layout_cache" --stats="$tmp/layout_consumer.stats" -o "$tmp/layout_consumer"
grep -Fxq 'module layout.lib reused' "$tmp/layout_consumer.stats"
grep -Fxq 'module layout.main generated' "$tmp/layout_consumer.stats"
"$ccx" build "$tmp/layout_consumer.ccx" -o "$tmp/layout_consumer_clean"
cmp "$tmp/layout_consumer" "$tmp/layout_consumer_clean"
sed -e '/^export typedef struct Typed Alias;$/d' -e 's/^impl Typed {$/export typedef struct Typed Alias;\
impl Typed {/' tests/modules/layout_lib.ccx > "$tmp/layout_lib.ccx"
sed "s|tests/modules/layout_lib.ccx|$tmp/layout_lib.ccx|" tests/modules/layout_build.ccx > "$tmp/layout_order.ccx"
"$ccx" build "$tmp/layout_order.ccx" -o "$tmp/layout_order"
cmp "$tmp/layout" "$tmp/layout_order"
"$ccx" build "$tmp/layout_order.ccx" --cache-dir="$tmp/layout_cache" -o "$tmp/layout_order_cached"
cmp "$tmp/layout" "$tmp/layout_order_cached"
# Swapping fields of the private nested record changes the interface its importer sees.
awk '/^    int x;$/ && !done { getline following; print following; print; done = 1; next } { print }' \
    "$tmp/layout_lib.ccx" > "$tmp/layout_swapped.ccx"
mv "$tmp/layout_swapped.ccx" "$tmp/layout_lib.ccx"
"$ccx" build "$tmp/layout_order.ccx" --cache-dir="$tmp/layout_cache" --stats="$tmp/layout_swapped.stats" -o "$tmp/layout_swapped"
grep -Fxq 'module layout.main generated' "$tmp/layout_swapped.stats"
"$ccx" build "$tmp/layout_order.ccx" -o "$tmp/layout_swapped_clean"
cmp "$tmp/layout_swapped" "$tmp/layout_swapped_clean"
printf 'target targets/riscv64-linux-lp64.target\nmodule layout.lib tests/modules/layout_lib.ccx\nentry layout.lib\n' > "$tmp/layout_host.ccx"
"$ccx" build "$tmp/layout_host.ccx" --emit=host-c -o "$tmp/layout_host.c"
grep -q '__ccx_m_[0-9a-z_]*Typed_u3_uget' "$tmp/layout_host.c"
grep -q '__ccx_m_[0-9a-z_]*Hidden_u5_utotal' "$tmp/layout_host.c"
if grep -q 'static int __ccx_m_' "$tmp/layout_host.c"; then
    exit 1
fi
reject_layout()
{
    awk -v line="$1" '/^    return 42;$/ { print "    " line } { print }' tests/modules/layout_main.ccx > "$tmp/layout_main.ccx"
    if "$ccx" build "$tmp/layout_consumer.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -Fq "$2" "$tmp/error"
    test ! -e "$tmp/rejected"
}
reject_layout 'struct lib::Hidden hidden;' 'module does not export structure tag: ccx.module.layout.lib.Hidden'
reject_layout 'return handle.secret->value;' 'incomplete structure type: ccx.module.layout.lib.Secret'

# Structure results of ?:, = and , are rvalues whose members and methods see a copy.
"$ccx" --emit=ir tests/language/aggregate_views.ccx -o "$tmp/aggregate_views.ir"
"$ccx" --emit=exe "$tmp/aggregate_views.ir" -o "$tmp/aggregate_views_from_ir"
"$ccx" --emit=exe tests/language/aggregate_views.ccx -o "$tmp/aggregate_views"
cmp "$tmp/aggregate_views" "$tmp/aggregate_views_from_ir"
reject_view()
{
    printf 'module t.bad_view;\nstruct S { int v; };\nvoid f(int k, struct S a, struct S b) {\n    %s\n}\n' "$1" \
        > "$tmp/bad_view.ccx"
    if "$ccx" --emit=obj "$tmp/bad_view.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -q "bad_view.ccx:4:.*$2" "$tmp/error"
    test ! -e "$tmp/rejected"
}
reject_view '(k ? a : b).v = 1;' 'assignment requires a modifiable lvalue'
reject_view '(a = b).v += 1;' 'assignment requires a modifiable lvalue'
reject_view '(k, a) = b;' 'assignment requires a modifiable lvalue'
reject_view '(k ? a : b) = a;' 'assignment requires a modifiable lvalue'
reject_view 'struct S *p = &(a = b);' 'address-of requires an lvalue'
reject_view 'int *p = &(k ? a : b).v;' \
    'cannot obtain a pointer into an unnamed temporary (store it in a named variable first)'
reject_view '(k, a).v++;' 'increment requires a modifiable integer or pointer object'

# Deep nesting stops with a diagnostic before the recursive parser exhausts the stack.
repeat()
{
    awk -v text="$1" -v count="$2" 'BEGIN { for (i = 0; i < count; i++) printf "%s", text }'
}
# Arguments: prefix, opening text, nesting count, innermost text, closing text, suffix.
nesting()
{
    {
        printf 'module t.nesting;\nextern "C" int id(int v) { return v; }\n'
        printf 'int main(void) { int x = 1;\n%s' "$1"
        repeat "$2" "$3"
        printf '%s' "$4"
        repeat "$5" "$3"
        printf '%s\n}\n' "$6"
    } > "$tmp/nesting.ccx"
}
accept_nesting()
{
    nesting "$@"
    "$ccx" --emit=obj "$tmp/nesting.ccx" -o "$tmp/nesting.o"
}
reject_nesting()
{
    nesting "$@"
    if "$ccx" --emit=obj "$tmp/nesting.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -q "nesting.ccx:4:[0-9]*: $7 nesting limit reached" "$tmp/error"
    test ! -e "$tmp/rejected"
}
accept_nesting 'return ' '(' 127 1 ')' ';'
reject_nesting 'return ' '(' 128 1 ')' ';' expression
reject_nesting 'return ' '(' 5000 1 ')' ';' expression
accept_nesting 'return ' '- ' 254 1 '' ';'
reject_nesting 'return ' '- ' 255 1 '' ';' expression
accept_nesting 'return ' 'id(' 127 1 ')' ';'
reject_nesting 'return ' 'id(' 128 1 ')' ';' expression
reject_nesting 'return ' 'x = ' 255 1 '' ';' expression
sh tests/max_nesting.sh "$ccx"
reject_nesting '' '{' 256 'x = 1;' '}' ' return x;' statement
reject_nesting '' '{' 5000 'x = 1;' '}' ' return x;' statement
# Integer constant expressions count parentheses, unary operators, casts and ?: operands.
accept_nesting 'switch (x) { case ' '(' 63 1 ')' ': return 0; } return 1;'
reject_nesting 'switch (x) { case ' '(' 64 1 ')' ': return 0; } return 1;' 'constant expression'
accept_nesting 'switch (x) { case ' '(int)' 63 1 '' ': return 0; } return 1;'
reject_nesting 'switch (x) { case ' '(int)' 64 1 '' ': return 0; } return 1;' 'constant expression'
accept_nesting 'switch (x) { case ' '1 ? 1 : ' 63 1 '' ': return 0; } return 1;'
reject_nesting 'switch (x) { case ' '1 ? 1 : ' 64 1 '' ': return 0; } return 1;' 'constant expression'
reject_nesting 'switch (x) { case ' '0 ? ' 64 1 ' : 1' ': return 0; } return 1;' 'constant expression'
{
    printf 'module t.nested_initializer;\ntypedef int A0[1];\n'
    awk 'BEGIN { for (i = 1; i < 254; i++) printf "typedef A%d A%d[1];\n", i - 1, i }'
    printf 'int main(void) { A253 x = %s1%s; return 0; }\n' "$(repeat '{' 254)" "$(repeat '}' 254)"
} > "$tmp/nested_initializer.ccx"
if "$ccx" --emit=obj "$tmp/nested_initializer.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'nested_initializer.ccx:256:.*expression nesting limit reached' "$tmp/error"
sed 's/A253 x/A252 x/; s/{1}/1/' "$tmp/nested_initializer.ccx" > "$tmp/accepted_initializer.ccx"
"$ccx" --emit=obj "$tmp/accepted_initializer.ccx" -o "$tmp/accepted_initializer.o"

# The common interface reaches the entry through two independently built modules.
cat > "$tmp/cache_common.ccx" <<'MODULE'
module cache.common;
export enum { OFFSET = 1 };
export typedef struct { int weight; } Item;
export struct Answer {
    int value;
};
impl Answer {
    int get(void) const { return self->value; }
}
static int body(void) { const char *word = "A"; return *word - 64; }
export int value(void) { return body(); }
MODULE
cat > "$tmp/cache_left.ccx" <<'MODULE'
module cache.left;
import cache.common as common;
export typedef common::Item LeftItem;
export int left(void) {
    const char *word = "A";
    const struct common::Answer answer = {common::value()};
    return answer.get() + common::OFFSET + *word - 65;
}
MODULE
cat > "$tmp/cache_right.ccx" <<'MODULE'
module cache.right;
import cache.common as common;
export typedef common::Item RightItem;
export int right(void) { return common::OFFSET; }
export int weight(RightItem item) { return item.weight; }
MODULE
cat > "$tmp/cache_entry.ccx" <<'MODULE'
module cache.entry;
import cache.left as left;
import cache.right as right;
int main(void) {
    left::LeftItem item = {39};
    return left::left() + right::right() + right::weight(item);
}
MODULE
cat > "$tmp/cache_manifest.ccx" <<MANIFEST
target targets/riscv64-linux-lp64.target
module cache.common $tmp/cache_common.ccx
module cache.left $tmp/cache_left.ccx
module cache.right $tmp/cache_right.ccx
module cache.entry $tmp/cache_entry.ccx
entry cache.entry
MANIFEST
cache_build()
{
    "$ccx" build "$tmp/cache_manifest.ccx" --cache-dir="$tmp/cache" --stats="$tmp/cache_$1.stats" -o "$tmp/cache_$1"
}
cache_build cold
cache_build warm
cmp "$tmp/cache_cold" "$tmp/cache_warm"
grep -Fxq 'generated 4' "$tmp/cache_cold.stats"
grep -Fxq 'analyzed 4' "$tmp/cache_cold.stats"
grep -Fxq 'reused 4' "$tmp/cache_warm.stats"
grep -Fxq 'analyzed 0' "$tmp/cache_warm.stats"
# A rebuilt consumer receives the same anonymous type through both cached interfaces.
sed 's/{39}/{(int)39}/' "$tmp/cache_entry.ccx" > "$tmp/cache_edit"
mv "$tmp/cache_edit" "$tmp/cache_entry.ccx"
cache_build consumer
grep -Fxq 'analyzed 1' "$tmp/cache_consumer.stats"
grep -Fxq 'module cache.entry generated' "$tmp/cache_consumer.stats"
"$ccx" build "$tmp/cache_manifest.ccx" -o "$tmp/cache_consumer_clean"
cmp "$tmp/cache_consumer" "$tmp/cache_consumer_clean"
# Replacing an incomplete cache entry regenerates just its module.
# Use an empty directory so every file belongs to the current build.
mv "$tmp/cache" "$tmp/cache_old"
cache_build refill
set -- "$tmp/cache/"*.o
printf 'invalid object\n' > "$1"
cache_build damaged
grep -Fxq 'generated 1' "$tmp/cache_damaged.stats"
grep -Fxq 'analyzed 1' "$tmp/cache_damaged.stats"
cmp "$tmp/cache_consumer" "$tmp/cache_damaged"
# The private edit adds a synthesized string before other modules' globals.
sed 's/return \*word - 64;/const char *extra = "B"; return *word + *extra - 130;/' "$tmp/cache_common.ccx" > "$tmp/cache_edit"
mv "$tmp/cache_edit" "$tmp/cache_common.ccx"
cache_build private
grep -Fxq 'generated 1' "$tmp/cache_private.stats"
grep -Fxq 'analyzed 1' "$tmp/cache_private.stats"
grep -Fxq 'module cache.common generated' "$tmp/cache_private.stats"
"$ccx" build "$tmp/cache_manifest.ccx" -o "$tmp/cache_private_clean"
cmp "$tmp/cache_private" "$tmp/cache_private_clean"
# A method body is private, while a method signature is part of the record interface.
sed 's/return self->value;/return self->value + 0;/' "$tmp/cache_common.ccx" > "$tmp/cache_edit"
mv "$tmp/cache_edit" "$tmp/cache_common.ccx"
cache_build method_body
grep -Fxq 'analyzed 1' "$tmp/cache_method_body.stats"
grep -Fxq 'module cache.common generated' "$tmp/cache_method_body.stats"
"$ccx" build "$tmp/cache_manifest.ccx" -o "$tmp/cache_method_body_clean"
cmp "$tmp/cache_method_body" "$tmp/cache_method_body_clean"
sed 's/int get(void) const/long get(void) const/' "$tmp/cache_common.ccx" > "$tmp/cache_edit"
mv "$tmp/cache_edit" "$tmp/cache_common.ccx"
cache_build method_signature
grep -Fxq 'analyzed 3' "$tmp/cache_method_signature.stats"
grep -Fxq 'module cache.left generated' "$tmp/cache_method_signature.stats"
grep -Fxq 'module cache.right generated' "$tmp/cache_method_signature.stats"
grep -Fxq 'module cache.entry reused' "$tmp/cache_method_signature.stats"
"$ccx" build "$tmp/cache_manifest.ccx" -o "$tmp/cache_method_signature_clean"
cmp "$tmp/cache_method_signature" "$tmp/cache_method_signature_clean"
# A changed exported enum value affects direct users and keeps their API stable.
sed 's/OFFSET = 1/OFFSET = 2/' "$tmp/cache_common.ccx" > "$tmp/cache_edit"
mv "$tmp/cache_edit" "$tmp/cache_common.ccx"
cache_build public
grep -Fxq 'generated 3' "$tmp/cache_public.stats"
grep -Fxq 'analyzed 3' "$tmp/cache_public.stats"
grep -Fxq 'module cache.entry reused' "$tmp/cache_public.stats"
"$ccx" build "$tmp/cache_manifest.ccx" -o "$tmp/cache_public_clean"
cmp "$tmp/cache_public" "$tmp/cache_public_clean"
if cmp -s "$tmp/cache_private" "$tmp/cache_public"; then
    exit 1
fi
"$ccx" build tests/modules/platform_build.ccx --cache-dir="$tmp/cache" --stats="$tmp/cache_config_rv.stats" -o "$tmp/cache_config_rv"
"$ccx" build tests/modules/platform_build.ccx --cache-dir="$tmp/cache" --stats="$tmp/cache_config_x86.stats" \
    --target-file=targets/x86-64-linux-lp64.target -o "$tmp/cache_config_x86"
"$ccx" build tests/modules/platform_build.ccx --target-file=targets/x86-64-linux-lp64.target -o "$tmp/cache_config_x86_clean"
grep -Fxq 'reused 0' "$tmp/cache_config_x86.stats"
grep -Fxq 'analyzed 2' "$tmp/cache_config_x86.stats"
cmp "$tmp/cache_config_x86" "$tmp/cache_config_x86_clean"

# C linkage consistency checks must also see definitions from cached modules.
cat > "$tmp/cache_abi_provider.ccx" <<'MODULE'
module cache.raw_provider;
extern "C" void returns(void) { return; }
MODULE
cat > "$tmp/cache_abi_statement.ccx" <<'MODULE'
module cache.raw_statement;
extern "C" void returns(void);
MODULE
cat > "$tmp/cache_abi_entry.ccx" <<'MODULE'
module cache.raw_start;
int main(void) { return 42; }
MODULE
cat > "$tmp/cache_abi_manifest.ccx" <<MANIFEST
target targets/riscv64-linux-lp64.target
module cache.raw_provider $tmp/cache_abi_provider.ccx
module cache.raw_statement $tmp/cache_abi_statement.ccx
module cache.raw_start $tmp/cache_abi_entry.ccx
link cache.raw_provider
link cache.raw_statement
entry cache.raw_start
MANIFEST
"$ccx" build "$tmp/cache_abi_manifest.ccx" --cache-dir="$tmp/cache" -o "$tmp/cache_abi"
awk '/^extern / { print "#attr[noreturn]" } { print }' "$tmp/cache_abi_statement.ccx" > "$tmp/cache_edit"
mv "$tmp/cache_edit" "$tmp/cache_abi_statement.ccx"
if "$ccx" build "$tmp/cache_abi_manifest.ccx" --cache-dir="$tmp/cache" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'noreturn function cannot return: returns' "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/constant.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @answer() -> i32 {
entry:
  ret 42
}
IR

"$ccx" target check targets/riscv64-linux-lp64.target
"$ccx" --input=ir --emit=bin "$tmp/constant.ir" -o "$tmp/constant.bin"
bytes=$(od -An -tx1 -v "$tmp/constant.bin" | tr -d '[:space:]')
test "$bytes" = 1305a00267800000

# Change C data sizes while keeping the Linux x86-64 instructions and object format.
sed 's/^layout 4 8 8;$/layout 4 4 8;/' targets/x86-64-linux-lp64.target > "$tmp/x86_layout.target"
sed '/^layout /a\
layout.long 4;
' "$tmp/x86_layout.target" > "$tmp/x86_llp64.target"
"$ccx" --target-file="$tmp/x86_llp64.target" --emit=ir tests/language/llp64.ccx -o "$tmp/x86_llp64.ir"
"$ccx" --target-file="$tmp/x86_llp64.target" --emit=obj "$tmp/x86_llp64.ir" -o "$tmp/x86_llp64.o"
"$ccx" --target-file="$tmp/x86_llp64.target" --emit=exe "$tmp/x86_llp64.o" -o "$tmp/x86_llp64"
for kind in ir o; do
    if "$ccx" --target-file="$tmp/x86_layout.target" --emit=exe "$tmp/x86_llp64.$kind" \
        -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -Eq 'IR data layout does not match target|object target profile does not match' "$tmp/error"
done
for edit in 's/layout.long 4;/layout.long 5;/' 's/layout 4 4 8;/layout 4 8 8;/'; do
    sed "$edit" "$tmp/x86_llp64.target" > "$tmp/bad_long.target"
    if "$ccx" target check "$tmp/bad_long.target" 2>"$tmp/error"; then
        exit 1
    fi
    grep -q 'invalid long size or alignment in data layout' "$tmp/error"
done

# A synthetic ISA uses the same compiler with a standalone descriptor.
test_isa=tests/targets/test-isa.target
"$ccx" target check "$test_isa"
printf 'module t.test_isa;\nextern "C" int answer(void) { return 42; }\n' > "$tmp/test_isa.ccx"
"$ccx" --target-file="$test_isa" --emit=bin "$tmp/test_isa.ccx" -o "$tmp/test_isa_c.bin"
bytes=$(od -An -tx1 -v "$tmp/test_isa_c.bin" | tr -d '[:space:]')
test "$bytes" = 10032a0001
cat > "$tmp/test_isa.ir" <<'IR'
ir 1
target test-isa
func @add7(%value: i32) -> i32 {
entry:
  %sum = add.wrap.i32 %value, 7
  ret %sum
}
IR
"$ccx" --target-file="$test_isa" --emit=bin "$tmp/test_isa.ir" -o "$tmp/test_isa_ir.bin"
bytes=$(od -An -tx1 -v "$tmp/test_isa_ir.bin" | tr -d '[:space:]')
test "$bytes" = 1100f0ff15030000140400001124070015040800140308001100100001

# Version 2 adds instruction register effects. Version 1 remains a separate valid input.
sed -e 's/^target test-isa 1;/target test-isa 2;/' \
    -e 's/^insn ret 0x01 size 1 () {}/insn ret 0x01 size 1 () implicit.use(0, 3) implicit.clobber(3, 63) {}/' \
    "$test_isa" > "$tmp/isa-v2.target"
"$ccx" target check "$tmp/isa-v2.target"
for opt in -O0 -O1; do
    "$ccx" "$opt" --target-file="$test_isa" --emit=bin "$tmp/test_isa.ir" -o "$tmp/isa-v1.bin"
    "$ccx" "$opt" --target-file="$tmp/isa-v2.target" --emit=bin "$tmp/test_isa.ir" -o "$tmp/isa-v2.bin"
    cmp "$tmp/isa-v1.bin" "$tmp/isa-v2.bin"
done

reject_target_v2() {
    sed "$1" "$tmp/isa-v2.target" > "$tmp/isa-invalid.target"
    if "$ccx" target check "$tmp/isa-invalid.target" 2>"$tmp/error"; then
        exit 1
    fi
    grep -Fq "$2" "$tmp/error"
}
reject_target_v2 's/^target test-isa 2;/target test-isa 1;/' 'expected token: {'
reject_target_v2 's/^target test-isa 2;/target test-isa 3;/' 'expected target description version 1 or 2'
reject_target_v2 's/implicit.use(0, 3)/implicit.use(0, 0)/' 'duplicate implicit register'
reject_target_v2 's/implicit.clobber(3, 63)/implicit.clobber(3, 64)/' 'integer outside permitted range'

# Version 1 does not declare register classes in its own machine rules.
sed '/^insn ret /i\
regclass core (0, 3, 63);
' "$test_isa" > "$tmp/isa-v1-class.target"
if "$ccx" target check "$tmp/isa-v1-class.target" 2>"$tmp/error"; then
    exit 1
fi
grep -Fq 'expected token:' "$tmp/error"

# The importing package and its v2 machine rules share one class namespace.
sed -e '/^endian little;/a\
platform none synthetic lp64;
' -e '/^insn ret /i\
regclass core (0, 3, 63);
' "$tmp/isa-v2.target" > "$tmp/test-isa.target"
sed -e '/^regclass /,$d' -e 's/^target test-isa 2;/target import-isa 2;/' \
    "$tmp/test-isa.target" > "$tmp/import-isa.target"
printf '%s\n' 'rules.from test-isa;' 'regclass local (3);' >> "$tmp/import-isa.target"
"$ccx" target check "$tmp/import-isa.target"
printf '%s\n' 'regclass core (4);' >> "$tmp/import-isa.target"
if "$ccx" target check "$tmp/import-isa.target" 2>"$tmp/error"; then
    exit 1
fi
grep -Fq 'duplicate target register class: core' "$tmp/error"

# Register roles describe the operands of the same encoded instruction.
sed -e 's/^target test-isa 1;/target test-isa 2;/' -e '/^insn ret /i\
regclass core (0, 3, 7);
' -e '/^insn imm /s/u 3 0/u 3 0 reg core def/' "$test_isa" > "$tmp/isa-roles.target"
for opt in -O0 -O1; do
    "$ccx" "$opt" --target-file="$test_isa" --emit=bin "$tmp/test_isa.ir" -o "$tmp/isa-v1.bin"
    "$ccx" "$opt" --target-file="$tmp/isa-roles.target" --emit=bin "$tmp/test_isa.ir" -o "$tmp/isa-roles.bin"
    cmp "$tmp/isa-v1.bin" "$tmp/isa-roles.bin"
done
sed 's/reg core def/reg core bad.role/' "$tmp/isa-roles.target" > "$tmp/isa-roles-invalid.target"
if "$ccx" target check "$tmp/isa-roles-invalid.target" 2>"$tmp/error"; then
    exit 1
fi
grep -Fq 'expected register operand role use, def, or use.def' "$tmp/error"

# Changing only the target package changes the encoding.
sed 's/rule const addi (/rule const addiw (/' targets/riscv64-linux-lp64.target > "$tmp/changed.target"
"$ccx" --target-file="$tmp/changed.target" --emit=bin "$tmp/constant.ir" -o "$tmp/changed.bin"
bytes=$(od -An -tx1 -v "$tmp/changed.bin" | tr -d '[:space:]')
test "$bytes" = 1b05a00267800000

sed 's/^rule const addi (.*);$/rule const { addi ($0, 0, $1); addiw ($0, $0, 0); }/' \
    targets/riscv64-linux-lp64.target > "$tmp/sequence.target"
"$ccx" --target-file="$tmp/sequence.target" --emit=bin "$tmp/constant.ir" -o "$tmp/sequence.bin"
bytes=$(od -An -tx1 -v "$tmp/sequence.bin" | tr -d '[:space:]')
test "$bytes" = 1305a0021b05050067800000
sed 's/^rule jump jal (.*);$/rule jump { jal (0, $0); addi (0, 0, 0); }/' \
    targets/riscv64-linux-lp64.target > "$tmp/patched_sequence.target"
if "$ccx" target check "$tmp/patched_sequence.target" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'relocation rule must encode one instruction: jump' "$tmp/error"

# A missing-rule diagnostic keeps a maximal operation rule name and a maximal target name.
long_target=$(printf '%079d' 0 | tr 0 t)
long_operation=$(printf '%075d' 0 | tr 0 o).i32
sed "s/^target riscv64-linux-lp64 1;\$/target $long_target 1;/" targets/riscv64-linux-lp64.target > "$tmp/long_name.target"
printf 'ir 1\ntarget %s\nfunc @f(%%a: i32) -> i32 {\nentry:\n  %%x = %s %%a, %%a\n  ret %%x\n}\n' \
    "$long_target" "$long_operation" > "$tmp/long_rule.ir"
if "$ccx" --target-file="$tmp/long_name.target" --emit=obj "$tmp/long_rule.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -Fq "target has no lowering rule for operation: $long_operation.reg ($long_target)" "$tmp/error"
test ! -e "$tmp/rejected"

sed -e '/^reloc.call.short /d' -e '/^rule call.short /d' -e '/^rule jump.long /d' \
    -e 's/^reloc.call .*/reloc.call 17;/' -e 's/^rule call .*/rule call jal (1, $0);/' \
    targets/riscv64-linux-lp64.target > "$tmp/short.target"
sed -e 's/^reloc.call .*/reloc.call 19; reloc.call.short 17;/' \
    -e 's/^rule call .*/rule call { auipc (1, $0); jalr (1, 1, $1); }\
rule call.short jal (1, $0);\
rule jump.long { auipc (5, $0); jalr (0, 5, $1); }/' \
    "$tmp/short.target" > "$tmp/paired.target"
printf 'module t.call_main;\nextern "C" int answer(void);\nint main(void) { return answer(); }\n' > "$tmp/call_main.ccx"
printf 'module t.call_answer;\nextern "C" int answer(void) { return 42; }\n' > "$tmp/call_answer.ccx"
"$ccx" --target-file="$tmp/short.target" --emit=obj "$tmp/call_main.ccx" -o "$tmp/short_call.o"
"$ccx" --target-file="$tmp/paired.target" --emit=obj "$tmp/call_main.ccx" -o "$tmp/paired_call.o"
"$ccx" --target-file="$tmp/paired.target" --emit=obj "$tmp/call_answer.ccx" -o "$tmp/call_answer.o"
"$ccx" --target-file="$tmp/paired.target" --emit=exe "$tmp/short_call.o" "$tmp/call_answer.o" -o "$tmp/legacy_call_linked"
"$ccx" --target-file="$tmp/paired.target" --emit=exe "$tmp/paired_call.o" "$tmp/call_answer.o" -o "$tmp/paired_call_linked"

"$ccx" --input=ir --emit=obj tests/ir/rv64.ir -o "$tmp/main.o"
"$ccx" --input=ir --emit=exe tests/ir/rv64.ir -o "$tmp/main"
"$ccx" --input=ir --emit=exe tests/ir/rv64.ir -o "$tmp/again"
cmp "$tmp/main" "$tmp/again"
test -x "$tmp/main"
test "$(od -An -tx1 -j 16 -N 4 "$tmp/main.o" | tr -d '[:space:]')" = 0100f300
test "$(od -An -tx1 -j 16 -N 4 "$tmp/main" | tr -d '[:space:]')" = 0200f300

ir_execution_fixtures='ir_operations stack_check_use stack_call_destination'
for fixture in $ir_execution_fixtures; do
    "$ccx" -O0 --emit=exe "tests/ir/$fixture.ir" -o "$tmp/$fixture"
done

reject_operation()
{
    sed "$1" tests/ir/ir_operations.ir > "$tmp/bad_operation.ir"
    if "$ccx" --emit=obj "$tmp/bad_operation.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -Fq "$2" "$tmp/error"
    test ! -e "$tmp/rejected"
}

reject_operation 's/ptrdiff %tail, %base/ptrdiff %tail, 1/' 'pointer literal must be null'
reject_operation 's/inttoptr ptr %address/inttoptr i64 %address/' 'inttoptr requires a pointer result'
reject_operation 's/ptrtoint i64 %tail/ptrtoint ptr %tail/' 'integer conversion requires integer result'

cat > "$tmp/caller.ir" <<'IR'
ir 1
target riscv64-linux-lp64
extern @increment(%n: i32) -> i32;
func @main() -> i32 {
entry:
  %result = call i32 @increment(41)
  ret %result
}
IR
cat > "$tmp/callee.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @increment(%n: i32) -> i32 {
entry:
  %result = add.wrap.i32 %n, 1
  ret %result
}
IR
"$ccx" --emit=obj "$tmp/caller.ir" -o "$tmp/caller.o"
"$ccx" --emit=obj "$tmp/callee.ir" -o "$tmp/callee.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/caller.o" "$tmp/callee.o" -o "$tmp/linked"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/callee.o" "$tmp/caller.o" -o "$tmp/reversed"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/caller.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "undefined linked symbol: increment" "$tmp/error"
test ! -e "$tmp/rejected"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/caller.o" "$tmp/callee.o" "$tmp/callee.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "duplicate linked symbol: increment" "$tmp/error"
test ! -e "$tmp/rejected"
sed 's/i32/i64/g' "$tmp/callee.ir" > "$tmp/incompatible.ir"
"$ccx" --emit=obj "$tmp/incompatible.ir" -o "$tmp/incompatible.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/caller.o" "$tmp/incompatible.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "incompatible linked function signatures: increment" "$tmp/error"
test ! -e "$tmp/rejected"
head -c 80 "$tmp/caller.o" > "$tmp/truncated.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/truncated.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "ELF range falls outside file" "$tmp/error"

cat > "$tmp/bad.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @main() -> i32 {
entry:
  cbr i32 0, left, right
left:
  %left_only = add.wrap.i32 1, 2
  br right
right:
  ret %left_only
}
IR
if "$ccx" --emit=bin "$tmp/bad.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "SSA definition does not dominate use" "$tmp/error"
test ! -e "$tmp/rejected"

sed 's/7 5 0 0/6 5 0 0/' targets/riscv64-linux-lp64.target > "$tmp/bad.target"
if "$ccx" target check "$tmp/bad.target" 2>"$tmp/error"; then
    exit 1
fi
grep -q "instruction fields overlap" "$tmp/error"

"$ccx" --target=riscv64-linux-lp64 --emit=ir tests/language/members.ccx -o "$tmp/members.ir"
"$ccx" --emit=exe "$tmp/members.ir" -o "$tmp/members_from_ir"
"$ccx" --emit=exe tests/language/members.ccx -o "$tmp/members"
cmp "$tmp/members" "$tmp/members_from_ir"
sed 's/layout 4 8 8;/layout 4 4 8;/' targets/riscv64-linux-lp64.target > "$tmp/different_layout.target"
if "$ccx" --target-file="$tmp/different_layout.target" --emit=exe "$tmp/members.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "IR data layout does not match target" "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/box.decl" <<'C'
module t.box;
export struct Box {
    int value;
    int read(void) const;
};
C
cat "$tmp/box.decl" - > "$tmp/caller.ccx" <<'C'
int main(void) {
    const struct Box box = {42};
    return box.read();
}
C
cat "$tmp/box.decl" - > "$tmp/callee.ccx" <<'C'
int Box::read(void) const {
    return self->value;
}
C
"$ccx" --emit=obj "$tmp/caller.ccx" -o "$tmp/c_caller.o"
"$ccx" --emit=obj "$tmp/callee.ccx" -o "$tmp/c_callee.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/c_caller.o" "$tmp/c_callee.o" -o "$tmp/method_linked"
if "$ccx" --target-file="$tmp/different_layout.target" --emit=exe "$tmp/c_caller.o" "$tmp/c_callee.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "object target profile does not match" "$tmp/error"
test ! -e "$tmp/rejected"
sed 's/int value;/long value;/' "$tmp/callee.ccx" > "$tmp/layout.ccx"
"$ccx" --emit=obj "$tmp/layout.ccx" -o "$tmp/layout.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/c_caller.o" "$tmp/layout.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "incompatible linked function signatures: __ccx_m_20_ccx.module.t.box.Box_4_read" "$tmp/error"
test ! -e "$tmp/rejected"

sed 's/int read(void) const;/int read(void);/' "$tmp/caller.ccx" > "$tmp/bad_const.ccx"
if "$ccx" --emit=obj "$tmp/bad_const.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "discarded const qualifier" "$tmp/error"
test ! -e "$tmp/rejected"
sed 's/box.read()/box.read(1)/' "$tmp/caller.ccx" > "$tmp/bad_arg.ccx"
if "$ccx" --emit=obj "$tmp/bad_arg.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "too many function arguments" "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/broken.ccx" <<'C'
module t.broken;
// Missing member semicolon.
struct Broken { int x };
C
if "$ccx" --emit=obj "$tmp/broken.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "broken.ccx:3:.*expected token" "$tmp/error"

cat > "$tmp/globals.decl" <<'C'
struct State {
    long first;
    int count;
};
extern "C" struct State state;
extern "C" int counter;
extern "C" const long adjustment;
C
{ printf 'module t.globals;\n'; cat "$tmp/globals.decl" -; } > "$tmp/globals.ccx" <<'C'
extern "C" int counter = 6;
extern "C" const long adjustment = 16L;
C
# Text IR supplies the C-linkage BSS definition required by the separately compiled caller.
cat > "$tmp/global_state.ir" <<'IR'
ir 1
target riscv64-linux-lp64
global @state bss 16, 8;
IR
{ printf 'module t.global_user;\n'; cat "$tmp/globals.decl" -; } > "$tmp/global_user.ccx" <<'C'
int main(void) {
    if (state.first || state.count) {
        return 1;
    }
    int *value = &counter;
    *value += 20;
    state.count = *value + adjustment;
    return state.count;
}
C
"$ccx" --emit=obj "$tmp/globals.ccx" -o "$tmp/globals.o"
"$ccx" --emit=obj "$tmp/global_state.ir" -o "$tmp/global_state.o"
"$ccx" --emit=obj "$tmp/global_user.ccx" -o "$tmp/global_user.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/global_user.o" "$tmp/globals.o" "$tmp/global_state.o" \
    -o "$tmp/global_linked"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/global_user.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "undefined linked symbol: state" "$tmp/error"
test ! -e "$tmp/rejected"
cp "$tmp/global_user.o" "$tmp/bad_pair.o"
section_table=$(od -An -tu8 -j 40 -N 8 "$tmp/bad_pair.o")
relocations=$(od -An -tu8 -j "$((section_table + 8 * 64 + 24))" -N 8 "$tmp/bad_pair.o")
printf '\000' | dd of="$tmp/bad_pair.o" bs=1 seek="$((relocations + 24 + 8))" conv=notrunc 2>/dev/null
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/bad_pair.o" "$tmp/globals.o" "$tmp/global_state.o" \
        -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "malformed ELF address relocation pair" "$tmp/error"
test ! -e "$tmp/rejected"
{
    sed 's/^extern "C" struct State state;$/static struct State state;/' "$tmp/globals.ccx"
    sed '/^int main(void)/,$!d' "$tmp/global_user.ccx"
} > "$tmp/global_all.ccx"
"$ccx" --emit=exe "$tmp/global_all.ccx" -o "$tmp/global_direct"
"$ccx" --emit=ir "$tmp/global_all.ccx" -o "$tmp/global_all.ir"
grep -Fq 'local global @ccx.module.t.globals.state bss 16, 8;' "$tmp/global_all.ir"
"$ccx" --emit=exe "$tmp/global_all.ir" -o "$tmp/global_from_ir"
cmp "$tmp/global_direct" "$tmp/global_from_ir"

cat > "$tmp/increment.ccx" <<'C'
module t.increment;
extern "C" int increment(int n) { return n + 2; }
C
"$ccx" --emit=obj "$tmp/increment.ccx" -o "$tmp/increment.o"
"$ccx" --emit=obj tests/language/callbacks.ccx -o "$tmp/callbacks.o"
"$ccx" --emit=ir tests/language/callbacks.ccx -o "$tmp/callbacks.ir"
grep -q 'icall void' "$tmp/callbacks.ir"
grep -q 'icall i32' "$tmp/callbacks.ir"
"$ccx" --emit=obj "$tmp/callbacks.ir" -o "$tmp/callbacks_from_ir.o"
cmp "$tmp/callbacks.o" "$tmp/callbacks_from_ir.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/callbacks.o" "$tmp/increment.o" -o "$tmp/callbacks"
cat > "$tmp/callback_mismatch.ccx" <<'C'
module t.callback_mismatch;
extern "C" int call9(int (*callback)(long, int, int, int, int, int, int, int, int));
extern "C" int incompatible(void) { return call9(0); }
C
"$ccx" --emit=obj "$tmp/callback_mismatch.ccx" -o "$tmp/callback_mismatch.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/callbacks.o" "$tmp/increment.o" "$tmp/callback_mismatch.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "incompatible linked function signatures: call9" "$tmp/error"
test ! -e "$tmp/rejected"
sed 's/(\*increment_ptr)(int)/(*increment_ptr)(long)/' tests/language/callbacks.ccx > "$tmp/wrong_callback.ccx"
if "$ccx" --emit=obj "$tmp/wrong_callback.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "incompatible C types" "$tmp/error"
test ! -e "$tmp/rejected"
cat > "$tmp/bad_icall.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @main() -> i32 {
entry:
  %not_pointer = add.wrap.i32 1, 2
  %answer = icall i32 %not_pointer(i32 41)
  ret %answer
}
IR
if "$ccx" --emit=obj "$tmp/bad_icall.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "SSA value has wrong type: not_pointer" "$tmp/error"
test ! -e "$tmp/rejected"

# Independently compiled files share a module name so their local symbols really collide.
cat > "$tmp/static_left.ccx" <<'C'
module t.static_unit;
static int counter = 20;
extern int counter;
static int next(void);
int next(void) { counter += 1; return counter; }
static int unused(void);
extern "C" int left(void) {
    int (*callback)(void) = &next;
    return callback();
}
C
cat > "$tmp/static_right.ccx" <<'C'
module t.static_unit;
int counter = 20;
static int next(void) { counter += 1; return counter; }
extern "C" int right(void) { return next(); }
C
cat > "$tmp/static_main.ccx" <<'C'
module t.static_unit;
extern "C" int left(void);
extern "C" int right(void);
export int next(void) { return 0; }
int main(void) { return left() + right() + next(); }
C
"$ccx" --emit=obj "$tmp/static_left.ccx" -o "$tmp/static_left.o"
"$ccx" --emit=obj "$tmp/static_right.ccx" -o "$tmp/static_right.o"
"$ccx" --emit=obj "$tmp/static_main.ccx" -o "$tmp/static_main.o"
"$ccx" --emit=ir "$tmp/static_left.ccx" -o "$tmp/static_left.ir"
"$ccx" --emit=ir "$tmp/static_right.ccx" -o "$tmp/static_right.ir"
"$ccx" --emit=ir "$tmp/static_main.ccx" -o "$tmp/static_main.ir"
for side in left right; do
    grep -q '^local func @ccx\.module\.t\.static_unit\.next(' "$tmp/static_$side.ir"
    grep -q '^local global @ccx\.module\.t\.static_unit\.counter ' "$tmp/static_$side.ir"
done
grep -q '^func @ccx\.module\.t\.static_unit\.next(' "$tmp/static_main.ir"
"$ccx" --emit=obj "$tmp/static_left.ir" -o "$tmp/static_left_from_ir.o"
cmp "$tmp/static_left.o" "$tmp/static_left_from_ir.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/static_left.o" "$tmp/static_main.o" "$tmp/static_right.o" -o "$tmp/static_linked"
cat > "$tmp/external_counter.ccx" <<'C'
module t.static_unit;
export extern int counter;
int main(void) { return counter; }
C
"$ccx" --emit=obj "$tmp/external_counter.ccx" -o "$tmp/external_counter.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/static_left.o" "$tmp/external_counter.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -Fq 'undefined linked symbol: ccx.module.t.static_unit.counter' "$tmp/error"
test ! -e "$tmp/rejected"
cat > "$tmp/undefined_static.ccx" <<'C'
module t.undefined_static;
static int missing(void);
int main(void) { return missing(); }
C
if "$ccx" --emit=obj "$tmp/undefined_static.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'undefined internal symbol: ccx.module.t.undefined_static.missing' "$tmp/error"
test ! -e "$tmp/rejected"

"$ccx" --emit=ir tests/language/lp64.ccx -o "$tmp/lp64.ir"
grep -q 'zext i64' "$tmp/lp64.ir"
grep -q 'narrow.i8s i32' "$tmp/lp64.ir"
grep -q 'load i8u' "$tmp/lp64.ir"
"$ccx" --emit=exe tests/language/lp64.ccx -o "$tmp/lp64"
"$ccx" --emit=exe "$tmp/lp64.ir" -o "$tmp/lp64_from_ir"
cmp "$tmp/lp64" "$tmp/lp64_from_ir"
sed 's/^char unsigned;/char signed;/' targets/riscv64-linux-lp64.target > "$tmp/signed_char.target"
if "$ccx" --target-file="$tmp/signed_char.target" --emit=exe "$tmp/lp64.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "IR data layout does not match target" "$tmp/error"
cat > "$tmp/signed_char.ccx" <<'C'
module t.signed_char;
int main(void) {
    char byte = 255;
    return byte + 43;
}
C
"$ccx" --target-file="$tmp/signed_char.target" --emit=exe "$tmp/signed_char.ccx" -o "$tmp/signed_char"

"$ccx" --emit=ir tests/language/arrays.ccx -o "$tmp/arrays.ir"
"$ccx" --emit=exe tests/language/arrays.ccx -o "$tmp/arrays"
"$ccx" --emit=exe "$tmp/arrays.ir" -o "$tmp/arrays_from_ir"
cmp "$tmp/arrays" "$tmp/arrays_from_ir"
# Both union tails start at an offset that reduces the union's eight-byte alignment.
cat > "$tmp/union_tail_alignment.ccx" <<'SOURCE'
module tests.union_tail_alignment;
union Word { unsigned char first; unsigned long long bits; };
struct Triple { unsigned a, b, c; };
union Block { struct Triple first; unsigned long long words[3]; };
export unsigned long long read_unions(unsigned char byte, unsigned value)
{
    union Word word = {byte};
    union Block block = {{value, value, value}};
    return word.bits + block.words[2];
}
SOURCE
"$ccx" --target=riscv64-linux-lp64 --emit=ir "$tmp/union_tail_alignment.ccx" -o "$tmp/union_tail_alignment.ir"
sed -n 's/^  store \(i[0-9][0-9]*\) [^,]*, 0, align \([0-9][0-9]*\)$/\1 \2/p' \
    "$tmp/union_tail_alignment.ir" > "$tmp/union_tail_alignments"
cat > "$tmp/expected_union_tail_alignments" <<'ALIGNMENTS'
i8 1
i8 1
i8 1
i8 1
i8 1
i8 1
i8 1
i32 4
i32 4
i32 4
ALIGNMENTS
cmp "$tmp/expected_union_tail_alignments" "$tmp/union_tail_alignments"

"$ccx" --emit=ir tests/language/array_initializers.ccx -o "$tmp/array_initializers.ir"
"$ccx" --emit=exe tests/language/array_initializers.ccx -o "$tmp/array_initializers"
"$ccx" --emit=exe "$tmp/array_initializers.ir" -o "$tmp/array_initializers_from_ir"
"$ccx" --emit=ir tests/language/empty_initializers.ccx -o "$tmp/empty_initializers.ir"
"$ccx" --emit=exe tests/language/empty_initializers.ccx -o "$tmp/empty_initializers"
"$ccx" --emit=exe "$tmp/empty_initializers.ir" -o "$tmp/empty_initializers_from_ir"
"$ccx" -O1 --emit=exe tests/language/empty_initializers.ccx -o "$tmp/empty_initializers_optimized"
printf 'module tests.invalid;\nint main(void) { int values[] = {}; return 0; }\n' > "$tmp/empty_unsized.ccx"
single_reject 'empty_unsized.ccx:2:22: empty initializer cannot determine array size' "$tmp/empty_unsized.ccx"
printf 'module tests.invalid;\nstatic int values[] = {};\nint main(void) { return values[0]; }\n' > "$tmp/empty_unsized_static.ccx"
single_reject 'empty_unsized_static.ccx:2:1: empty initializer cannot determine array size' "$tmp/empty_unsized_static.ccx"
"$ccx" --emit=ir tests/language/string_initializers.ccx -o "$tmp/string_initializers.ir"
"$ccx" --emit=exe tests/language/string_initializers.ccx -o "$tmp/string_initializers"
"$ccx" --emit=exe "$tmp/string_initializers.ir" -o "$tmp/string_initializers_from_ir"
# A string initializer stores its bytes and clears the tail in bounded loops, so the operation
# count stays fixed as the array and the string grow.
{
    printf 'module t.long_string;\nint main(void) {\n    char text[30000] = "%s";\n' "$(repeat 'abcdefghij' 300)"
    printf '    char empty[30000] = "";\n'
    printf '    return text[2999] == 106 && !text[3000] && !text[29999] && !empty[29999] ? 42 : 1;\n}\n'
} > "$tmp/long_string.ccx"
"$ccx" --emit=ir "$tmp/long_string.ccx" -o "$tmp/long_string.ir"
test "$(grep -c '^  ' "$tmp/long_string.ir")" -lt 64
"$ccx" --emit=exe "$tmp/long_string.ccx" -o "$tmp/long_string"
printf 'module t.bad_string_array;\nchar bad[1] = "long";\n' > "$tmp/bad_string_array.ccx"
if "$ccx" --emit=obj "$tmp/bad_string_array.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'string initializer exceeds array bound' "$tmp/error"
printf 'module t.incomplete_array;\nint bad[] = { sizeof bad };\n' > "$tmp/incomplete_array.ccx"
if "$ccx" --emit=obj "$tmp/incomplete_array.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'incomplete array or object size exceeds limit' "$tmp/error"
test ! -e "$tmp/rejected"
"$ccx" --emit=ir tests/language/bitwise.ccx -o "$tmp/bitwise.ir"
"$ccx" --emit=exe tests/language/bitwise.ccx -o "$tmp/bitwise"
"$ccx" --emit=exe tests/language/boolean.ccx -o "$tmp/boolean"
reject_old_bool()
{
    printf 'module tests.invalid;\n%s\n' "$1" > "$tmp/old_bool.ccx"
    single_reject "old_bool.ccx:2:$2: _Bool was replaced by bool" "$tmp/old_bool.ccx"
}
reject_old_bool '_Bool flag; int main(void) { return flag; }' 1
reject_old_bool 'extern "C" void take(const _Bool flag); int main(void) { return 0; }' 28
reject_old_bool 'int main(void) { _Bool flag = 0; return flag; }' 18
reject_old_bool 'int main(void) { return (_Bool)1; }' 26
reject_old_bool 'static bool flag = (_Bool)1; int main(void) { return flag; }' 21
reject_old_bool 'static_assert(sizeof(_Bool) == 1); int main(void) { return 0; }' 22
reject_old_bool 'int _Bool; int main(void) { return _Bool; }' 5
for keyword in bool true false; do
    printf 'module tests.invalid;\nint %s;\n' "$keyword" > "$tmp/boolean_keyword.ccx"
    single_reject "boolean_keyword.ccx:2:5: keyword cannot be used as an identifier: $keyword" "$tmp/boolean_keyword.ccx"
done
printf 'module tests.invalid;\nimport target.layout as true;\n' > "$tmp/boolean_import.ccx"
single_reject 'boolean_import.ccx:2:25: keyword cannot be used as an identifier: true' "$tmp/boolean_import.ccx"
printf 'module tests.invalid;\nint main(void) { true = false; return 0; }\n' > "$tmp/boolean_lvalue.ccx"
single_reject 'boolean_lvalue.ccx:2:23: assignment requires a modifiable lvalue' "$tmp/boolean_lvalue.ccx"
for value in true 1 false '(false)' '(bool)0'; do
    printf 'module tests.invalid;\nstatic int *pointer = %s;\n' "$value" > "$tmp/boolean_pointer.ccx"
    single_reject 'boolean_pointer.ccx:2:1: static pointer initializer requires a null constant or symbol address' \
        "$tmp/boolean_pointer.ccx"
done
printf 'module tests.invalid;\nint main(void) { void *pointer = false; return pointer != 0; }\n' \
    > "$tmp/boolean_local_pointer.ccx"
single_reject 'boolean_local_pointer.ccx:2:23: incompatible C types' "$tmp/boolean_local_pointer.ccx"
for cast in '(void *)false' '(int *)true' '(void *)(bool)value' '(void *)value'; do
    printf 'module tests.invalid;\nint main(void) { bool value = false; return %s != 0; }\n' "$cast" \
        > "$tmp/boolean_pointer_cast.ccx"
    single_reject 'boolean_pointer_cast.ccx:2:45: cannot cast a boolean value to a pointer' \
        "$tmp/boolean_pointer_cast.ccx"
done
printf 'module tests.integer_pointer_cast;\nint main(void) { return (void *)0 != 0; }\n' \
    > "$tmp/integer_pointer_cast.ccx"
"$ccx" --emit=ir "$tmp/integer_pointer_cast.ccx" -o "$tmp/integer_pointer_cast.ir"
grep -Fq 'inttoptr ptr' "$tmp/integer_pointer_cast.ir"
printf 'target targets/riscv64-linux-lp64.target\nmodule tests.boolean tests/language/boolean.ccx\nentry tests.boolean\n' \
    > "$tmp/boolean.build"
"$ccx" build "$tmp/boolean.build" --emit=host-c -o "$tmp/boolean.c"
grep -Fq 'static _Bool literal_values[] = {((_Bool)1), ((_Bool)0)};' "$tmp/boolean.c"
grep -Fxq '/* bool true false _Bool text survives projection. */' "$tmp/boolean.c"
grep -Fq '"bool true false _Bool"' "$tmp/boolean.c"
clang=${CCX_TEST_CLANG:-$(command -v clang || true)}
if [ -n "$clang" ]; then
    "$clang" -std=c11 -Werror "$tmp/boolean.c" -o "$tmp/boolean_host"
    status=0
    "$tmp/boolean_host" || status=$?
    test "$status" = 42
else
    skip_check clang 'no Clang for the C11 boolean projection; set CCX_TEST_CLANG'
fi

if [ -n "$clang" ]; then
    "$ccx" build tools/abi.ccx --emit=host-c -o "$tmp/ccx-abi.h"
    "$clang" -std=c11 -fsyntax-only -Werror -DCCX_FUZZ_NAMESPACED_ABI -I"$tmp" tests/quality/fuzz.c
else
    skip_check clang 'no Clang for the projected fuzz ABI; set CCX_TEST_CLANG'
fi
"$ccx" --emit=exe tests/language/nullptr.ccx -o "$tmp/nullptr"
"$ccx" --emit=ir tests/language/nullptr.ccx -o "$tmp/nullptr.ir"
grep -Fq 'load volatile ptr' "$tmp/nullptr.ir"

printf 'target targets/riscv64-linux-lp64.target\nmodule tests.invalid %s/reject_nullptr.ccx\nentry tests.invalid\n' "$tmp" \
    > "$tmp/reject_nullptr.build"
reject_nullptr()
{
    printf 'module tests.invalid;\n%s\n' "$1" > "$tmp/reject_nullptr.ccx"
    diagnostic="reject_nullptr.ccx:2:$2: $3"
    single_reject "$diagnostic" "$tmp/reject_nullptr.ccx"
    if "$ccx" build "$tmp/reject_nullptr.build" --emit=host-c -o "$tmp/reject_nullptr.c" 2>"$tmp/error"; then
        printf 'host C projection unexpectedly accepted %s\n' "$1" >&2
        exit 1
    fi
    grep -Fq "$diagnostic" "$tmp/error"
    test ! -e "$tmp/reject_nullptr.c"
}
reject_nullptr 'int invalid = nullptr;' 1 'static integer initializer requires an integer'
reject_nullptr 'int invalid = (int)nullptr;' 15 'integer constant cast requires an integer operand'
reject_nullptr 'nullptr_t missing;' 1 'expected C type: nullptr_t'
reject_nullptr 'int main(void) { return (int)nullptr; }' 25 'unsupported scalar cast'
reject_nullptr 'int main(void) { return nullptr + 1; }' 33 'arithmetic requires integer operands'
reject_nullptr 'static_assert(nullptr == nullptr);' 15 'nullptr is not an integer constant expression'
reject_nullptr 'int nullptr;' 5 'keyword cannot be used as an identifier: nullptr'
reject_nullptr 'int main(void) { return nullptr < nullptr; }' 33 'unsupported comparison operand types'
reject_nullptr 'int main(void) { return 1 ? nullptr : 0; }' 27 'unsupported conditional operands'
# Only an explicit (bool) cast turns nullptr into a truth value.
nullptr_truth='nullptr converts to bool only by an explicit cast'
reject_nullptr 'int main(void) { if (nullptr) return 1; return 0; }' 22 "$nullptr_truth"
reject_nullptr 'int main(void) { return 1 && nullptr; }' 30 "$nullptr_truth"
reject_nullptr 'int main(void) { return !nullptr; }' 25 "$nullptr_truth"
reject_nullptr 'int main(void) { bool empty = nullptr; return empty ? 1 : 0; }' 23 "$nullptr_truth"
reject_nullptr 'bool empty = nullptr;' 1 "$nullptr_truth"
reject_nullptr 'int invalid = !nullptr;' 15 "$nullptr_truth"
reject_nullptr 'int invalid = nullptr ? 1 : 2;' 15 "$nullptr_truth"
reject_nullptr 'int invalid = 1 || nullptr;' 20 "$nullptr_truth"
# Only the literal has the nullptr type, so the C11 projection keeps a null pointer constant.
nullptr_result='conditional or comma expression cannot produce nullptr; cast it to the target pointer type'
reject_nullptr 'int main(void) { int (*cb)(void) = 1 ? nullptr : nullptr; return cb == nullptr; }' 38 "$nullptr_result"
reject_nullptr 'int main(void) { int *p = (0, nullptr); return p == nullptr; }' 31 "$nullptr_result"
reject_nullptr 'int *invalid = 1 ? nullptr : nullptr;' 18 "$nullptr_result"
# C does not treat an integer computed from nullptr as a null pointer constant.
reject_nullptr 'int main(void) { int *p = (int)(bool)nullptr; return p == nullptr; }' 22 'incompatible C types'
reject_nullptr 'int main(void) { int a = 0; int *p = &a; return p != (int)(bool)nullptr; }' 51 'incompatible C types'
reject_nullptr 'int *invalid = (int)(bool)nullptr; int main(void) { return invalid == nullptr; }' 1 'static pointer initializer requires a null constant or symbol address'
reject_nullptr 'int *invalid = nullptr != nullptr; int main(void) { return invalid == nullptr; }' 1 'static pointer initializer requires a null constant or symbol address'
# Check each folded operand before comparing pointers or selecting a common type for ?:.
reject_nullptr 'int invalid = (int *)nullptr == (int)(bool)nullptr; int main(void) { return invalid; }' 30 'incompatible C types'
reject_nullptr 'int invalid = (int *)nullptr == (0 && (bool)nullptr); int main(void) { return invalid; }' 30 'incompatible C types'
reject_nullptr 'int invalid = (int *)nullptr == (1 ? 0 : (int)(bool)nullptr); int main(void) { return invalid; }' 30 'incompatible C types'
reject_nullptr 'int *invalid = 1 ? (int)(bool)nullptr : (int *)nullptr; int main(void) { return invalid == nullptr; }' 18 'unsupported conditional operands'
reject_nullptr 'int *invalid = 1 ? (int *)nullptr : (nullptr != nullptr); int main(void) { return invalid == nullptr; }' 18 'unsupported conditional operands'
# Comma and assignment expressions cannot supply an implicit integer zero conversion.
reject_nullptr 'int main(void) { int *p = (nullptr, 0); return p == nullptr; }' 22 'incompatible C types'
reject_nullptr 'int main(void) { int *p = +(int)((void)0, 0); return p == nullptr; }' 22 'incompatible C types'
reject_nullptr 'int main(void) { int *p = +(bool)nullptr; return p == nullptr; }' 22 'incompatible C types'
reject_nullptr 'int main(void) { bool b = false; int *p = (int)(b = (bool)nullptr); return p == nullptr; }' 38 'incompatible C types'
reject_nullptr 'int main(void) { int n = 1; int *p = (n = 0); return p == nullptr; }' 33 'incompatible C types'

cat > "$tmp/nullptr_expression.ccx" <<'SOURCE'
module tests.nullptr_expression;
static bool zero = (bool)nullptr;
int main(void)
{
    nullptr;
    bool empty = (bool)nullptr;
    if ((bool)nullptr)
        return 1;
    return empty || zero || nullptr != 0 ? 2 : 42;
}
SOURCE
"$ccx" --emit=exe "$tmp/nullptr_expression.ccx" -o "$tmp/nullptr_expression"

printf 'target targets/riscv64-linux-lp64.target\nmodule tests.nullptr_fixture tests/language/nullptr.ccx\nentry tests.nullptr_fixture\n' \
    > "$tmp/nullptr.build"
"$ccx" build "$tmp/nullptr.build" --emit=host-c -o "$tmp/nullptr.c"
grep -Fxq 'typedef int __ccx_c_name_ccx_dmodule_dtests_dnullptr_ufixture_dnullptr_ut;' "$tmp/nullptr.c"
grep -Fq 'return ((void *)0);' "$tmp/nullptr.c"
grep -Fxq '/* nullptr and nullptr_t text survives projection. */' "$tmp/nullptr.c"
grep -Fq '"nullptr and nullptr_t"' "$tmp/nullptr.c"
if [ -n "$clang" ]; then
    "$clang" -std=c11 -pedantic-errors -Werror "$tmp/nullptr.c" -o "$tmp/nullptr_host"
    status=0
    "$tmp/nullptr_host" || status=$?
    test "$status" = 42
fi
# Static objects and automatic objects without padding or a union tail keep the source view.
cat > "$tmp/empty_view.ccx" <<'SOURCE'
module tests.empty_view;

struct Point {
    int *at;
    int x;
};

union Word { unsigned char tag; unsigned long long words[4]; };
union Full { unsigned long long words[4]; union Word inactive; };
struct Padded { char tag; int value; };
struct Plain { int x; int y; };
typedef unsigned long long U64;

/* Empty braces {} in comments and strings survive the host C view. */
static const char braces[] = "{}";
static int number = {};
static struct Point points[2] = {{}, {&number, 4}};
static union Word zero = {0};

static void idle(void) {}

int main(void)
{
    int local = {};
    int literal = (int){};
    U64 r[8] = {};
    struct Plain plain = {};
    struct Plain pair[2] = {{}, {3, 4}};
    union Full full = {0};
    union Full full_empty = {};
    struct Padded padded = {0};
    struct Padded many[16] = {0};
    idle();
    if (r[7] || plain.x || plain.y || pair[0].y || pair[1].x != 3 ||
        full.words[3] || full_empty.words[3] || zero.words[3] || padded.tag || padded.value ||
        many[0].tag || many[15].value)
        return 2;
    return braces[0] == '{' && !number && points[1].at == &number && !local && !literal ? 42 : 1;
}
SOURCE
printf 'target targets/riscv64-linux-lp64.target\nmodule tests.empty_view %s/empty_view.ccx\nentry tests.empty_view\n' "$tmp" \
    > "$tmp/empty_view.build"
"$ccx" build "$tmp/empty_view.build" --emit=host-c -o "$tmp/empty_view.c"
grep -Fxq 'static int number = {0};' "$tmp/empty_view.c"
grep -Fxq 'static struct Point points[2] = {{0}, {&number, 4}};' "$tmp/empty_view.c"
grep -Fxq '    int local = {0};' "$tmp/empty_view.c"
grep -Fxq '    int literal = (int){0};' "$tmp/empty_view.c"
grep -Fxq '    __ccx_c_name_ccx_dmodule_dtests_dempty_uview_dU64 r[8] = {0};' "$tmp/empty_view.c"
grep -Fxq '    struct Plain plain = {0};' "$tmp/empty_view.c"
grep -Fxq '    struct Plain pair[2] = {{0}, {3, 4}};' "$tmp/empty_view.c"
grep -Fxq 'static union Word zero = {0};' "$tmp/empty_view.c"
grep -Fxq '    union Full full = {0};' "$tmp/empty_view.c"
grep -Fxq '    union Full full_empty = {0};' "$tmp/empty_view.c"
grep -Fxq '    struct Padded padded = {0};' "$tmp/empty_view.c"
grep -Fxq '    struct Padded many[16] = {0};' "$tmp/empty_view.c"
grep -Fxq '/* Empty braces {} in comments and strings survive the host C view. */' "$tmp/empty_view.c"
grep -Fxq 'static const char braces[] = "{}";' "$tmp/empty_view.c"
grep -Fxq 'static void idle(void) {}' "$tmp/empty_view.c"
# Empty braces that must clear padding or a union tail use the host C from the IR.
printf 'target targets/riscv64-linux-lp64.target\nmodule tests.empty_initializers tests/language/empty_initializers.ccx\nentry tests.empty_initializers\n' \
    > "$tmp/empty_initializers.build"
"$ccx" build "$tmp/empty_initializers.build" --emit=host-c -o "$tmp/empty_initializers.c"
if grep -Fq 'struct Holder' "$tmp/empty_initializers.c"; then
    exit 1
fi
if [ -n "$clang" ]; then
    for view in empty_view empty_initializers; do
        "$clang" -std=c11 -pedantic-errors -Werror "$tmp/$view.c" -o "$tmp/${view}_host"
        status=0
        "$tmp/${view}_host" || status=$?
        test "$status" = 42
    done
fi
# The IR host view names C symbols with the label prefix of the compiler that builds it, so the
# view from an ELF or a Mach-O manifest links C code built for the host either way.
cat > "$tmp/empty_external.ccx" <<'SOURCE'
module tests.empty_external;
struct Padded { char tag; int value; };
struct Holder { struct Padded inner; long long wide; };
extern "C" long long next_value(void);
extern "C" int c_offset;
extern "C" int ccx_bias = 2;
extern "C" int ccx_seed(void) { return 5; }
int main(void)
{
    struct Holder holder = {{}, next_value()};
    if (holder.inner.tag || holder.inner.value || c_offset != 30)
        return 1;
    return (int)holder.wide + 5;
}
SOURCE
cat > "$tmp/empty_external_c.c" <<'SOURCE'
int c_offset = 30;
extern int ccx_bias;
int ccx_seed(void);
long long next_value(void) { return c_offset + ccx_seed() + ccx_bias; }
SOURCE
for view_target in riscv64-linux-lp64 aarch64-macos-lp64; do
    printf 'target targets/%s.target\nmodule tests.empty_external %s/empty_external.ccx\nentry tests.empty_external\n' \
        "$view_target" "$tmp" > "$tmp/empty_external.build"
    "$ccx" build "$tmp/empty_external.build" --emit=host-c -o "$tmp/empty_external_$view_target.c"
    grep -Fq '__asm__(CCX_NATIVE "next_value")' "$tmp/empty_external_$view_target.c"
    if [ -n "$clang" ]; then
        "$clang" -std=c11 -pedantic-errors -Werror "$tmp/empty_external_$view_target.c" "$tmp/empty_external_c.c" \
            -o "$tmp/empty_external_host"
        status=0
        "$tmp/empty_external_host" || status=$?
        test "$status" = 42
    fi
done

cat > "$tmp/nullptr_provider.ccx" <<'SOURCE'
module tests.nullptr_provider;
export int *result(void) { return nullptr; }
SOURCE
cat > "$tmp/nullptr_client.ccx" <<'SOURCE'
module tests.nullptr_client;
import tests.nullptr_provider as provider;
int main(void) { int *value = provider::result(); return value == nullptr ? 42 : 1; }
SOURCE
cat > "$tmp/nullptr_cache.build" <<MANIFEST
target targets/riscv64-linux-lp64.target
module tests.nullptr_provider $tmp/nullptr_provider.ccx
module tests.nullptr_client $tmp/nullptr_client.ccx
entry tests.nullptr_client
MANIFEST
"$ccx" build "$tmp/nullptr_cache.build" --cache-dir="$tmp/nullptr_cache" -o "$tmp/nullptr_cold"
"$ccx" build "$tmp/nullptr_cache.build" --cache-dir="$tmp/nullptr_cache" --stats="$tmp/nullptr_warm.stats" -o "$tmp/nullptr_warm"
grep -Fxq 'reused 2' "$tmp/nullptr_warm.stats"
cmp "$tmp/nullptr_cold" "$tmp/nullptr_warm"
# The cached client still expects an object pointer.
cat > "$tmp/nullptr_provider.ccx" <<'SOURCE'
module tests.nullptr_provider;
export bool result(void) { return false; }
SOURCE
if "$ccx" build "$tmp/nullptr_cache.build" --cache-dir="$tmp/nullptr_cache" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -Fq 'incompatible C types' "$tmp/error"
test ! -e "$tmp/rejected"

"$ccx" --emit=ir tests/language/integer_widths.ccx -o "$tmp/integer_widths.ir"
"$ccx" --emit=exe "$tmp/integer_widths.ir" -o "$tmp/integer_widths"
grep -q 'load i16s' "$tmp/integer_widths.ir"
grep -q 'load i16u' "$tmp/integer_widths.ir"
"$ccx" --emit=exe tests/language/layout_c11.ccx -o "$tmp/layout_c11"
printf 'module tests.alignment_expression;\nint main(void) { alignof(int); return 0; }\n' > "$tmp/alignof_statement.ccx"
"$ccx" --emit=obj "$tmp/alignof_statement.ccx" -o "$tmp/alignof_statement.o"
printf 'module tests.invalid;\nint main(void) { return _Alignof(int); }\n' > "$tmp/old_alignof.ccx"
single_reject 'old_alignof.ccx:2:25: _Alignof was replaced by alignof' "$tmp/old_alignof.ccx"
printf 'module tests.invalid;\nint alignof;\n' > "$tmp/alignof_keyword.ccx"
single_reject 'alignof_keyword.ccx:2:5: keyword cannot be used as an identifier: alignof' "$tmp/alignof_keyword.ccx"
cat > "$tmp/offsetof_statement.ccx" <<'C'
module tests.offset_expression;
struct S { int value; };
static void *null_pointer = offsetof(struct S, value);
int main(void) { offsetof(struct S, value); return null_pointer != 0; }
C
"$ccx" --emit=ir "$tmp/offsetof_statement.ccx" -o "$tmp/offsetof_statement.ir"
grep -Fxq 'local global @ccx.module.tests.offset_expression.null_pointer data 8, 8;' "$tmp/offsetof_statement.ir"
printf 'module tests.invalid;\nstruct S { int value; }; int main(void) { return __builtin_offsetof(struct S, value); }\n' \
    > "$tmp/old_offsetof.ccx"
single_reject 'old_offsetof.ccx:2:50: __builtin_offsetof was replaced by offsetof' "$tmp/old_offsetof.ccx"
printf 'module tests.invalid;\nint offsetof;\n' > "$tmp/offsetof_keyword.ccx"
single_reject 'offsetof_keyword.ccx:2:5: keyword cannot be used as an identifier: offsetof' "$tmp/offsetof_keyword.ccx"
printf 'module tests.invalid;\nint __builtin_offsetof;\n' > "$tmp/old_offsetof_identifier.ccx"
single_reject 'old_offsetof_identifier.ccx:2:5: __builtin_offsetof was replaced by offsetof' "$tmp/old_offsetof_identifier.ccx"
printf 'target targets/riscv64-linux-lp64.target\nmodule tests.layout_c11 tests/language/layout_c11.ccx\nentry tests.layout_c11\n' \
    > "$tmp/layout_c11.build"
"$ccx" build "$tmp/layout_c11.build" --emit=host-c -o "$tmp/layout_c11.c"
grep -Fq '_Alignof(struct Outer)' "$tmp/layout_c11.c"
grep -Fq '__builtin_offsetof(struct Outer, items[2].leaf)' "$tmp/layout_c11.c"
grep -Fxq '/* offsetof(struct Outer, first) text survives projection. */' "$tmp/layout_c11.c"
grep -Fq '"offsetof(struct Outer, last)"' "$tmp/layout_c11.c"
grep -Fq '/* #attr[noreturn] text survives projection. */' "$tmp/layout_c11.c"
grep -Fxq '_Noreturn static void stop(void)' "$tmp/layout_c11.c"
if [ -n "$clang" ]; then
    "$clang" -std=c11 -pedantic-errors -Werror "$tmp/layout_c11.c" -o "$tmp/layout_c11_host"
    status=0
    "$tmp/layout_c11_host" || status=$?
    test "$status" = 42
fi
"$ccx" --emit=ir tests/language/unions.ccx -o "$tmp/unions.ir"
"$ccx" --emit=exe "$tmp/unions.ir" -o "$tmp/unions"
printf 'module t.bad_union;\nunion Clash { int n; }; struct Clash value;\n' > "$tmp/bad_union.ccx"
if "$ccx" --emit=obj "$tmp/bad_union.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'tag already names a different record kind: ccx.module.t.bad_union.Clash' "$tmp/error"
test ! -e "$tmp/rejected"
printf 'module t.bad_static_assert;\nstatic_assert(0, "broken layout");\n' > "$tmp/bad_static_assert.ccx"
if "$ccx" --emit=obj "$tmp/bad_static_assert.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'static assertion failed: broken layout' "$tmp/error"
test ! -e "$tmp/rejected"
"$ccx" --emit=exe tests/language/static_assertions.ccx -o "$tmp/static_assertions"
printf 'module tests.invalid;\nstatic_assert(false);\n' > "$tmp/no_message_assert.ccx"
single_reject 'no_message_assert.ccx:2:1: static assertion failed' "$tmp/no_message_assert.ccx"
grep -Fxq "$tmp/no_message_assert.ccx:2:1: static assertion failed" "$tmp/error"
printf 'module tests.invalid;\nstruct Entry { static_assert(0, "field " "check"); int value; };\n' \
    > "$tmp/member_assert.ccx"
single_reject 'member_assert.ccx:2:16: static assertion failed: field check' "$tmp/member_assert.ccx"
printf 'module tests.invalid;\nint main(void) { static_assert(0); return 0; }\n' > "$tmp/block_assert.ccx"
single_reject 'block_assert.ccx:2:18: static assertion failed' "$tmp/block_assert.ccx"
printf 'module tests.invalid;\nstatic_assert(1, 5);\n' > "$tmp/bad_assert_message.ccx"
single_reject 'bad_assert_message.ccx:2:1: static assertion requires a string literal' "$tmp/bad_assert_message.ccx"
printf 'module tests.invalid;\nint static_assert;\n' > "$tmp/assert_keyword.ccx"
single_reject 'assert_keyword.ccx:2:5: keyword cannot be used as an identifier: static_assert' "$tmp/assert_keyword.ccx"
printf 'module tests.invalid;\n_Static_assert(1, "old spelling");\n' > "$tmp/old_file_assert.ccx"
single_reject 'old_file_assert.ccx:2:1: _Static_assert was replaced by static_assert' "$tmp/old_file_assert.ccx"
printf 'module tests.invalid;\nint main(void) { _Static_assert(1, "old spelling"); return 0; }\n' > "$tmp/old_block_assert.ccx"
single_reject 'old_block_assert.ccx:2:18: _Static_assert was replaced by static_assert' "$tmp/old_block_assert.ccx"
printf 'module tests.invalid;\nstruct Entry { _Static_assert(1, "old spelling"); int value; };\n' > "$tmp/old_member_assert.ccx"
single_reject 'old_member_assert.ccx:2:16: _Static_assert was replaced by static_assert' "$tmp/old_member_assert.ccx"
printf 'target targets/riscv64-linux-lp64.target\nmodule tests.static_assertions tests/language/static_assertions.ccx\nentry tests.static_assertions\n' \
    > "$tmp/static_assertions.build"
"$ccx" build "$tmp/static_assertions.build" --emit=host-c -o "$tmp/static_assertions.c"
grep -Fxq '_Static_assert(1, "");' "$tmp/static_assertions.c"
grep -Fxq '/* static_assert and alignof(int) text in comments survives the host C view. */' "$tmp/static_assertions.c"
grep -Fq '"static_assert " "message with alignof(int)"' "$tmp/static_assertions.c"
if [ -n "$clang" ]; then
    "$clang" -std=c11 -pedantic-errors -Werror "$tmp/static_assertions.c" -o "$tmp/static_assertions_host"
    status=0
    "$tmp/static_assertions_host" || status=$?
    test "$status" = 42
fi
"$ccx" --emit=exe "$tmp/bitwise.ir" -o "$tmp/bitwise_from_ir"
cmp "$tmp/bitwise" "$tmp/bitwise_from_ir"

"$ccx" --emit=ir tests/language/switch.ccx -o "$tmp/switch.ir"
"$ccx" --emit=exe tests/language/switch.ccx -o "$tmp/switch"
"$ccx" --emit=exe "$tmp/switch.ir" -o "$tmp/switch_from_ir"
"$ccx" --emit=ir tests/language/volatile.ccx -o "$tmp/volatile.ir"
test "$(grep -c 'load volatile i16u ' "$tmp/volatile.ir")" -eq 7
test "$(grep -c 'store volatile i16 ' "$tmp/volatile.ir")" -eq 1
grep -q 'load volatile ptr ' "$tmp/volatile.ir"
grep -q 'load volatile i32 ' "$tmp/volatile.ir"
grep -q 'load volatile i16u .*, align 2$' "$tmp/volatile.ir"
grep -q 'load volatile ptr .*, align 8$' "$tmp/volatile.ir"
"$ccx" --emit=exe "$tmp/volatile.ir" -o "$tmp/volatile"
"$ccx" --emit=exe tests/ir/memory_alignment.ir -o "$tmp/memory_alignment"
sed 's/align 2/align 3/' tests/ir/memory_alignment.ir > "$tmp/bad_alignment.ir"
if "$ccx" --emit=exe "$tmp/bad_alignment.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'invalid memory access alignment' "$tmp/error"
sed 's/store i64/store volatile i64/' tests/ir/memory_alignment.ir > "$tmp/unaligned_volatile.ir"
if "$ccx" --emit=exe "$tmp/unaligned_volatile.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'target cannot encode an unaligned volatile access: riscv64-linux-lp64' "$tmp/error"
test ! -e "$tmp/rejected"
printf 'module t.bad_volatile;\nvoid bad(volatile int *p) { int *q = p; }\n' > "$tmp/bad_volatile.ccx"
if "$ccx" --emit=obj "$tmp/bad_volatile.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'discarded volatile qualifier' "$tmp/error"
printf 'module t.bad_volatile;\nvoid bad(volatile const int *p) { *p = 2; }\n' > "$tmp/bad_volatile.ccx"
if "$ccx" --emit=obj "$tmp/bad_volatile.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'assignment requires a modifiable lvalue' "$tmp/error"
test ! -e "$tmp/rejected"

"$ccx" --emit=ir tests/language/goto.ccx -o "$tmp/goto.ir"
"$ccx" --emit=exe "$tmp/goto.ir" -o "$tmp/goto"
printf 'module t.bad_goto;\nvoid bad(void) { goto missing; }\n' > "$tmp/bad_goto.ccx"
if "$ccx" --emit=obj "$tmp/bad_goto.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'undefined C label: missing' "$tmp/error"
printf 'module t.bad_goto;\nvoid bad(void) { there: ; there: ; }\n' > "$tmp/bad_goto.ccx"
if "$ccx" --emit=obj "$tmp/bad_goto.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'duplicate C label: there' "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/duplicate_cases.ccx" <<'C'
module t.duplicate_cases;
int bad(unsigned n) { switch (n) { case -1: return 0; case 0xffffffffU: return 1; } return 2; }
C
if "$ccx" --emit=obj "$tmp/duplicate_cases.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "duplicate case value" "$tmp/error"
cat > "$tmp/duplicate_defaults.ccx" <<'C'
module t.duplicate_defaults;
int bad(int n) { switch (n) { default: return 0; default: return 1; } }
C
if "$ccx" --emit=obj "$tmp/duplicate_defaults.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "duplicate default label" "$tmp/error"
printf 'module t.missing_switch;\nint bad(void) { case 0: return 0; }\n' > "$tmp/missing_switch.ccx"
if "$ccx" --emit=obj "$tmp/missing_switch.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "case or default label outside a switch" "$tmp/error"
printf 'module t.bad_switch_type;\nint bad(int *ptr) { switch (ptr) { default: return 0; } }\n' > "$tmp/bad_switch_type.ccx"
if "$ccx" --emit=obj "$tmp/bad_switch_type.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "switch requires an integer expression" "$tmp/error"
cat > "$tmp/vla.ccx" <<'C'
module t.vla;
int use(int n) { int array[n]; return array[0]; }
C
if "$ccx" --emit=obj "$tmp/vla.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "expected integer constant expression: n" "$tmp/error"
printf 'module t.bad_bound;\nint bad[12 / 0];\n' > "$tmp/bad_bound.ccx"
if "$ccx" --emit=obj "$tmp/bad_bound.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "division by zero in constant expression" "$tmp/error"
printf 'module t.overflow;\nenum Bad { Overflow = 2147483647 + 1 };\n' > "$tmp/overflow.ccx"
if "$ccx" --emit=obj "$tmp/overflow.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "signed overflow in constant expression" "$tmp/error"
printf 'module t.large_enum;\nenum Bad { TooLarge = 4294967295U };\n' > "$tmp/large_enum.ccx"
if "$ccx" --emit=obj "$tmp/large_enum.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "enumerator is outside the range of int" "$tmp/error"
test ! -e "$tmp/rejected"

"$ccx" --emit=ir tests/language/constant_expressions.ccx -o "$tmp/constant_expressions.ir"
"$ccx" --emit=exe tests/language/constant_expressions.ccx -o "$tmp/constant_expressions"
"$ccx" --emit=exe "$tmp/constant_expressions.ir" -o "$tmp/constant_expressions_from_ir"
# Arguments: one line of the module, then the column and message of the expected diagnostic.
reject_constant()
{
    printf 'module t.bad_constant;\n%s\n' "$1" > "$tmp/bad_constant.ccx"
    if "$ccx" --emit=obj "$tmp/bad_constant.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
        exit 1
    fi
    grep -Fq "bad_constant.ccx:2:$2: $3" "$tmp/error"
    test ! -e "$tmp/rejected"
}
reject_constant 'int bad[(int *)0 == 0];' 9 'integer constant expression can only cast to an integer type'
reject_constant 'struct S { int x; }; enum { E = (struct S)1 };' 33 'integer constant expression can only cast to an integer type'
reject_constant 'static_assert((void)0, "void");' 15 'integer constant expression can only cast to an integer type'
reject_constant 'static_assert(_Alignof(int) == 4);' 15 '_Alignof was replaced by alignof'
reject_constant 'static_assert(alignof(void) == 1);' 15 'type has no object layout'
reject_constant 'int *bad = alignof(int);' 1 'static pointer initializer requires a null constant or symbol address'
reject_constant 'struct S { int value; }; static_assert(__builtin_offsetof(struct S, value) == 0);' 40 \
    '__builtin_offsetof was replaced by offsetof'
reject_constant 'struct S { int items[2]; }; static_assert(offsetof(struct S, items[2]) == 0);' 43 \
    'offsetof array index is out of bounds'
reject_constant 'struct S { int items[2]; }; static_assert(offsetof(struct S, items[-1]) == 0);' 43 \
    'offsetof array index is out of bounds'
reject_constant 'struct S { int value; }; static_assert(offsetof(struct S, value[0]) == 0);' 40 \
    'offsetof subscript requires an array member'
reject_constant 'struct S { int first; int second; }; int *bad = offsetof(struct S, second);' 38 \
    'static pointer initializer requires a null constant or symbol address'
reject_constant 'int *null = (int *)0;' 13 'integer constant expression can only cast to an integer type'
reject_constant 'int bad[1 && 1 / 0];' 16 'division by zero in constant expression'
reject_constant 'int bad[0 || 2147483647 + 1];' 25 'signed overflow in constant expression'
reject_constant 'int bad[1 ? 1 / 0 : 1];' 15 'division by zero in constant expression'
reject_constant 'int bad[0 ? 1 : (unsigned)1 % 0];' 29 'division by zero in constant expression'
reject_constant 'long bad = 1 && 1 % 0;' 19 'division by zero in constant expression'
reject_constant 'int bad(int x) { switch (x) { case 0 ? 1 : 1 << 40: return 1; } return 0; }' 46 'invalid shift count in constant expression'
reject_constant 'int bad[0 && sizeof(char[1 / 0])];' 28 'division by zero in constant expression'
reject_constant 'int x; int bad[0 && x];' 21 'expected integer constant expression: x'
reject_constant 'int bad[1 ? 2 3];' 15 'expected token: :'
reject_constant 'int table[4]; int *bad = table + 1 ? 2 : 3;' 36 'expected token: ;'

"$ccx" --emit=ir tests/language/block_static.ccx -o "$tmp/block_static.ir"
grep -q 'local global @ccx.static.* bss' "$tmp/block_static.ir"
grep -q 'local global @ccx.static.* rodata' "$tmp/block_static.ir"
"$ccx" --emit=exe tests/language/block_static.ccx -o "$tmp/block_static"
"$ccx" --emit=exe "$tmp/block_static.ir" -o "$tmp/block_static_from_ir"
cat > "$tmp/bad_static.ccx" <<'C'
module t.bad_static;
int f(void) { return 42; }
int g(void) { static int value = f(); return value; }
C
if "$ccx" --emit=obj "$tmp/bad_static.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'expected integer constant expression' "$tmp/error"
test ! -e "$tmp/rejected"

# A tentative definition and a later initializer produce one private initialized object.
cat > "$tmp/tentative.ccx" <<'CCX'
module t.tentative;
int counter;
int counter = 6;
int main(void) { return counter + 36; }
CCX
"$ccx" --emit=ir "$tmp/tentative.ccx" -o "$tmp/tentative.ir"
test "$(grep '^local global @ccx\.module\.t\.tentative\.counter ' "$tmp/tentative.ir")" = \
    'local global @ccx.module.t.tentative.counter data 4, 4 = {6};'
sed 's/^int counter;$/int counter = 5;/' "$tmp/tentative.ccx" > "$tmp/duplicate_initializer.ccx"
single_reject 'duplicate C global initializer: ccx.module.t.tentative.counter' "$tmp/duplicate_initializer.ccx"

# A zero initializer keeps a writable object in initialized data, so a program whose uninitialized
# objects fill BSS still links on every target.
cat > "$tmp/full_bss.ccx" <<'EOF'
module tests.full_bss;
static unsigned char scratch[33554432];
static int zero = 0;
int main(void) { return scratch[33554431] + zero + 42; }
EOF
"$ccx" --emit=ir "$tmp/full_bss.ccx" -o "$tmp/full_bss.ir"
grep -q '^local global @ccx\.module\.tests\.full_bss\.scratch bss 33554432, 1;$' "$tmp/full_bss.ir"
grep -q '^local global @ccx\.module\.tests\.full_bss\.zero data 4, 4;$' "$tmp/full_bss.ir"
"$ccx" --emit=exe "$tmp/full_bss.ccx" -o "$tmp/full_bss"
for id in aarch64-linux-lp64 x86-64-linux-lp64 aarch64-macos-lp64 x86-64-macos-lp64; do
    "$ccx" --target="$id" --emit=exe "$tmp/full_bss.ccx" -o "$tmp/full_bss-$id"
done

printf 'module t.data_reloc_defs;\nextern "C" int counter = 41;\nextern "C" int increment(int value) { return value + 1; }\n' \
    > "$tmp/data_reloc_defs.ccx"
"$ccx" --emit=obj "$tmp/data_reloc_defs.ccx" -o "$tmp/data_reloc_defs.o"
"$ccx" --emit=obj tests/language/data_relocations.ccx -o "$tmp/data_reloc.o"
"$ccx" --emit=ir tests/language/data_relocations.ccx -o "$tmp/data_reloc.ir"
grep -Fxq 'local global @ccx.module.tests.data_relocations.null_pointer data 8, 8;' "$tmp/data_reloc.ir"
grep -q 'reloc @ccx.module.tests.data_relocations.address, 0, @counter;' "$tmp/data_reloc.ir"
grep -q 'reloc @ccx.module.tests.data_relocations.entries, 8, @increment;' "$tmp/data_reloc.ir"
"$ccx" --emit=obj "$tmp/data_reloc.ir" -o "$tmp/data_reloc_from_ir.o"
cmp "$tmp/data_reloc.o" "$tmp/data_reloc_from_ir.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/data_reloc.o" "$tmp/data_reloc_defs.o" -o "$tmp/data_reloc"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/data_reloc_defs.o" "$tmp/data_reloc_from_ir.o" -o "$tmp/data_reloc_reversed"
{ sed -n 1p tests/language/data_relocations.ccx
  printf 'extern "C" int counter = 41;\nextern "C" int increment(int value) { return value + 1; }\n'
  sed 1d tests/language/data_relocations.ccx; } > "$tmp/direct_data_reloc.ccx"
"$ccx" --emit=exe "$tmp/direct_data_reloc.ccx" -o "$tmp/data_reloc_direct"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/data_reloc.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'undefined linked symbol: counter' "$tmp/error"
cat > "$tmp/bad_data_reloc.ir" <<'IR'
ir 1
target riscv64-linux-lp64
global @x data 4, 4 = {42};
global @ptr rodata 8, 8;
reloc @ptr, 1, @x;
IR
if "$ccx" --emit=obj "$tmp/bad_data_reloc.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'data relocation exceeds initialized storage' "$tmp/error"
sed '/^reloc.absolute /d' targets/riscv64-linux-lp64.target > "$tmp/no_data_reloc.target"
if "$ccx" --target-file="$tmp/no_data_reloc.target" --emit=obj "$tmp/data_reloc.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'target lacks an absolute data relocation' "$tmp/error"
test ! -e "$tmp/rejected"

"$ccx" --emit=ir tests/language/aggregate_returns.ccx -o "$tmp/aggregate_returns.ir"
grep -q 'call byval(16, 8) %[a-z0-9]*, @pair' "$tmp/aggregate_returns.ir"
grep -q 'icall byval(3, 1)' "$tmp/aggregate_returns.ir"
"$ccx" --emit=exe "$tmp/aggregate_returns.ir" -o "$tmp/aggregate_returns_from_ir"
"$ccx" --emit=exe tests/language/aggregate_returns.ccx -o "$tmp/aggregate_returns"
awk '
    /\/\* Callee definitions \*\// { callee = 1; next }
    /\/\* Caller definition \*\// { caller = 1; next }
    !callee || caller
' tests/language/aggregate_returns.ccx > "$tmp/aggregate_caller.ccx"
sed '/^\/\* Caller definition \*\//,$d' tests/language/aggregate_returns.ccx > "$tmp/aggregate_callee.ccx"
"$ccx" --emit=obj "$tmp/aggregate_caller.ccx" -o "$tmp/aggregate_caller.o"
"$ccx" --emit=obj "$tmp/aggregate_callee.ccx" -o "$tmp/aggregate_callee.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/aggregate_caller.o" "$tmp/aggregate_callee.o" -o "$tmp/aggregate_linked"

cat > "$tmp/mismatched_aggregate.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @pair(%a: i32, %b: i32) -> ptr {
entry:
  ret 0
}
IR
"$ccx" --emit=obj "$tmp/mismatched_aggregate.ir" -o "$tmp/mismatched_aggregate.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/aggregate_caller.o" "$tmp/mismatched_aggregate.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'incompatible linked function signatures: pair' "$tmp/error"
test ! -e "$tmp/rejected"

"$ccx" --emit=ir tests/language/byval.ccx -o "$tmp/byval.ir"
grep -q 'byval(12, 4)' "$tmp/byval.ir"
grep -q 'icall i32 .*byval(2, 1)' "$tmp/byval.ir"
"$ccx" --emit=exe "$tmp/byval.ir" -o "$tmp/byval_from_ir"
"$ccx" --emit=exe tests/language/byval.ccx -o "$tmp/byval"
cmp "$tmp/byval" "$tmp/byval_from_ir"

cat > "$tmp/byval_caller.ir" <<'IR'
ir 1
target riscv64-linux-lp64
extern @callee(%arg: byval(12, 4)) -> i32;
func @main() -> i32 {
entry:
  %object = alloc 12, 4
  %answer = call i32 @callee(%object)
  ret %answer
}
IR
cat > "$tmp/byval_callee.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @callee(%arg: byval(16, 8)) -> i32 {
entry:
  ret 42
}
IR
"$ccx" --emit=obj "$tmp/byval_caller.ir" -o "$tmp/byval_caller.o"
"$ccx" --emit=obj "$tmp/byval_callee.ir" -o "$tmp/byval_callee.o"
if "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/byval_caller.o" "$tmp/byval_callee.o" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "incompatible linked function signatures: callee" "$tmp/error"
sed 's/byval(16, 8)/byval(16, 3)/' "$tmp/byval_callee.ir" > "$tmp/byval_invalid.ir"
if "$ccx" --emit=obj "$tmp/byval_invalid.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "invalid byval size or alignment" "$tmp/error"

cat > "$tmp/stop.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @stop() -> void {
entry:
  unreachable
}
IR
"$ccx" --emit=ir tests/language/noreturn.ccx -o "$tmp/noreturn.ir"
awk '/^  call void @stop\(\)$/ { getline; if ($0 == "  unreachable") found = 1 } END { exit !found }' \
    "$tmp/noreturn.ir"
"$ccx" --emit=obj "$tmp/noreturn.ir" -o "$tmp/noreturn.o"
"$ccx" --emit=obj "$tmp/stop.ir" -o "$tmp/stop.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/noreturn.o" "$tmp/stop.o" -o "$tmp/noreturn"
reject_function_attribute()
{
    printf 'module t.invalid_noreturn;\n%s\n' "$1" > "$tmp/invalid_function_attribute.ccx"
    single_reject "invalid_function_attribute.ccx:2:$2" "$tmp/invalid_function_attribute.ccx"
}
reject_function_attribute '#attr[noreturn] void stop(void) { return; }' '35: noreturn function cannot return'
reject_function_attribute '#attr[noreturn] void stop(void) {}' '1: control reaches end of noreturn function'
reject_function_attribute '#attr[] int value;' '1: #attr requires a function declaration: value'
reject_function_attribute '#attr[noreturn(1)] void stop(void);' '15: noreturn attribute takes no arguments'
reject_function_attribute '#attr[unknown] void stop(void);' '7: unknown function attribute: unknown'
reject_function_attribute '#attr[noreturn, noreturn] extern "C" void stop(void); int main(void) { return 0; }' \
    '17: duplicate function attribute: noreturn'
reject_function_attribute '#attr[,noreturn] void stop(void);' '7: unknown function attribute: ,'
reject_function_attribute '#attr[noreturn,,] void stop(void);' '16: unknown function attribute: ,'
reject_function_attribute 'export #attr[noreturn] void stop(void);' '8: #attr must precede export'
reject_function_attribute '#attr[noreturn]' '1: #attr requires a function declaration'
reject_function_attribute '_Noreturn extern "C" void stop(void); int main(void) { return 0; }' \
    '1: _Noreturn was replaced by #attr[noreturn]'
reject_function_attribute 'extern "C" _Noreturn void stop(void); int main(void) { return 0; }' \
    '12: _Noreturn was replaced by #attr[noreturn]'
reject_function_attribute 'int main(void) { int _Noreturn = 1; return _Noreturn; }' \
    '22: _Noreturn was replaced by #attr[noreturn]'
reject_function_attribute 'struct S { int _Noreturn; }; int main(void) { return 0; }' \
    '16: _Noreturn was replaced by #attr[noreturn]'
reject_function_attribute 'void f(int _Noreturn); int main(void) { return 0; }' \
    '12: _Noreturn was replaced by #attr[noreturn]'
reject_function_attribute 'enum E { _Noreturn }; int main(void) { return 0; }' \
    '10: _Noreturn was replaced by #attr[noreturn]'
reject_function_attribute 'void stop(#attr[noreturn] int status);' '11: expected identifier: #'
reject_function_attribute '[[noreturn]] void stop(void);' '1: expected identifier: ['
reject_function_attribute 'void stop [[noreturn]] (void);' '12: expected identifier: ['

printf 'module tests.invalid;\nint main(void) { unreachable(1); }\n' > "$tmp/unreachable_arguments.ccx"
single_reject 'unreachable_arguments.ccx:2:30: unreachable() takes no arguments' "$tmp/unreachable_arguments.ccx"
printf 'module tests.invalid;\nint unreachable; int main(void) { return unreachable; }\n' \
    > "$tmp/unreachable_keyword.ccx"
single_reject 'unreachable_keyword.ccx:2:5: keyword cannot be used as an identifier: unreachable' \
    "$tmp/unreachable_keyword.ccx"
printf 'module tests.invalid;\nstatic_assert(unreachable());\n' > "$tmp/unreachable_constant.ccx"
single_reject 'unreachable_constant.ccx:2:15: unreachable() is not an integer constant expression' \
    "$tmp/unreachable_constant.ccx"
printf 'module tests.invalid;\nint main(void) { return unreachable(); }\n' > "$tmp/unreachable_value.ccx"
single_reject 'unreachable_value.ccx:2:18: incompatible C types' "$tmp/unreachable_value.ccx"

printf 'module tests.unevaluated;\nint main(void) { return sizeof((unreachable(), 42)); }\n' \
    > "$tmp/unevaluated_unreachable.ccx"
"$ccx" -O1 --emit=ir "$tmp/unevaluated_unreachable.ccx" -o "$tmp/unevaluated_unreachable.ir"
grep -Fxq '  ret 4' "$tmp/unevaluated_unreachable.ir"
if grep -Fxq '  unreachable' "$tmp/unevaluated_unreachable.ir"; then exit 1; fi

printf 'target targets/riscv64-linux-lp64.target\nmodule tests.unreachable_fixture tests/language/unreachable.ccx\nentry tests.unreachable_fixture\n' \
    > "$tmp/unreachable.build"
"$ccx" build "$tmp/unreachable.build" --emit=host-c -o "$tmp/unreachable.c"
grep -Fq '__builtin_trap()' "$tmp/unreachable.c"
grep -Fq '/* unreachable() text survives projection. */' "$tmp/unreachable.c"
grep -Fq '"unreachable()"' "$tmp/unreachable.c"
if [ -n "$clang" ]; then
    "$clang" -std=c11 -pedantic-errors -Werror "$tmp/unreachable.c" -o "$tmp/unreachable_host"
    expect_trap SIGILL,SIGTRAP "$tmp/unreachable_host"
fi

cat > "$tmp/trap.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @trap() -> void {
entry:
  unreachable
}
IR
printf 'module tests.source_trap;\nextern "C" void trap(void) { unreachable(); }\n' > "$tmp/source_trap.ccx"
for profile in riscv64-linux-lp64 riscv64-none-lp64 aarch64-linux-lp64 x86-64-linux-lp64 \
               aarch64-macos-lp64 x86-64-macos-lp64 x86-64-windows-llp64; do
    sed "s/^target riscv64-linux-lp64$/target $profile/" "$tmp/trap.ir" > "$tmp/trap-$profile.ir"
    "$ccx" --emit=bin "$tmp/trap-$profile.ir" -o "$tmp/trap-$profile.bin"
    "$ccx" --target="$profile" --emit=ir "$tmp/source_trap.ccx" -o "$tmp/source_trap.ir"
    grep -Fxq '  unreachable' "$tmp/source_trap.ir"
    "$ccx" --emit=bin "$tmp/source_trap.ir" -o "$tmp/source_trap.bin"
    cmp "$tmp/trap-$profile.bin" "$tmp/source_trap.bin"
done
test "$(od -An -tx1 -v "$tmp/trap-riscv64-linux-lp64.bin" | tr -d '[:space:]')" = 73001000
"$ccx" build tools/parse.ccx --emit=obj -o "$tmp/own_parse.o"
"$ccx" build tools/main.ccx --emit=obj -o "$tmp/own_main.o"
cat > "$tmp/string_runtime.ccx" <<'MANIFEST'
target targets/riscv64-linux-lp64.target
module runtime.string runtime/string.ccx
MANIFEST
"$ccx" build "$tmp/string_runtime.ccx" --emit=obj -o "$tmp/runtime_string.o"
"$ccx" build tests/modules/bytes_host.ccx --emit=obj -o "$tmp/runtime_bytes.o"
"$ccx" build tools/ir_write.ccx --emit=obj -o "$tmp/own_ir_write.o"
"$ccx" build tools/ir.ccx --emit=obj -o "$tmp/own_ir.o"
"$ccx" build tools/target.ccx --emit=obj -o "$tmp/own_target.o"
"$ccx" build tools/parser_bootstrap.ccx --emit=obj -o "$tmp/own_test.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/own_test.o" "$tmp/own_parse.o" "$tmp/runtime_string.o" "$tmp/runtime_bytes.o" -o "$tmp/parser_bootstrap"
cat > "$tmp/linux_runtime.ccx" <<'MANIFEST'
target targets/riscv64-linux-lp64.target
module ccx.location src/location.ccx
module runtime.linux runtime/linux.ccx
entry runtime.linux
MANIFEST
"$ccx" build "$tmp/linux_runtime.ccx" --emit=obj -o "$tmp/runtime_linux.o"
"$ccx" build "$tmp/linux_runtime.ccx" --emit=host-c -o "$tmp/linux_host.c"
grep -Fq 'syscall3((64), fd' "$tmp/linux_host.c"
grep -Fq '#include "linux_host.c.deps.h"' "$tmp/linux_host.c"
grep -Fq '} __ccx_c_name_ccx_dmodule_dccx_dlocation_dLocation;' "$tmp/linux_host.c.deps.h"
"$ccx" build "$tmp/linux_runtime.ccx" --target-file=targets/x86-64-linux-lp64.target --emit=host-c -o "$tmp/linux_host_x86.c"
grep -Fq 'syscall3((1), fd' "$tmp/linux_host_x86.c"
"$ccx" build tools/runtime_bootstrap.ccx -o "$tmp/runtime_bootstrap"
cat > "$tmp/bad_syscall.ir" <<'IR'
ir 1
target riscv64-linux-lp64
extern @__ccx_syscall6(%n: i32) -> i32;
func @main() -> i32 {
entry:
  %x = call i32 @__ccx_syscall6(93)
  ret %x
}
IR
if "$ccx" --emit=exe "$tmp/bad_syscall.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'invalid runtime syscall signature' "$tmp/error"
test ! -e "$tmp/rejected"

printf 'module manifest.callee;\nextern "C" int manifest_value(void) { return 42; }\n' > "$tmp/manifest callee.ccx"
cat > "$tmp/manifest_main.ccx" <<'C'
module manifest.main;
extern "C" int manifest_value(void);
int main(void) { return manifest_value(); }
C
cat > "$tmp/build.ccx" <<EOF
# A module path may contain a space.

target targets/riscv64-linux-lp64.target
module manifest.main $tmp/manifest_main.ccx
module manifest.callee $tmp/manifest callee.ccx
entry manifest.main
link manifest.callee
output $tmp/manifest_default
EOF
"$ccx" build "$tmp/build.ccx" -o "$tmp/manifest_override"
test ! -e "$tmp/manifest_default"
"$ccx" build "$tmp/build.ccx"
cmp "$tmp/manifest_default" "$tmp/manifest_override"
printf '# invalid manifest\nunknown option\n' > "$tmp/bad_build.ccx"
if "$ccx" build "$tmp/bad_build.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'bad_build.ccx:2:1: unknown manifest directive: unknown' "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/main_args.ccx" <<'C'
module t.main_args;
int main(int argc, char **argv)
{
    if (argc < 1 || !argv || !argv[0] || !argv[0][0] || argv[argc])
        return 1;
    if (argc > 1 && argv[1][0] != 'a')
        return 2;
    return 42;
}
C
"$ccx" --emit=exe "$tmp/main_args.ccx" -o "$tmp/main_args"
"$ccx" --emit=obj "$tmp/main_args.ccx" -o "$tmp/main_args.o"
"$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/main_args.o" -o "$tmp/main_args_linked"

printf 'module t.bad_main;\nint main(int argc) { return argc; }\n' > "$tmp/bad_main.ccx"
if "$ccx" --emit=exe "$tmp/bad_main.ccx" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q 'executable entry requires main() or main(i32, ptr) returning i32' "$tmp/error"
test ! -e "$tmp/rejected"

cat > "$tmp/dead_edge.ir" <<'IR'
ir 1
target riscv64-linux-lp64
func @main() -> i32 {
entry:
  br join
dead:
  %unavailable = add.wrap.i32 40, 2
  br join
join:
  ret %unavailable
}
IR
if "$ccx" --emit=obj "$tmp/dead_edge.ir" -o "$tmp/rejected" 2>"$tmp/error"; then
    exit 1
fi
grep -q "SSA definition does not dominate use" "$tmp/error"

for profile in aarch64-linux-lp64 x86-64-linux-lp64; do
    case $profile in
        aarch64-*) arch=arm; expected=400580d2c0035fd6; trap_bytes=000020d4 ;;
        x86-*) arch=x86; expected=4881c4f8ffffff4c89a4240000000048c7c02a0000004c8ba424000000004881c408000000c3; trap_bytes=0f0b ;;
    esac
    "$ccx" target check "targets/$profile.target"
    "$ccx" build tests/modules/build.ccx --target-file="targets/$profile.target" -o "$tmp/${arch}_modules"
    "$ccx" build tests/modules/platform_build.ccx --target-file="targets/$profile.target" -o "$tmp/${arch}_modules_platform"
    "$ccx" build tests/modules/abi_build.ccx --target-file="targets/$profile.target" -o "$tmp/${arch}_modules_abi"
    "$ccx" build tests/modules/bytes_target.ccx --target-file="targets/$profile.target" -o "$tmp/${arch}_modules_bytes"
    "$ccx" build tests/modules/text_builder_example.build --target-file="targets/$profile.target" -o "$tmp/${arch}_text_builder_example"
    "$ccx" build tests/modules/name_table_example.build --target-file="targets/$profile.target" -o "$tmp/${arch}_name_table_example"
    "$ccx" build tests/modules/impl_host_build.ccx --target-file="targets/$profile.target" -o "$tmp/${arch}_impl_host"
    "$ccx" build tests/modules/layout_build.ccx --target-file="targets/$profile.target" -o "$tmp/${arch}_layout"
    "$ccx" --target="$profile" --emit=exe tests/language/aggregate_views.ccx -o "$tmp/${arch}_aggregate_views"
    "$ccx" build tools/runtime_bootstrap.ccx --target-file="targets/$profile.target" -o "$tmp/${arch}_runtime_bootstrap"
    sed "s/riscv64-linux-lp64/$profile/" "$tmp/constant.ir" > "$tmp/${arch}_constant.ir"
    "$ccx" --emit=bin "$tmp/${arch}_constant.ir" -o "$tmp/${arch}_constant.bin"
    bytes=$(od -An -tx1 -v "$tmp/${arch}_constant.bin" | tr -d '[:space:]')
    test "$bytes" = "$expected"
    for fixture in $ir_execution_fixtures; do
        sed "s/^target riscv64-linux-lp64$/target $profile/" "tests/ir/$fixture.ir" > "$tmp/${arch}_$fixture.ir"
        "$ccx" -O0 --emit=exe "$tmp/${arch}_$fixture.ir" -o "$tmp/${arch}_$fixture"
    done
    bytes=$(od -An -tx1 -v "$tmp/trap-$profile.bin" | tr -d '[:space:]')
    case $bytes in
        *"$trap_bytes") ;;
        *) exit 1 ;;
    esac
    "$ccx" --target="$profile" --emit=ir tests/language/members.ccx -o "$tmp/${arch}_members.ir"
    "$ccx" --emit=exe "$tmp/${arch}_members.ir" -o "$tmp/${arch}_members_from_ir"
    "$ccx" --target="$profile" --emit=exe tests/language/members.ccx -o "$tmp/${arch}_members"
    "$ccx" --target="$profile" --emit=exe tests/language/bitwise.ccx -o "$tmp/${arch}_bitwise"
    "$ccx" --target="$profile" --emit=exe tests/language/boolean.ccx -o "$tmp/${arch}_boolean"
    "$ccx" --target="$profile" --emit=exe tests/language/nullptr.ccx -o "$tmp/${arch}_nullptr"
    "$ccx" --target="$profile" --emit=exe tests/language/static_assertions.ccx -o "$tmp/${arch}_static_assertions"
    "$ccx" --target="$profile" --emit=exe tests/language/integer_widths.ccx -o "$tmp/${arch}_integer_widths"
    "$ccx" --target="$profile" --emit=exe tests/language/layout_c11.ccx -o "$tmp/${arch}_layout_c11"
    "$ccx" --target="$profile" --emit=exe tests/language/unions.ccx -o "$tmp/${arch}_unions"
    "$ccx" --target="$profile" --emit=exe tests/language/string_initializers.ccx -o "$tmp/${arch}_string_initializers"
    "$ccx" --target="$profile" --emit=exe tests/language/empty_initializers.ccx -o "$tmp/${arch}_empty_initializers"
    "$ccx" --target="$profile" --emit=exe tests/language/constant_expressions.ccx -o "$tmp/${arch}_constant_expressions"
    sed "s/riscv64-linux-lp64/$profile/" "$tmp/unaligned_volatile.ir" > "$tmp/${arch}_memory_alignment.ir"
    "$ccx" --emit=exe "$tmp/${arch}_memory_alignment.ir" -o "$tmp/${arch}_memory_alignment"
    "$ccx" --target="$profile" --emit=exe tests/language/volatile.ccx -o "$tmp/${arch}_volatile"
    "$ccx" --target="$profile" --emit=exe tests/language/goto.ccx -o "$tmp/${arch}_goto"
    "$ccx" --target="$profile" --emit=exe tests/language/aggregate_returns.ccx -o "$tmp/${arch}_aggregate"
    "$ccx" --target="$profile" --emit=exe "$tmp/main_args.ccx" -o "$tmp/${arch}_main_args"
    "$ccx" build "$tmp/build.ccx" --target-file="targets/$profile.target" -o "$tmp/${arch}_manifest"
    "$ccx" --target="$profile" --emit=obj tests/language/data_relocations.ccx -o "$tmp/${arch}_reloc.o"
    "$ccx" --target="$profile" --emit=obj "$tmp/data_reloc_defs.ccx" -o "$tmp/${arch}_reloc_defs.o"
    "$ccx" --target="$profile" --emit=exe "$tmp/${arch}_reloc.o" "$tmp/${arch}_reloc_defs.o" -o "$tmp/${arch}_linked"
done

# x86-64 half-word accesses use mod=01 with SIB, so rbp and r13 remain base registers rather than
# selecting the no-base disp32 form. Variant packages move the address scratch register onto them.
cat > "$tmp/half_base.ir" <<'IR'
ir 1
target x86-64-linux-lp64
func @copy(%from: ptr, %to: ptr) -> i32 {
entry:
  %value = load i16u %from
  store i16 %to, %value
  ret %value
}
IR
sed 's/riscv64-linux-lp64/x86-64-linux-lp64/' tests/ir/memory_alignment.ir > "$tmp/x86_half_memory.ir"
for base in 5 13; do
    case $base in
        5) expected='66408b6c2500480fb7ed*6644895c2500' ;;
        13) expected='66458b6c25004d0fb7ed*6645895c2500' ;;
    esac
    sed -e '/^abi\.call\.preserved /d' -e "s/^scratch 10 11 12;\$/scratch $base 11 12;/" \
        targets/x86-64-linux-lp64.target > "$tmp/x86_base$base.target"
    "$ccx" --target-file="$tmp/x86_base$base.target" --emit=bin "$tmp/half_base.ir" -o "$tmp/x86_base$base.bin"
    bytes=$(od -An -tx1 -v "$tmp/x86_base$base.bin" | tr -d '[:space:]')
    case $bytes in
        *$expected*) ;;
        *) exit 1 ;;
    esac
    "$ccx" --target-file="$tmp/x86_base$base.target" --emit=exe "$tmp/x86_half_memory.ir" -o "$tmp/x86_base${base}_memory"
    "$ccx" --target-file="$tmp/x86_base$base.target" --emit=exe tests/language/integer_widths.ccx -o "$tmp/x86_base${base}_widths"
done

# Static ELF segments must map on 4, 16 and 64 KiB page kernels: each PT_LOAD keeps
# offset and address congruent modulo 64 KiB, and RX and RW never share such a page.
check_load_segments()
{
    segment_file=$1
    segment_table=$(od -An -tu8 -j 32 -N 8 "$segment_file" | tr -d ' ')
    segment_count=$(od -An -tu2 -j 56 -N 2 "$segment_file" | tr -d ' ')
    segment_index=0
    segment_last=-1
    while [ "$segment_index" -lt "$segment_count" ]; do
        segment_header=$((segment_table + segment_index * 56))
        segment_type=$(od -An -tu4 -j "$segment_header" -N 4 "$segment_file" | tr -d ' ')
        # Offset, address, physical address, file size, memory size and alignment.
        set -- $(od -An -tu8 -j "$((segment_header + 8))" -N 48 "$segment_file")
        case $segment_type in
            1)
                test "$6" -eq 65536 && test "$4" -le "$5" && test "$(($1 % 65536))" -eq "$(($2 % 65536))" &&
                    test "$(($2 / 65536))" -gt "$segment_last" || return 1
                segment_last=$((($2 + $5 - 1) / 65536))
                ;;
            1685382481) ;;
            *) return 1 ;;
        esac
        segment_index=$((segment_index + 1))
    done
    test "$segment_last" -ge 0
}

for fixture in main members arrays block_static data_reloc parser_bootstrap runtime_bootstrap \
               arm_members arm_linked arm_runtime_bootstrap x86_members x86_linked x86_runtime_bootstrap; do
    check_load_segments "$tmp/$fixture"
done

run_target()
{
    bin=$1
    status=0
    if [ -n "$runner" ]; then
        "$runner" "$bin" || status=$?
    else
        "$bin" || status=$?
    fi
    test "$status" = 42
}

run_union_initializers()
{
    union_profile=$1
    shift
    for optimization in -O0 -O1; do
        "$ccx" --target="$union_profile" "$optimization" --emit=exe \
            tests/language/union_initializers.ccx -o "$tmp/union_initializers"
        status=0
        "$@" "$tmp/union_initializers" || status=$?
        test "$status" = 42
    done
}

run_union_initializers_host()
{
    union_profile=$1
    shift
    printf 'target targets/%s.target\nmodule tests.union_initializers tests/language/union_initializers.ccx\nentry tests.union_initializers\n' \
        "$union_profile" > "$tmp/union_initializers.build"
    "$ccx" build "$tmp/union_initializers.build" --emit=host-c -o "$tmp/union_initializers.c"
    if grep -Fxq 'union Word {' "$tmp/union_initializers.c"; then
        return 1
    fi
    "$clang" "$@" -std=c11 -O2 -Wall -Wextra -Wpedantic -Werror \
        "$tmp/union_initializers.c" -o "$tmp/union_initializers_host"
    runner= run_target "$tmp/union_initializers_host"
}

run_managed_heap()
{
    for fixture in managed_heap_allocator heap_reference_syntax heap_parameters; do
        for optimization in -O0 -O1; do
            "$ccx" build "tests/language/$fixture.build" \
                --target-file="targets/$1.target" "$optimization" -o "$tmp/managed-$1"
            run_target "$tmp/managed-$1"
        done
    done
}

case "$(uname -s):$(uname -m)" in
    Linux:aarch64) heap_host_target=aarch64-linux-lp64 ;;
    Linux:riscv64) heap_host_target=riscv64-linux-lp64 ;;
    Linux:x86_64) heap_host_target=x86-64-linux-lp64 ;;
    *) heap_host_target= ;;
esac
if [ -n "$heap_host_target" ]; then
    sh tests/language/managed_heap_frontend.sh "$ccx" "$heap_host_target"
    python3 tests/fixed_heap_fields.py "$ccx" "$heap_host_target" --clang="$clang"
fi
if [ -n "$clang" ] && [ -n "$heap_host_target" ]; then
    run_union_initializers_host "$heap_host_target"
    for fixture in managed_heap_allocator heap_reference_syntax heap_parameters; do
        "$ccx" build "tests/language/$fixture.build" \
            --target-file="targets/$heap_host_target.target" --emit=host-c -o "$tmp/managed_heap_host.c"
        "$clang" -std=c11 -O2 -Wall -Wextra -Wpedantic -Werror "$tmp/managed_heap_host.c" -o "$tmp/managed_heap_host"
        runner= run_target "$tmp/managed_heap_host"
    done
    CCX_TEST_CLANG="$clang" sh tests/language/managed_heap_abi.sh "$ccx" "$heap_host_target"
    "$ccx" build tests/language/managed_heap_lifetimes.build \
        --target-file="targets/$heap_host_target.target" --emit=host-c -o "$tmp/managed_heap_lifetimes.c"
    "$clang" -std=c11 -O2 -Wall -Wextra -Wpedantic -Werror \
        "$tmp/managed_heap_lifetimes.c" -o "$tmp/managed_heap_lifetimes"
    runner= run_target "$tmp/managed_heap_lifetimes"
fi

run_divide_trap()
{
    divide_profile=$1
    shift
    "$ccx" --target="$divide_profile" -O1 --emit=exe tests/language/divide_trap.ccx -o "$tmp/divide-native"
    expect_trap SIGFPE "$@" "$tmp/divide-native"
    case "$divide_profile:$(uname -s):$(uname -m)" in
        x86-64-macos-lp64:Darwin:*) set -- -arch x86_64 ;;
        x86-64-linux-lp64:Linux:*) set -- ;;
        *) return ;;
    esac
    if [ -n "$clang" ]; then
        "$ccx" build tests/language/divide_trap.build \
            --target-file="targets/$divide_profile.target" --emit=host-c -o "$tmp/divide-host.c"
        "$clang" "$@" -std=c11 -O2 -Wall -Wextra -Wpedantic -Werror "$tmp/divide-host.c" -o "$tmp/divide-host"
        expect_trap SIGFPE "$tmp/divide-host"
    fi
}

run_source_trap()
{
    trap_profile=$1
    trap_signal=$2
    shift 2
    for optimization in -O0 -O1; do
        "$ccx" --target="$trap_profile" "$optimization" --emit=exe tests/language/unreachable.ccx -o "$tmp/unreachable-$trap_profile"
        expect_trap "$trap_signal" "$@" "$tmp/unreachable-$trap_profile"
    done
}

if find_linux_runner riscv64; then
    runner=$linux_runner
    run_source_trap riscv64-linux-lp64 SIGTRAP ${runner:+"$runner"}
    run_managed_heap riscv64-linux-lp64
    run_union_initializers riscv64-linux-lp64 ${runner:+"$runner"}
    run_target "$tmp/main"
    run_target "$tmp/single"
    run_target "$tmp/full_bss"
    run_target "$tmp/single_ir"
    run_target "$tmp/single_object"
    CCX_PROFILE_FILE="$tmp/single.profile" run_target "$tmp/single_covered"
    python3 tools/coverage.py --format=lcov "$tmp/single.map" "$tmp/single.profile" > "$tmp/single.lcov"
    grep -q '^SF:.*single\.ccx$' "$tmp/single.lcov"
    grep -q '^DA:3,[1-9]' "$tmp/single.lcov"
    grep -q '^DA:4,[1-9]' "$tmp/single.lcov"
    CCX_PROFILE_FILE="$tmp/arguments.profile" run_target "$tmp/arguments-riscv64-linux-lp64"
    python3 tools/coverage.py "$tmp/arguments-riscv64-linux-lp64.map" "$tmp/arguments.profile" > /dev/null
    run_target "$tmp/legacy_call_linked"
    run_target "$tmp/paired_call_linked"
    for fixture in $ir_execution_fixtures; do
        run_target "$tmp/$fixture"
    done
    run_target "$tmp/linked"
    run_target "$tmp/reversed"
    run_target "$tmp/members"
    run_target "$tmp/members_from_ir"
    run_target "$tmp/method_linked"
    run_target "$tmp/global_linked"
    run_target "$tmp/global_direct"
    run_target "$tmp/callbacks"
    run_target "$tmp/static_linked"
    run_target "$tmp/lp64"
    run_target "$tmp/signed_char"
    run_target "$tmp/arrays"
    run_target "$tmp/array_initializers"
    run_target "$tmp/array_initializers_from_ir"
    run_target "$tmp/empty_initializers"
    run_target "$tmp/empty_initializers_from_ir"
    run_target "$tmp/empty_initializers_optimized"
    run_target "$tmp/string_initializers"
    run_target "$tmp/string_initializers_from_ir"
    run_target "$tmp/long_string"
    run_target "$tmp/constant_expressions"
    run_target "$tmp/constant_expressions_from_ir"
    run_target "$tmp/bitwise"
    run_target "$tmp/boolean"
    run_target "$tmp/nullptr"
    run_target "$tmp/nullptr_expression"
    run_target "$tmp/nullptr_warm"
    run_target "$tmp/static_assertions"
    run_target "$tmp/integer_widths"
    run_target "$tmp/layout_c11"
    run_target "$tmp/unions"
    run_target "$tmp/switch"
    run_target "$tmp/switch_from_ir"
    run_target "$tmp/volatile"
    run_target "$tmp/memory_alignment"
    run_target "$tmp/modules"
    run_target "$tmp/impl_names"
    run_target "$tmp/impl_host"
    run_target "$tmp/layout"
    run_target "$tmp/layout_warm"
    run_target "$tmp/layout_consumer"
    run_target "$tmp/layout_order"
    run_target "$tmp/aggregate_views"
    run_target "$tmp/aggregate_views_from_ir"
    run_target "$tmp/modules_platform"
    run_target "$tmp/cache_warm"
    run_target "$tmp/cache_private"
    run_target "$tmp/cache_method_body"
    run_target "$tmp/cache_method_signature"
    run_target "$tmp/modules_abi"
    run_target "$tmp/modules_bytes"
    run_target "$tmp/text_builder_example"
    run_target "$tmp/name_table_example"
    run_target "$tmp/goto"
    run_target "$tmp/block_static"
    run_target "$tmp/block_static_from_ir"
    run_target "$tmp/data_reloc"
    run_target "$tmp/data_reloc_reversed"
    run_target "$tmp/data_reloc_direct"
    run_target "$tmp/byval"
    run_target "$tmp/aggregate_returns"
    run_target "$tmp/aggregate_returns_from_ir"
    run_target "$tmp/aggregate_linked"
    run_target "$tmp/noreturn"
    run_target "$tmp/parser_bootstrap"
    run_target "$tmp/runtime_bootstrap"
    run_target "$tmp/main_args"
    run_target "$tmp/manifest_override"
    run_target "$tmp/main_args_linked"
fi

for machine in aarch64 x86_64; do
    case $machine in
        aarch64) arch=arm; native_profile=aarch64-linux-lp64; trap_signal=SIGTRAP ;;
        x86_64) arch=x86; native_profile=x86-64-linux-lp64; trap_signal=SIGILL ;;
    esac
    if find_linux_runner "$machine"; then
        runner=$linux_runner
        run_source_trap "$native_profile" "$trap_signal" ${runner:+"$runner"}
        run_managed_heap "$native_profile"
        run_union_initializers "$native_profile" ${runner:+"$runner"}
        for fixture in $ir_execution_fixtures members members_from_ir bitwise boolean nullptr static_assertions integer_widths layout_c11 unions volatile memory_alignment modules modules_platform modules_abi modules_bytes text_builder_example name_table_example impl_host layout aggregate_views runtime_bootstrap goto aggregate main_args manifest linked string_initializers empty_initializers constant_expressions; do
            run_target "$tmp/${arch}_$fixture"
        done
        if [ "$arch" = x86 ]; then
            run_divide_trap "$native_profile" ${runner:+"$runner"}
            for fixture in base5_memory base5_widths base13_memory base13_widths llp64; do
                run_target "$tmp/x86_$fixture"
            done
        fi
    fi
done

# The frontend fixtures depend on the target data layout, so they also run as Mach-O programs.
for machine in arm64 x86_64; do
    case $machine in
        arm64) profile=aarch64-macos-lp64; trap_signal=SIGTRAP ;;
        x86_64) profile=x86-64-macos-lp64; trap_signal=SIGILL ;;
    esac
    for fixture in string_initializers empty_initializers constant_expressions boolean nullptr static_assertions; do
        "$ccx" --target="$profile" --emit=exe "tests/language/$fixture.ccx" -o "$tmp/macos_${machine}_$fixture"
    done
    if find_macos_runner "$machine"; then
        run_source_trap "$profile" "$trap_signal" /usr/bin/arch "-$machine"
        run_union_initializers "$profile" /usr/bin/arch "-$machine"
        if [ "$machine" = x86_64 ]; then
            run_divide_trap "$profile" /usr/bin/arch "-$machine"
        fi
        if [ -n "$clang" ]; then
            CCX_TEST_CLANG="$clang" sh tests/language/managed_heap_macos.sh "$ccx" "$profile"
            run_union_initializers_host "$profile" -arch "$machine"
        fi
        for fixture in string_initializers empty_initializers constant_expressions boolean nullptr static_assertions; do
            status=0
            /usr/bin/arch -"$machine" "$tmp/macos_${machine}_$fixture" || status=$?
            test "$status" = 42
        done
    fi
done
