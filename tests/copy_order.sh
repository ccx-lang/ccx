#!/bin/sh
set -eu

ccx=$1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM

# Copying a member or element computes the destination address before the source address,
# whatever order the host compiler uses for function arguments. Six copies cover nested
# members and an array element.
cat > "$work/copy_order.ccx" <<'C'
module t.copy_order;
struct Loc { const char *file; int line, column; };
struct Export { char *name; char *symbol; struct Loc loc; int pair[2]; };
extern "C" void copy(struct Export *to, struct Export *from) { *to = *from; }
C
"$ccx" --target=riscv64-linux-lp64 --emit=ir "$work/copy_order.ccx" -o "$work/copy_order.ir"
awk '
{ line[NR] = $0 }
END {
    for (i = 3; i < NR; i++) {
        if (line[i] !~ / = load / || line[i - 1] !~ / = ptradd / || line[i - 2] !~ / = ptradd /)
            continue
        split(line[i - 2], to, " "); split(line[i - 1], from, " ")
        split(line[i], value, " "); split(line[i + 1], store, " ")
        if (value[5] == from[1] "," && store[3] == to[1] "," && store[4] == value[1] ",")
            ordered++
        else
            reversed++
    }
    if (ordered != 6 || reversed) {
        printf "copy order: %d ordered, %d reversed\n", ordered, reversed > "/dev/stderr"
        exit 1
    }
}' "$work/copy_order.ir"
