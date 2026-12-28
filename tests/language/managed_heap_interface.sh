#!/bin/sh
set -eu

ccx=$1
target=riscv64-linux-lp64
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

reject()
{
    expected=$1
    shift
    if "$ccx" "$@" -o "$tmp/rejected" 2>"$tmp/error"; then
        printf 'expected rejection: %s\n' "$expected" >&2
        exit 1
    fi
    if ! grep -Fq -- "$expected" "$tmp/error"; then
        printf 'expected diagnostic: %s\n' "$expected" >&2
        cat "$tmp/error" >&2
        exit 1
    fi
    test ! -e "$tmp/rejected"
}

# Keep the consumer unchanged so only the provider's interface can invalidate its cache entry.
cat > "$tmp/heap_api.single" <<'SOURCE'
module t.heap_api;
export struct Node { heap Node child; int value; };
export heap Node make(void) { return nullptr; }
SOURCE
cat > "$tmp/heap_entry.ccx" <<'SOURCE'
module t.heap_entry;
import t.heap_api as api;
export int field_size(span struct api::Node nodes) { return sizeof nodes[0].child.value; }
export heap api::Node forward(void) { return api::make(); }
int main(void) { return 42; }
SOURCE
cat > "$tmp/heap_cache.build" <<MANIFEST
target targets/$target.target
module t.heap_api $tmp/heap_api.ccx
module t.heap_entry $tmp/heap_entry.ccx
entry t.heap_entry
MANIFEST
cp "$tmp/heap_api.single" "$tmp/heap_api.ccx"
"$ccx" build "$tmp/heap_cache.build" --cache-dir="$tmp/cache" -o "$tmp/cold"
"$ccx" build "$tmp/heap_cache.build" --cache-dir="$tmp/cache" --stats="$tmp/warm.stats" -o "$tmp/warm"
grep -Fxq 'reused 2' "$tmp/warm.stats"
cmp "$tmp/cold" "$tmp/warm"

sed 's/heap Node child;/heap Node child[];/' "$tmp/heap_api.single" > "$tmp/heap_api.ccx"
reject 'a heap group requires [i].member' build "$tmp/heap_cache.build" --cache-dir="$tmp/cache"
sed 's/heap Node make/heap Node[] make/' "$tmp/heap_api.single" > "$tmp/heap_api.ccx"
reject 'heap return cannot mix a single object and a group' build "$tmp/heap_cache.build" --cache-dir="$tmp/cache"

# Compile separately so matching source types cannot hide a missing shape in the ELF signature.
cat > "$tmp/heap_link_caller.ccx" <<'SOURCE'
module t.heap_link;
export struct Node { int value; };
export heap Node make(void);
export heap Node forward(void) { return make(); }
int main(void) { return 42; }
SOURCE
cat > "$tmp/heap_link_callee.ccx" <<'SOURCE'
module t.heap_link;
export struct Node { int value; };
export heap Node make(void) { return nullptr; }
SOURCE
sed 's/heap Node make/heap Node[] make/' "$tmp/heap_link_callee.ccx" > "$tmp/heap_link_group.ccx"
"$ccx" --target="$target" --emit=obj "$tmp/heap_link_caller.ccx" -o "$tmp/heap_link_caller.o"
"$ccx" --target="$target" --emit=obj "$tmp/heap_link_callee.ccx" -o "$tmp/heap_link_callee.o"
"$ccx" --target="$target" --emit=obj "$tmp/heap_link_group.ccx" -o "$tmp/heap_link_group.o"
"$ccx" --target="$target" --emit=exe "$tmp/heap_link_caller.o" "$tmp/heap_link_callee.o" -o "$tmp/linked"
reject 'incompatible linked function signatures: ccx.module.t.heap_link.make' \
    --target="$target" --emit=exe "$tmp/heap_link_caller.o" "$tmp/heap_link_group.o"
