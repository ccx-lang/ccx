#!/bin/sh
# Exercise the layout used by a release without relying on the working directory.
set -eu

ccx=$1
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/ccx-installed-targets.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM

version=$(sed -n 's/^static const char version\[\] = "\([^"]*\)";$/\1/p' "$root/src/version.ccx")
test -n "$version"
targets="$work/prefix/lib/ccx/targets"
mkdir -p "$targets" "$work/prefix/bin" "$work/out/targets"
cp "$ccx" "$work/prefix/bin/ccx"
cp "$root"/targets/*.target "$root"/targets/*.target.reloc "$root"/targets/*.imports "$targets"
# The BUILDINFO of a package marks the layout whose target descriptions the compiler uses.
printf 'version %s\n' "$version" > "$work/prefix/BUILDINFO"
ln -s ../prefix/bin/ccx "$work/out/compiler"
cd "$work/out"

printf 'ccx %s\n' "$version" > expected-version
./compiler --version --unknown missing.c > actual-version
cmp expected-version actual-version

status=0
./compiler --help > actual-help 2> help-error || status=$?
if [ "$status" -ne 0 ]; then
    cat help-error >&2
    printf 'ccx --help exited with status %s\n' "$status" >&2
    exit 1
fi
test ! -s help-error
./compiler --help --unknown missing.c > trailing-help 2> help-error
test ! -s help-error
cmp actual-help trailing-help

command_usage()
{
    expected_status=$1
    shift
    status=0
    ./compiler "$@" > usage-out 2> usage-error || status=$?
    test "$status" -eq "$expected_status"
    test ! -s usage-out
    usage=$(sed -n 's/^ccx: usage: //p' usage-error)
    test -n "$usage"
    printf 'ccx: usage: %s\n' "$usage" | cmp - usage-error
    printf '%s\n' "$usage"
}

# The parser and help output must present the same command forms.
{
    command_usage 1
    command_usage 1 build
    command_usage 2 test
    printf '%s\n' 'ccx target check FILE' 'ccx --version' 'ccx --help'
} > expected-help
cmp expected-help actual-help

sed -n '1p' actual-help > compile-help
for text in '[--input=module|ir|obj]' '[--emit=ir|obj|exe|bin]' \
    "If --input is omitted, infer the format from the first input's filename extension." \
    'Output defaults to --emit=obj.' \
    'Module compilation defaults to --target=riscv64-linux-lp64.'; do
    if ! grep -Fq -- "$text" compile-help; then
        printf 'ccx compile usage is missing %s\n' "$text" >&2
        exit 1
    fi
done

printf 'module example;\nint main(void) { return 0; }\n' > example.ccx
for target in "$targets"/*.target; do
    id=${target##*/}
    id=${id%.target}
    # A stale working-directory description must never shadow the installed one.
    printf 'invalid target\n' > "targets/$id.target"
    case $id in
        riscv64-none-lp64)
            ./compiler --target="$id" --emit=obj example.ccx -o "$id.o"
            ;;
        wasm32-none)
            ./compiler --target="$id" --emit=exe --wasm-export=main=example::main example.ccx -o "$id.wasm"
            ;;
        *)
            ./compiler --target="$id" --emit=exe example.ccx -o "$id.exe"
            ;;
    esac
done

id=riscv64-linux-lp64
# Without the package marker, or outside bin/, the working directory supplies the target again.
mv "$work/prefix/BUILDINFO" "$work/BUILDINFO"
if ./compiler --target="$id" --emit=obj example.ccx -o unmarked.o > error 2>&1; then
    echo 'A compiler without the BUILDINFO of a package must ignore lib/ccx beside it' >&2
    exit 1
fi
test -s error
mv "$work/BUILDINFO" "$work/prefix/BUILDINFO"
mkdir "$work/prefix/libexec"
cp "$work/prefix/bin/ccx" "$work/prefix/libexec/ccx"
if "$work/prefix/libexec/ccx" --target="$id" --emit=obj example.ccx -o outside.o > error 2>&1; then
    echo 'A compiler outside bin/ must ignore lib/ccx beside its parent' >&2
    exit 1
fi
test -s error

if ./compiler --target="$id" --target-file="targets/$id.target" --emit=obj example.ccx -o override.o > error 2>&1; then
    echo 'An explicit target file must take priority' >&2
    exit 1
fi
test -s error
cp "$targets/$id.target" "$targets/$id.target.reloc" targets/
rm "$targets/$id.target"
./compiler --target="$id" --emit=obj example.ccx -o fallback.o
test -s fallback.o
