#!/bin/sh
# module-part joins several files into one module, compiled as if they were one file.
set -eu

ccx=$1
. tests/runner.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM

cat > "$work/parted.ccx" <<'SOURCE'
module tests.parted;
import target.layout as layout;

typedef int Count;
struct Item { int value; };
static int scale(int n) { return n * 3; }
SOURCE
cat > "$work/items.ccx" <<'SOURCE'
module tests.parted;

impl Item {
    int get(void) const { return scale(self->value); }
}
static int total(const struct Item *item, Count extra) { return item->get() + extra; }
SOURCE
cat > "$work/entry.ccx" <<'SOURCE'
module tests.parted;

impl Item {
    int doubled(void) const { return self->get() * 2; }
}
int main(void)
{
    struct Item item = {5};
    return total(&item, layout::CHAR_BIT) + item.doubled() - 23;
}
SOURCE
for file in items entry; do
    cp "$work/$file.ccx" "$work/$file.original"
done
{
    cat "$work/parted.ccx"
    tail -n +2 "$work/items.ccx"
    tail -n +2 "$work/entry.ccx"
} > "$work/whole.ccx"

parts() {
    printf 'module-part tests.parted %s/items.ccx\nmodule-part tests.parted %s/entry.ccx\n' "$work" "$work"
}
{
    printf 'module tests.parted %s/parted.ccx\n' "$work"
    parts
    printf 'entry tests.parted\n'
} > "$work/parted.build"
printf 'module tests.parted %s/whole.ccx\nentry tests.parted\n' "$work" > "$work/whole.build"

expect_error() {
    message=$1
    location=$2
    shift 2
    status=0
    result=$("$ccx" "$@" 2>&1) || status=$?
    if [ "$status" -eq 0 ] || ! printf '%s\n' "$result" | grep -Fq "$message" ||
        ! printf '%s\n' "$result" | grep -Fq "$location"; then
        printf 'expected %s at %s, got status %s\n%s\n' "$message" "$location" "$status" "$result" >&2
        exit 1
    fi
}

reject_build() {
    expect_error "$1" "$2" build "$work/parted.build" --target-file=targets/riscv64-linux-lp64.target -o "$work/rejected"
}

expect_30() {
    status=0
    "$@" || status=$?
    if [ "$status" -ne 30 ]; then
        printf 'expected exit status 30 from %s, got %s\n' "$*" "$status" >&2
        exit 1
    fi
}

run_program() {
    case "$1" in
        riscv64-linux-lp64) machine=riscv64 ;;
        aarch64-linux-lp64) machine=aarch64 ;;
        x86-64-linux-lp64) machine=x86_64 ;;
        aarch64-macos-lp64)
            if find_macos_runner arm64; then expect_30 /usr/bin/arch -arm64 "$2"; fi
            return
            ;;
        x86-64-macos-lp64)
            if find_macos_runner x86_64; then expect_30 /usr/bin/arch -x86_64 "$2"; fi
            return
            ;;
    esac
    if find_linux_runner "$machine"; then
        if [ -n "$linux_runner" ]; then
            expect_30 "$linux_runner" "$2"
        else
            expect_30 "$2"
        fi
    fi
}

# The parts compile to the same bytes as the concatenated file.
for target in riscv64-linux-lp64 aarch64-linux-lp64 x86-64-linux-lp64 aarch64-macos-lp64 x86-64-macos-lp64; do
    for level in -O0 -O1; do
        for emit in obj exe; do
            case "$emit" in
                obj) set -- --emit=obj ;;
                exe) set -- ;;
            esac
            "$ccx" build "$work/whole.build" --target-file="targets/$target.target" "$level" "$@" -o "$work/whole"
            "$ccx" build "$work/parted.build" --target-file="targets/$target.target" "$level" "$@" -o "$work/parted"
            if ! cmp "$work/whole" "$work/parted"; then
                printf 'module parts changed the %s %s %s output\n' "$target" "$level" "$emit" >&2
                exit 1
            fi
        done
        run_program "$target" "$work/parted"
    done
done

# Host C marks each part with its own path and keeps the tokens of the concatenated file.
"$ccx" build "$work/parted.build" --target-file=targets/riscv64-linux-lp64.target --emit=host-c -o "$work/parted.c"
"$ccx" build "$work/whole.build" --target-file=targets/riscv64-linux-lp64.target --emit=host-c -o "$work/whole.c"
grep -Fxq "#line 3 \"$work/items.ccx\"" "$work/parted.c"
grep -Fxq "#line 3 \"$work/entry.ccx\"" "$work/parted.c"
[ "$(grep -v '^#line' "$work/parted.c" | tr -d ' \t\n')" = "$(grep -v '^#line' "$work/whole.c" | tr -d ' \t\n')" ]
if command -v cc >/dev/null 2>&1; then
    cc -w -o "$work/host-c" "$work/parted.c"
    expect_30 "$work/host-c"
fi
# Method prototypes are projected from the part that declares them.
cat >> "$work/items.ccx" <<'SOURCE'
impl Item {
    int take(int __ccx_m_extra) const { return __ccx_m_extra + self->value; }
}
export int taken(void) { struct Item item = {1}; return item.take(2); }
SOURCE
expect_error 'reserved method symbol prefix: __ccx_m_extra' "$work/items.ccx:" build "$work/parted.build" \
    --target-file=targets/riscv64-linux-lp64.target --emit=host-c -o "$work/rejected.c"
cp "$work/items.original" "$work/items.ccx"

# Declarations follow the order of the parts, and diagnostics name the part.
printf 'static int early(void) { return late(); }\n' >> "$work/items.ccx"
printf 'static int late(void) { return 1; }\n' >> "$work/entry.ccx"
reject_build 'unknown C identifier: late' "$work/items.ccx:7:"
cp "$work/items.original" "$work/items.ccx"
cp "$work/entry.original" "$work/entry.ccx"
printf 'static int unused(void) { return 0; }\n' >> "$work/items.ccx"
reject_build 'unreferenced private definition: unused' "$work/items.ccx:7:"
cp "$work/items.original" "$work/items.ccx"

printf 'module tests.other;\n' > "$work/items.ccx"
reject_build 'module declaration does not match manifest' "$work/items.ccx:1:"
printf 'module tests.parted;\nimport target.layout as layout;\n' > "$work/items.ccx"
reject_build 'module part cannot declare imports' "$work/items.ccx:2:"
printf 'module tests.parted;\n#config[target.os == "linux"]\nimport target.layout as other;\n' > "$work/items.ccx"
reject_build 'module part cannot declare imports' "$work/items.ccx:2:"
cp "$work/items.original" "$work/items.ccx"
mv "$work/items.ccx" "$work/items.missing"
reject_build 'cannot open input' "$work/items.ccx"
mv "$work/items.missing" "$work/items.ccx"

cp "$work/parted.build" "$work/parted.manifest"
printf 'module-part tests.absent %s/items.ccx\n' "$work" >> "$work/parted.build"
reject_build 'module-part requires a declared module' "$work/parted.build:5:"
cp "$work/parted.manifest" "$work/parted.build"
printf 'module-part tests.parted %s/items.ccx\n' "$work" >> "$work/parted.build"
reject_build 'duplicate module source' "$work/parted.build:5:"
cp "$work/parted.manifest" "$work/parted.build"
printf 'module-part tests.parted %s/parted.ccx\n' "$work" >> "$work/parted.build"
reject_build 'duplicate module source' "$work/parted.build:5:"
cp "$work/parted.manifest" "$work/parted.build"
expect_error 'output path matches input' "$work/parted.build" build "$work/parted.build" \
    --target-file=targets/riscv64-linux-lp64.target -o "$work/entry.ccx"
cmp "$work/entry.ccx" "$work/entry.original"
expect_error 'output path matches input' "$work/entry.ccx" build "$work/parted.build" \
    --target-file=targets/aarch64-linux-lp64.target --meta-map="$work/entry.ccx" -o "$work/mapped"
cmp "$work/entry.ccx" "$work/entry.original"

# Every part belongs to the cached module.
"$ccx" build "$work/parted.build" --target-file=targets/aarch64-linux-lp64.target --cache-dir="$work/cache" \
    --stats="$work/cold" -o "$work/cold-program"
"$ccx" build "$work/parted.build" --target-file=targets/aarch64-linux-lp64.target --cache-dir="$work/cache" \
    --stats="$work/warm" -o "$work/warm-program"
grep -Fxq 'generated 1' "$work/cold"
grep -Fxq 'reused 1' "$work/warm"
cmp "$work/cold-program" "$work/warm-program"
sed 's/ - 23;/ - 22;/' "$work/entry.original" > "$work/entry.ccx"
"$ccx" build "$work/parted.build" --target-file=targets/aarch64-linux-lp64.target --cache-dir="$work/cache" \
    --stats="$work/changed" -o "$work/changed-program"
grep -Fxq 'generated 1' "$work/changed"
if cmp -s "$work/cold-program" "$work/changed-program"; then
    printf 'the cache reused a module after one of its parts changed\n' >&2
    exit 1
fi
cp "$work/entry.original" "$work/entry.ccx"

# A part shares the module scope with its test-source file.
cat > "$work/test.ccx" <<'SOURCE'
module tests.parted;

#test
void checks_part_functions(void) { assert(total(&(struct Item){2}, 1) == 7); }
SOURCE
{
    printf 'module tests.parted %s/parted.ccx\n' "$work"
    parts
    printf 'test-source tests.parted %s/test.ccx\nentry tests.parted\n' "$work"
} > "$work/test.build"
result=$("$ccx" test "$work/test.build" --target-file=targets/riscv64-linux-lp64.target --list)
[ "$result" = 'tests.parted::checks_part_functions' ]
# A declaration prefix may begin a part; the import scan leaves it to declaration parsing.
printf 'module tests.parted;\n#test\nvoid misplaced(void) {}\n' > "$work/items.ccx"
expect_error 'put #test in the registered test-source file' "$work/items.ccx:2:" test "$work/test.build" \
    --target-file=targets/riscv64-linux-lp64.target --list
cp "$work/items.original" "$work/items.ccx"
