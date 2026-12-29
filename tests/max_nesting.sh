#!/bin/sh
# Exercise the combined statement and expression nesting boundary.
set -eu
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

awk 'BEGIN {
    print "module t.nesting;"
    print "extern \"C\" int id(int v) { return v; }"
    print "int main(void) { int x = 1;"
    for (i = 0; i < 255; ++i) printf "{"
    printf "x = "
    for (i = 0; i < 126; ++i) printf "id("
    printf "1"
    for (i = 0; i < 126; ++i) printf ")"
    printf ";"
    for (i = 0; i < 255; ++i) printf "}"
    print " return x;"
    print "}"
}' > "$tmp/nesting.ccx"
"$@" --emit=obj "$tmp/nesting.ccx" -o "$tmp/nesting.o"
test -s "$tmp/nesting.o"
