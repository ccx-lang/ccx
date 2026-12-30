#!/bin/sh
set -eu

ccx=$1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM

case "$(uname -s):$(uname -m)" in
    Darwin:arm64) target=aarch64-macos-lp64 ;;
    Darwin:x86_64) target=x86-64-macos-lp64 ;;
    Linux:aarch64) target=aarch64-linux-lp64 ;;
    Linux:riscv64) target=riscv64-linux-lp64 ;;
    Linux:x86_64) target=x86-64-linux-lp64 ;;
    *) printf 'SKIP %s: no native target for this host\n' "$0" >&2; exit 0 ;;
esac

cat > "$work/types.ccx" <<'SOURCE'
module tests.typedef_labels_types;

export typedef int Imported;
SOURCE
cat > "$work/labels.ccx" <<'SOURCE'
module tests.typedef_labels;
import tests.typedef_labels_types as types;

typedef int FileLabel;

int main(void)
{
    FileLabel total = 0;
    goto FileLabel;
    total = 100;
FileLabel:
    total = (FileLabel)1;
    {
        typedef int BlockLabel;
        BlockLabel value = 0;
        goto BlockLabel;
        value = 100;
    BlockLabel:
        value = (BlockLabel)10;
        total += value;
    }

    types::Imported value = 0;
    goto Imported;
    value = 100;
Imported:
    value = (types::Imported)10;

    typedef int SwitchLabel;
    switch (total + 1) {
    case 1 ? 12 : 0:
        goto SwitchLabel;
        value = 100;
    SwitchLabel:
        value += (SwitchLabel)1;
        break;
    default:
        return 1;
    }

    for (int i = 0; i < 2; ++i) {
        typedef int LoopLabel;
        goto LoopLabel;
        value = 100;
    LoopLabel:
        value += (LoopLabel)10;
    }
    return value == 31 ? 42 : 2;
}
SOURCE
cat > "$work/labels.build" <<MANIFEST
module tests.typedef_labels $work/labels.ccx
module tests.typedef_labels_types $work/types.ccx
entry tests.typedef_labels
MANIFEST

expect_42()
{
    result=0
    "$1" || result=$?
    if [ "$result" -ne 42 ]; then
        printf '%s: expected exit 42 from %s, got %s\n' "$0" "$1" "$result" >&2
        exit 1
    fi
}

for opt in -O0 -O1; do
    "$ccx" build "$work/labels.build" --target-file="targets/$target.target" "$opt" -o "$work/labels"
    expect_42 "$work/labels"
done
"$ccx" build "$work/labels.build" --target-file="targets/$target.target" --emit=host-c -o "$work/labels.c"
"${CCX_TEST_CLANG:-cc}" -std=c11 -Wall -Wextra -Wpedantic -Werror "$work/labels.c" -o "$work/labels-host"
expect_42 "$work/labels-host"
