#!/bin/sh
set -eu

ccx=$1
mode=${2:---run}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
output=${3:-$tmp}
mkdir -p "$output"

core() {
    "$ccx" --emit=exe --wasm-export=sum=sum --wasm-export=wide=wide --wasm-export=truncate_pointer=truncate_pointer \
        --wasm-export=widen_pointer=widen_pointer --wasm-export=offsets=offsets "$@"
}
core --target=wasm32-none tests/wasm/core.ccx -o "$output/core.wasm"
core --target=wasm32-none -O1 tests/wasm/core.ccx -o "$output/optimized.wasm"
"$ccx" --target=wasm32-none --emit=ir tests/wasm/core.ccx -o "$tmp/core.ir"
core "$tmp/core.ir" -o "$output/roundtrip.wasm"
cmp "$output/core.wasm" "$output/roundtrip.wasm"
"$ccx" --target=wasm32-none --emit=exe --wasm-export=run=tests.boolean::main \
    tests/language/boolean.ccx -o "$output/boolean.wasm"
"$ccx" --target=wasm32-none --emit=exe --wasm-export=run=tests.nullptr_fixture::main \
    tests/language/nullptr.ccx -o "$output/nullptr.wasm"
"$ccx" --target=wasm32-none --emit=exe --wasm-export=run=tests.empty_initializers::main \
    tests/language/empty_initializers.ccx -o "$output/empty_initializers.wasm"
"$ccx" --target=wasm32-none --emit=exe --wasm-export=run=tests.static_assertions::main \
    tests/language/static_assertions.ccx -o "$output/static_assertions.wasm"
"$ccx" --target=wasm32-none --emit=exe --wasm-export=compare=ccx_runtime_memcmp \
    runtime/bytes.ccx -o "$output/bytes.wasm"
sed 's/^target .*/target wasm32-none/' tests/ir/dead_parameters.ir > "$tmp/dead_parameters.ir"
for opt in 0 1; do
    "$ccx" --emit=exe "-O$opt" --wasm-export=run=main --wasm-export=checked=checked \
        "$tmp/dead_parameters.ir" -o "$output/dead-parameters-$opt.wasm"
done
sed 's/^target .*/target wasm32-none/' tests/ir/constant_normalization.ir > "$tmp/constant_normalization.ir"
for opt in 0 1; do
    "$ccx" --emit=exe "-O$opt" --wasm-export=run=main "$tmp/constant_normalization.ir" \
        -o "$output/constant-normalization-$opt.wasm"
done
"$ccx" --emit=ir -O1 "$tmp/constant_normalization.ir" -o "$tmp/normalized_wasm.ir"
grep -Fxq '  %scaled = shl.i64 %input, 4' "$tmp/normalized_wasm.ir"
cat > "$tmp/span.ccx" <<'EOF'
module tests.span32;

int read(unsigned index)
{
    const int values[3] = {12, 42, 7};
    span const int selected = span_sub(values, index, 1);
    return selected[0];
}
EOF
"$ccx" --target=wasm32-none --emit=exe --wasm-export=read=tests.span32::read \
    "$tmp/span.ccx" -o "$output/span.wasm"
"$ccx" --target=wasm32-none --emit=exe --wasm-export=probe=unreachable_probe \
    --wasm-export=run=tests.unreachable_fixture::main \
    tests/language/unreachable.ccx -o "$output/unreachable.wasm"
"$ccx" --emit=exe --wasm-export=exchange=exchange --wasm-export=wide_condition=wide_condition \
    --wasm-export=trap=trap tests/wasm/flow.ir -o "$output/flow.wasm"
{
    cat <<'EOF'
ir 1
target wasm32-none
global @count bss 4, 4;
global @trace bss 4, 4;
func @dispatch(%n: i32, %select: i32) -> i32 {
entry:
  %trace = addr @trace
  cbr i32 %select, block2, last(%n, 0)
finish(%total: i32):
  ret %total
EOF
    awk 'BEGIN {
        for (i = 2; i <= 254; ++i) {
            printf "block%d:\n  store volatile i32 %%trace, %d, align 4\n", i, i
            if (i < 254)
                printf "  br block%d\n", i + 1
        }
    }'
    cat <<'EOF'
  %seen = load volatile i32 %trace, align 4
  br last(1, %seen)
last(%remaining: i32, %sum: i32):
  %next = sub.wrap.i32 %remaining, 1
  %value = add.wrap.i32 %sum, %remaining
  cbr i32 %remaining, last(%next, %value), finish(%sum)
}
func @repeat() -> void {
entry:
  %address = addr @count
  %previous = load i32 %address, align 4
  %next = add.wrap.i32 %previous, 1
  store i32 %address, %next, align 4
  %remaining = sub.wrap.i32 5, %next
  %guard = div.u.i32 42, %remaining
  br entry
}
func @iterations() -> i32 {
entry:
  %address = addr @count
  %value = load i32 %address, align 4
  ret %value
}
EOF
} > "$tmp/dispatch.ir"
"$ccx" --emit=exe --wasm-export=dispatch=dispatch --wasm-export=repeat=repeat \
    --wasm-export=iterations=iterations "$tmp/dispatch.ir" -o "$output/dispatch.wasm"
{
    cat tests/wasm/stack_operands.ir
    awk 'BEGIN {
        print "func @wide_locals(%arg: i32) -> i32 {\nentry:"
        for (i = 0; i < 130; ++i)
            printf "  %%val%d = add.wrap.i32 %%arg, %d\n", i, i
        print "  %sum1 = add.wrap.i32 %val0, %val1"
        for (i = 2; i < 130; ++i)
            printf "  %%sum%d = add.wrap.i32 %%sum%d, %%val%d\n", i, i - 1, i
        print "  ret %sum129\n}"
    }'
} > "$tmp/stack_operands.ir"
for opt in 0 1; do
    "$ccx" -O"$opt" --emit=exe --wasm-export=chain=chain --wasm-export=mixed=mixed \
        --wasm-export=values=values --wasm-export=earlier=earlier --wasm-export=ordered=ordered \
        --wasm-export=observed=observed --wasm-export=framed=framed --wasm-export=recurrence=recurrence \
        --wasm-export=wide_locals=wide_locals \
        "$tmp/stack_operands.ir" -o "$output/stack-operands-$opt.wasm"
done
{
    cat <<'EOF'
ir 1
target wasm32-none
func @full_locals(%address: ptr, %seed: i64, %other: ptr) -> i64 {
entry:
  %slot = alloc 8, 8
  br head(%seed)
head(%saved_seed: i64):
  store volatile i64 %slot, %saved_seed, align 8
EOF
    awk 'BEGIN { for (i = 0; i < 4090; ++i) printf "  %%v%d = load volatile i64 %%address, align 8\n", i }'
    cat <<'EOF'
  %v4090 = load volatile i64 %other, align 8
  store volatile i64 %address, %v4089, align 8
  ret %v4090
}
EOF
} > "$tmp/full_locals.ir"
"$ccx" --emit=exe --wasm-export=run=full_locals --wasm-export=memory=@memory \
    "$tmp/full_locals.ir" -o "$output/full-locals.wasm"
"$ccx" build tests/wasm/module.build --stats="$tmp/module.stats" -o "$output/module.wasm"
sed -En '/^pass([[:space:]]|$)/ {
    s/^pass //
    s/ [0-9]+$//
    p
}' "$tmp/module.stats" > "$tmp/module.passes"
cat > "$tmp/wasm-passes" <<'EOF'
validation input 1
function promote_locals 2
function eliminate_dead_code 2
validation output 1
EOF
cmp "$tmp/wasm-passes" "$tmp/module.passes"
"$ccx" build tests/wasm/module.build -o "$tmp/repeated.wasm"
cmp "$output/module.wasm" "$tmp/repeated.wasm"
sed 's/app.math::answer/app.math::increment/' tests/wasm/module.build > "$tmp/private.build"
"$ccx" build "$tmp/private.build" -o "$output/private.wasm"
"$ccx" build tests/wasm/module.build --cache-dir="$tmp/export-cache" -o "$tmp/seed.wasm"
"$ccx" build "$tmp/private.build" --cache-dir="$tmp/export-cache" --stats="$tmp/private.stats" -o "$tmp/private-warm.wasm"
grep -qx 'generated 0' "$tmp/private.stats"
grep -qx 'reused 1' "$tmp/private.stats"
cmp "$output/private.wasm" "$tmp/private-warm.wasm"
"$ccx" --emit=exe --wasm-export=compute=app.math::compute --wasm-export=alias=app.math::compute \
    tests/wasm/encoding.ir -o "$output/encoding.wasm"

cp tests/wasm/memory_state.ccx "$tmp/state.ccx"
sed "s|tests/wasm/memory_state.ccx|$tmp/state.ccx|" tests/wasm/memory.build > "$tmp/cache.build"
cached_build() {
    "$ccx" build "$tmp/cache.build" --cache-dir="$tmp/cache" "$@"
}
cached_build --stats="$tmp/cold.stats" -o "$output/memory.wasm"
cached_build --stats="$tmp/warm.stats" -o "$tmp/warm.wasm"
grep -qx 'generated 2' "$tmp/cold.stats"
grep -qx 'generated 0' "$tmp/warm.stats"
grep -qx 'reused 2' "$tmp/warm.stats"
cmp "$output/memory.wasm" "$tmp/warm.wasm"
sed 's/{11, 30, 17}/{11, 31, 17}/' tests/wasm/memory_state.ccx > "$tmp/state.ccx"
cached_build --stats="$tmp/implementation.stats" -o "$tmp/implementation.wasm"
grep -qx 'module wasm.state generated' "$tmp/implementation.stats"
grep -qx 'module wasm.app reused' "$tmp/implementation.stats"
if cmp -s "$output/memory.wasm" "$tmp/implementation.wasm"; then
    printf 'modified static initializer did not change the Wasm image\n' >&2
    exit 1
fi
sed 's/int delta)/long long delta)/' tests/wasm/memory_state.ccx > "$tmp/state.ccx"
cached_build --stats="$tmp/interface.stats" -o "$tmp/interface.wasm"
grep -qx 'generated 2' "$tmp/interface.stats"
sed 's/char signed;/char unsigned;/' targets/wasm32-none.target > "$tmp/unsigned.target"
cached_build --target-file="$tmp/unsigned.target" --stats="$tmp/target.stats" -o "$tmp/target.wasm"
grep -qx 'generated 2' "$tmp/target.stats"
"$ccx" build tests/wasm/memory.build -O1 -o "$output/memory-optimized.wasm"

sed '/^wasm-export /d' tests/wasm/memory.build > "$tmp/memory.build"
printf 'entry wasm.app\n' >> "$tmp/memory-native.build"
cat "$tmp/memory.build" >> "$tmp/memory-native.build"
"$ccx" build "$tmp/memory.build" --emit=obj -o "$tmp/modules.o"
"$ccx" --target=wasm32-none --emit=exe --wasm-export=step=wasm.app::step "$tmp/modules.o" -o "$output/modules-object.wasm"

"$ccx" --emit=exe --wasm-export=read=read --wasm-export=memory=@memory tests/wasm/memory_encoding.ir -o "$output/memory-encoding.wasm"
"$ccx" --emit=exe --wasm-export=recurse=recurse tests/wasm/stack.ir -o "$output/stack.wasm"

# Compile two files of one module separately, so both objects define the same private names, and
# fix up a pointer to another object's data. Read the private data from both objects.
cat > "$tmp/provider.ccx" <<'EOF'
module wasm.unit;
static int hidden[2] = {4, 8};
static int helper(void) { return hidden[1]; }
extern "C" int shared[2] = {7, 5};
extern "C" int offset(int x) { return x + helper(); }
EOF
cat > "$tmp/consumer.ccx" <<'EOF'
module wasm.unit;
extern "C" int offset(int x);
extern "C" int shared[2];
static int hidden[2] = {12, 24};
static int helper(void) { return hidden[0]; }
static int *pointer = shared + 1;
extern "C" int answer(void) { return offset(*pointer) + helper(); }
EOF
wasm_object() {
    "$ccx" --target=wasm32-none --emit=obj "$@"
}
wasm_object "$tmp/provider.ccx" -o "$tmp/provider.o"
wasm_object "$tmp/consumer.ccx" -o "$tmp/consumer.o"
printf 'target targets/wasm32-none.target\nmodule wasm.unit %s/provider.ccx\nwasm-export helper wasm.unit::helper\n' "$tmp" \
    > "$tmp/private-c.build"
"$ccx" build "$tmp/private-c.build" -o "$output/private-c.wasm"
link_objects() {
    "$ccx" --target=wasm32-none --emit=exe --wasm-export=answer=answer "$@"
}
link_objects "$tmp/consumer.o" "$tmp/provider.o" -o "$output/objects.wasm"
link_objects "$tmp/provider.o" "$tmp/consumer.o" -o "$output/reversed.wasm"
wasm_object tests/wasm/memory_encoding.ir -o "$tmp/encoding.o"

# A single module names the private functions to keep in a Wasm object or IR, and the link exports
# them. WebAssembly has no program entry, so main keeps its module name.
printf 'module wasm.single;\nint answer(void) { return 42; }\nint main(void) { return answer() - 42; }\n' > "$tmp/single.ccx"
single_exports() {
    "$ccx" --target=wasm32-none --wasm-export=answer=wasm.single::answer --wasm-export=run=wasm.single::main "$@"
}
single_exports --emit=exe "$tmp/single.ccx" -o "$output/single.wasm"
single_exports --emit=obj "$tmp/single.ccx" -o "$tmp/single.o"
single_exports --emit=exe "$tmp/single.o" -o "$tmp/single-object.wasm"
cmp "$output/single.wasm" "$tmp/single-object.wasm"
single_exports --emit=ir "$tmp/single.ccx" -o "$tmp/single.ir"
grep -q '^local func @ccx\.module\.wasm\.single\.main(' "$tmp/single.ir"
single_exports --emit=exe "$tmp/single.ir" -o "$tmp/single-ir.wasm"
cmp "$output/single.wasm" "$tmp/single-ir.wasm"
"$ccx" --emit=ir tests/wasm/memory_encoding.ir -o "$tmp/canonical.ir"
cmp "$tmp/canonical.ir" "$tmp/encoding.o"

static_data() {
    awk -v globals="$1" -v chunks="$2" 'BEGIN {
        for (i = 0; i < 1000; ++i)
            chunk = chunk "x"
        print "module wasm.data;"
        for (g = 0; g < globals; ++g) {
            printf "extern \"C\" unsigned char data_%d[%d] =\n", g, 1000 * chunks + 1
            for (i = 0; i < chunks; ++i)
                print "\"" chunk "\""
            print ";"
        }
        print "extern \"C\" int answer(void) { return data_0[1] + data_1[1]; }"
    }'
}
# Decimal IR initializers expand this source beyond the ordinary 16 MiB input limit.
static_data 2 1800 > "$tmp/large.ccx"
wasm_object "$tmp/large.ccx" -o "$tmp/large.o"
link_objects "$tmp/large.ccx" -o "$tmp/large-direct.wasm"
link_objects "$tmp/large.o" -o "$output/large.wasm"
cmp "$tmp/large-direct.wasm" "$output/large.wasm"
sed -e 's/^module wasm.data;$/module wasm.large;/' -e 's/^extern "C" int answer(/export int answer(/' \
    "$tmp/large.ccx" > "$tmp/large-module.ccx"
printf 'target targets/wasm32-none.target\nmodule wasm.large %s/large-module.ccx\nwasm-export answer wasm.large::answer\n' \
    "$tmp" > "$tmp/large.build"
"$ccx" build "$tmp/large.build" --cache-dir="$tmp/large-cache" -o "$tmp/large-cold.wasm"
"$ccx" build "$tmp/large.build" --cache-dir="$tmp/large-cache" --stats="$tmp/large.stats" -o "$tmp/large-warm.wasm"
grep -qx 'generated 0' "$tmp/large.stats"
grep -qx 'reused 1' "$tmp/large.stats"
cmp "$tmp/large-cold.wasm" "$tmp/large-warm.wasm"

"$ccx" --target=wasm32-none --emit=ir tests/wasm/layout.ccx -o "$tmp/layout.ir"
grep -Fq 'global @marker data 4, 4 = {120, 86, 52, 18};' "$tmp/layout.ir"
grep -Fq 'global @record data 24, 8 = {1, 0, 0, 0, 0, 0, 0, 0, 254, 255, 255, 255, 0, 0, 0, 0, 253, 255, 255, 255, 255, 255, 255, 255};' "$tmp/layout.ir"
grep -Fq 'reloc @record, 4, @marker;' "$tmp/layout.ir"
grep -Fq 'reloc @first, 0, @marker;' "$tmp/layout.ir"
"$ccx" --emit=ir "$tmp/layout.ir" -o "$tmp/layout-roundtrip.ir"
cmp "$tmp/layout.ir" "$tmp/layout-roundtrip.ir"

reject() {
    diagnostic=$1
    shift
    if "$ccx" "$@" -o "$tmp/rejected" 2>"$tmp/error"; then
        printf 'unexpected success: %s\n' "$*" >&2
        exit 1
    fi
    if ! grep -Fqe "$diagnostic" "$tmp/error"; then
        cat "$tmp/error" >&2
        exit 1
    fi
    test ! -e "$tmp/rejected"
}
reject 'WebAssembly requires at least one explicit export' --target=wasm32-none --emit=exe tests/wasm/core.ccx
reject 'missing WebAssembly export definition: nonexistent' --target=wasm32-none --emit=exe --wasm-export=missing=nonexistent tests/wasm/core.ccx
reject 'duplicate WebAssembly export: sum' --target=wasm32-none --emit=exe --wasm-export=sum=sum --wasm-export=sum=wide tests/wasm/core.ccx
reject 'expected --wasm-export=NAME=SYMBOL' --target=wasm32-none --emit=exe --wasm-export=sum tests/wasm/core.ccx
reject '--wasm-export requires WebAssembly executable output or module input' --target=wasm32-none --emit=obj \
    --wasm-export=sum=sum "$tmp/core.ir"
reject '--wasm-export requires a WebAssembly target' --emit=obj --wasm-export=run=wasm.single::main "$tmp/single.ccx"
reject 'unreferenced private definition: answer' --target=wasm32-none --emit=obj "$tmp/single.ccx"
reject 'unreferenced private definition: main' --target=wasm32-none --emit=exe --wasm-export=run=main \
    --wasm-export=answer=wasm.single::answer "$tmp/single.ccx"
reject 'invalid WebAssembly export name: a/b' --target=wasm32-none --emit=exe --wasm-export=a/b=sum tests/wasm/core.ccx
sed 's/^wasm-export answer .*/wasm-export answer/' tests/wasm/module.build > "$tmp/invalid-export.build"
reject 'expected a WebAssembly export name and symbol' build "$tmp/invalid-export.build"
"$ccx" build tests/wasm/module.build --emit=obj -o "$tmp/selected.o"
reject 'WebAssembly build does not support hosted build options' build tests/wasm/module.build --emit=host-c
reject 'WebAssembly target supports executable, object and IR output' --target=wasm32-none --emit=bin tests/wasm/core.ccx
reject 'ambiguous private WebAssembly export: wasm.unit::helper' --target=wasm32-none --emit=exe \
    --wasm-export=helper=wasm.unit::helper \
    "$tmp/consumer.o" "$tmp/provider.o"
# Use the same linkage name so this rejects binding to a private definition in another object.
printf 'module wasm.unit;\nexport int helper(void);\nextern "C" int caller(void) { return helper(); }\n' \
    > "$tmp/foreign.ccx"
wasm_object "$tmp/foreign.ccx" -o "$tmp/foreign.o"
grep -q '^local func @ccx\.module\.wasm\.unit\.helper(' "$tmp/provider.o"
grep -q '^extern @ccx\.module\.wasm\.unit\.helper(' "$tmp/foreign.o"
reject 'undefined WebAssembly function: ccx.module.wasm.unit.helper' --target=wasm32-none --emit=exe \
    --wasm-export=helper=wasm.unit::helper --wasm-export=caller=caller "$tmp/provider.o" "$tmp/foreign.o"
dd if=/dev/zero of="$tmp/oversize.o" bs=1 count=0 seek=$((64 * 1024 * 1024 + 1)) 2>/dev/null
reject 'file exceeds input limit' --target=wasm32-none --emit=exe --wasm-export=answer=answer "$tmp/oversize.o"
cat "$tmp/provider.o" > "$tmp/nul.o"
printf '\000' >> "$tmp/nul.o"
reject 'NUL byte in CCX WebAssembly object' --target=wasm32-none --emit=exe --wasm-export=offset=offset "$tmp/nul.o"
printf 'module wasm.address;\nextern "C" int target(void) { return 42; }\nextern "C" int (*handler)(void) = target;\n' \
    > "$tmp/function-address.ccx"
reject 'WebAssembly function addresses require a table: target' --target=wasm32-none --emit=exe \
    --wasm-export=memory=@memory "$tmp/function-address.ccx"
printf 'module wasm.indirect;\nextern "C" int invoke(int (*handler)(void)) { return handler(); }\n' > "$tmp/indirect.ccx"
reject 'indirect calls require a WebAssembly table' --target=wasm32-none --emit=exe --wasm-export=invoke=invoke "$tmp/indirect.ccx"
printf 'module wasm.missing;\nextern "C" int missing(int x);\nextern "C" int caller(int x) { return missing(x); }\n' \
    > "$tmp/missing.ccx"
reject 'undefined WebAssembly function: missing' --target=wasm32-none --emit=exe --wasm-export=caller=caller "$tmp/missing.ccx"
reject 'undefined WebAssembly function: offset' --target=wasm32-none --emit=exe --wasm-export=answer=answer "$tmp/consumer.o"
reject 'duplicate WebAssembly function definition: offset' --target=wasm32-none --emit=exe --wasm-export=answer=answer \
    "$tmp/consumer.o" "$tmp/provider.o" "$tmp/provider.o"
sed 's/int offset(int x)/int offset(long long x)/' "$tmp/provider.ccx" > "$tmp/bad-signature.ccx"
wasm_object "$tmp/bad-signature.ccx" -o "$tmp/bad-signature.o"
reject 'incompatible WebAssembly function signature: offset' --target=wasm32-none --emit=exe \
    --wasm-export=answer=answer "$tmp/consumer.o" "$tmp/bad-signature.o"
sed 's/shared\[2\]/shared[3]/' "$tmp/provider.ccx" > "$tmp/bad-data.ccx"
wasm_object "$tmp/bad-data.ccx" -o "$tmp/bad-data.o"
reject 'incompatible WebAssembly data declaration: shared' --target=wasm32-none --emit=exe \
    --wasm-export=answer=answer "$tmp/consumer.o" "$tmp/bad-data.o"
printf 'module wasm.duplicate;\nextern "C" int shared[2] = {0};\n' > "$tmp/duplicate.ccx"
wasm_object "$tmp/duplicate.ccx" -o "$tmp/duplicate.o"
reject 'duplicate WebAssembly data definition: shared' --target=wasm32-none --emit=exe --wasm-export=answer=answer \
    "$tmp/provider.o" "$tmp/duplicate.o"
sed 's/int shared\[2\] = {7, 5};/int shared[2];/' "$tmp/provider.ccx" > "$tmp/unresolved.ccx"
wasm_object "$tmp/unresolved.ccx" -o "$tmp/unresolved.o"
reject 'undefined WebAssembly data symbol: shared' --target=wasm32-none --emit=exe --wasm-export=answer=answer \
    "$tmp/consumer.o" "$tmp/unresolved.o"
sed 's/^layout .*/layout 264200/' "$tmp/provider.o" > "$tmp/wrong-layout.o"
reject 'WebAssembly object target or data layout mismatch' --target=wasm32-none --emit=exe --wasm-export=answer=answer \
    "$tmp/consumer.o" "$tmp/wrong-layout.o"
reject 'expected CCX WebAssembly object' --input=obj --target=wasm32-none --emit=exe --wasm-export=answer=answer "$output/core.wasm"
sed 's/@octets, 1;/@octets, -17;/' tests/wasm/memory_encoding.ir > "$tmp/reloc-overflow.ir"
reject 'WebAssembly data relocation exceeds 32-bit address range' --emit=exe --wasm-export=read=read "$tmp/reloc-overflow.ir"
printf 'ir 1\ntarget wasm32-none\nglobal @data bss 33554432, 4;\n' > "$tmp/data-overflow.ir"
reject 'WebAssembly static storage exceeds memory limit' --emit=exe --wasm-export=memory=@memory "$tmp/data-overflow.ir"
sed 's/^layout .*/layout 264200/' "$tmp/core.ir" > "$tmp/wrong-layout.ir"
reject 'IR data layout does not match target' --emit=exe --wasm-export=sum=sum "$tmp/wrong-layout.ir"

if [ "$mode" = '--compile-only' ]; then
    exit 0
fi
function_limit=$(awk '$1 == "capacity" && $2 == "functions" { print $4; exit }' "$tmp/large.stats")
global_limit=$(awk '$1 == "capacity" && $2 == "globals" { print $4; exit }' "$tmp/large.stats")
test "$function_limit" -ge 4
test "$global_limit" -gt 0

{
    sed -n '1,3p' tests/wasm/memory_encoding.ir
    awk -v limit="$function_limit" 'BEGIN { for (i = 0; i < limit; ++i) printf "extern @f%d() -> i32;\n", i }'
} > "$tmp/function-limit.o"
reject 'too many linked WebAssembly functions' --target=wasm32-none --emit=exe \
    --wasm-export=offset=offset "$tmp/function-limit.o" "$tmp/provider.o"
# Each object defines two functions, bringing the linked total to the limit.
helper_index=$((function_limit - 4))
{
    sed -n '1,3p' tests/wasm/memory_encoding.ir
    awk -v count="$helper_index" 'BEGIN { for (i = 0; i < count; ++i) printf "extern @f%d() -> i32;\n", i }'
    printf 'local func @helper() -> i32 { entry: ret 20 }\n'
    # If high function IDs were left unshifted, the helper would collide with cell.
    awk -v count="$((helper_index - 2048))" 'BEGIN {
        for (i = 0; i < count; ++i)
            printf "extern global @g%d bss 4, 4;\n", i
    }'
    cat <<'IR'
local global @cell data 4, 4 = {22};
func @high() -> i32 {
entry:
  %p = addr @cell
  %value = load i32 %p
  %left = call i32 @helper()
  %sum = add.wrap.i32 %left, %value
  ret %sum
}
IR
} > "$tmp/private-high.o"
{
    sed -n '1,3p' tests/wasm/memory_encoding.ir
    cat <<'IR'
local func @helper() -> i32 { entry: ret 7 }
local global @cell data 4, 4 = {12};
func @other() -> i32 {
entry:
  %p = addr @cell
  %value = load i32 %p
  %left = call i32 @helper()
  %sum = add.wrap.i32 %left, %value
  ret %sum
}
IR
} > "$tmp/private-other.o"
"$ccx" --target=wasm32-none --emit=exe --wasm-export=high=high --wasm-export=other=other \
    "$tmp/private-high.o" "$tmp/private-other.o" -o "$output/function-limit-linked.wasm"
{
    sed -n '1,3p' tests/wasm/memory_encoding.ir
    awk -v limit="$global_limit" 'BEGIN { for (i = 0; i < limit; ++i) printf "extern global @g%d bss 4, 4;\n", i }'
} > "$tmp/global-limit.o"
reject 'too many linked WebAssembly data symbols' --target=wasm32-none --emit=exe \
    --wasm-export=offset=offset "$tmp/global-limit.o" "$tmp/provider.o"
static_data 7 1950 > "$tmp/oversize.ccx"
reject 'WebAssembly object exceeds size limit' --target=wasm32-none --emit=obj "$tmp/oversize.ccx"
reject 'WebAssembly output exceeds size limit' --target=wasm32-none --emit=exe --wasm-export=answer=answer "$tmp/oversize.ccx"
validator=${CCX_WASM_VALIDATOR:-$(command -v wasm-tools || command -v wasm-validate)}
runner=${CCX_WASM_NODE:-node}
version=$("$validator" --version)
printf '%s\n' "$version"
"$runner" --version
python3 tools/c_view.py tests/wasm/layout.ccx "$tmp/layout.c"
"${CCX_TEST_CLANG:-clang}" --target=wasm32-unknown-unknown -std=c2x -include stddef.h -ffreestanding -fsyntax-only \
    -Wno-extern-initializer "$tmp/layout.c"
for name in core optimized roundtrip boolean nullptr empty_initializers static_assertions bytes dead-parameters-0 dead-parameters-1 constant-normalization-0 constant-normalization-1 span unreachable flow dispatch stack-operands-0 stack-operands-1 full-locals module private private-c encoding memory memory-optimized modules-object memory-encoding stack objects reversed large single function-limit-linked; do
    case "$version" in
        wasm-tools*) "$validator" validate --features=mvp "$output/$name.wasm" ;;
        *) "$validator" "$output/$name.wasm" ;;
    esac
done
"$runner" tests/wasm/run.js "$output"
CCX_WASM_NODE="$runner" sh tests/aggregate_words.sh "$ccx" wasm
"$runner" -e '
    const bytes = require("fs").readFileSync(process.argv[1]);
    const instance = new WebAssembly.Instance(new WebAssembly.Module(bytes));
    if (instance.exports.high() !== 42 || instance.exports.other() !== 19) process.exit(1);
' "$output/function-limit-linked.wasm"

. tests/runner.sh
for machine in riscv64 aarch64 x86_64; do
    target=targets/$(printf '%s' "$machine" | tr _ -)-linux-lp64.target
    if find_linux_runner "$machine"; then
        "$ccx" build "$tmp/memory-native.build" --target-file="$target" -o "$tmp/native-$machine"
        code=0
        if [ -n "$linux_runner" ]; then
            "$linux_runner" "$tmp/native-$machine" || code=$?
        else
            "$tmp/native-$machine" || code=$?
        fi
        test "$code" -eq 42
    fi
done
