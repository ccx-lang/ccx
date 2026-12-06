#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

cat > "$tmp/annotated.ccx" <<'SOURCE'
module tests.release_sample;

static int private_answer(void)
{
    return 42;
}

#test
void checks_private_answer(void)
{
    const char *message = "test body isolation probe";
    assert(private_answer() == 42 && message[0] == 't');
}

export extern "C" int release_answer(void)
{
    return private_answer();
}

#test
void checks_public_answer(void)
{
    assert(release_answer() == 42);
}
SOURCE
# Each fixture body has one unindented closing brace. Keep its original lines for host C.
awk '
    /^#test$/ { test_body = 1 }
    test_body { print ""; if ($0 == "}") test_body = 0; next }
    { print }
' "$tmp/annotated.ccx" > "$tmp/control.ccx"
cat > "$tmp/entry.ccx" <<'SOURCE'
module tests.release_entry;
import tests.release_sample as sample;

int main(void)
{
    return sample::release_answer();
}
SOURCE

failed=0
compare() {
    if ! cmp "$1" "$2"; then
        printf 'Test code isolation failed for %s\n' "$3" >&2
        failed=1
    fi
}

compare_builds() {
    cp "$tmp/annotated.ccx" "$tmp/sample.ccx"
    "$ccx" build "$tmp/build.ccx" "$@" -o "$tmp/artifact"
    cp "$tmp/artifact" "$tmp/annotated-output"
    cp "$tmp/control.ccx" "$tmp/sample.ccx"
    "$ccx" build "$tmp/build.ccx" "$@" -o "$tmp/artifact"
    compare "$tmp/annotated-output" "$tmp/artifact" "$label $*"
}

for target in riscv64-linux-lp64 aarch64-macos-lp64; do
    cat > "$tmp/hosted.ccx" <<MANIFEST
target targets/$target.target
module tests.release_sample $tmp/sample.ccx
module tests.release_entry $tmp/entry.ccx
entry tests.release_entry
MANIFEST
    for optimization in -O0 -O1; do
        for format in obj exe; do
            cp "$tmp/hosted.ccx" "$tmp/build.ccx"
            label="$target without test registration"
            if [ "$format" = obj ]; then
                set -- --emit=obj "$optimization"
            else
                set -- "$optimization"
            fi
            compare_builds "$@"
            cp "$tmp/annotated-output" "$tmp/unregistered-output"
            printf 'test tests.release_sample\n' >> "$tmp/build.ccx"
            label="$target with test registration"
            compare_builds "$@"
            compare "$tmp/unregistered-output" "$tmp/annotated-output" "$target $format $optimization test registration"
        done
    done
done

cat > "$tmp/build.ccx" <<MANIFEST
target targets/riscv64-linux-lp64.target
module tests.release_sample $tmp/sample.ccx
entry tests.release_sample
MANIFEST
label='host C without test registration'
compare_builds --emit=host-c -O0
cp "$tmp/annotated-output" "$tmp/unregistered-output"
printf 'test tests.release_sample\n' >> "$tmp/build.ccx"
label='host C with test registration'
compare_builds --emit=host-c -O0
compare "$tmp/unregistered-output" "$tmp/annotated-output" 'host C test registration'

cat > "$tmp/build.ccx" <<MANIFEST
target targets/wasm32-none.target
module tests.release_sample $tmp/sample.ccx
wasm-export answer release_answer
MANIFEST
label=wasm32-none
compare_builds -O0
compare_builds -O1

cat > "$tmp/build.ccx" <<MANIFEST
target targets/riscv64-none-lp64.target
module tests.release_sample $tmp/sample.ccx
runtime none
startup none
entry-symbol release_answer
memory-layout tests/targets/bare_elf.layout
MANIFEST
label=riscv64-none-lp64
compare_builds -O0
compare_builds -O1

# A skipped test body has no name binding until the module is built for testing.
cp "$tmp/hosted.ccx" "$tmp/build.ccx"
printf 'test tests.release_sample\n' >> "$tmp/build.ccx"
sed 's/assert(release_answer() == 42);/undefined_test_function();/' "$tmp/annotated.ccx" > "$tmp/sample.ccx"
"$ccx" build "$tmp/build.ccx" -o "$tmp/artifact"
status=0
"$ccx" test "$tmp/build.ccx" --list > "$tmp/test-list" 2> "$tmp/error" || status=$?
test "$status" -eq 2
grep -Fq 'unknown C identifier: undefined_test_function' "$tmp/error"

exit "$failed"
