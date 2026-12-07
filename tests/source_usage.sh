#!/bin/sh
set -eu

ccx=$1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM

cat > "$work/build.ccx" <<MANIFEST
target targets/riscv64-linux-lp64.target
module tests.usage $work/usage.ccx
entry tests.usage
MANIFEST
cp "$work/build.ccx" "$work/test.build"
printf 'test-source tests.usage %s/test.ccx\n' "$work" >> "$work/test.build"

expect_unused() {
    expected_status=$1
    name=$2
    shift 2
    status=0
    result=$("$ccx" "$@" 2>&1) || status=$?
    if [ "$status" -ne "$expected_status" ] || ! has_unused "$name"; then
        printf 'expected an unused definition for %s, got status %s\n%s\n' "$name" "$status" "$result" >&2
        exit 1
    fi
}

has_unused() {
    printf '%s\n' "$result" | grep -Eq "unreferenced private definition: $1\$"
}

expect_unused_set() {
    expected=$1
    shift
    status=0
    result=$("$ccx" "$@" 2>&1) || status=$?
    names=$(printf '%s\n' "$result" | sed -n 's/^.*unreferenced private definition: //p' | LC_ALL=C sort)
    if [ "$status" -ne 1 ] || [ "$names" != "$expected" ]; then
        printf 'expected exactly these unused definitions (status 1):\n%s\ngot status %s\n%s\n' \
            "$expected" "$status" "$result" >&2
        exit 1
    fi
}

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
int main(void) { return 0; }
static int tested_only(void) { return 21; }
SOURCE
cat > "$work/test.ccx" <<'SOURCE'
module tests.usage;
#test
void sees_private_definition(void) { assert(tested_only() == 21); }
SOURCE
expect_unused 1 tested_only build "$work/test.build" -o "$work/ordinary"
expect_unused 2 tested_only test "$work/test.build" --list

sed 's/static int tested_only(void) { return 21; }/static int tested_only = 21;/' "$work/usage.ccx" > "$work/object.ccx"
mv "$work/object.ccx" "$work/usage.ccx"
sed 's/tested_only()/tested_only/' "$work/test.ccx" > "$work/data-test.ccx"
mv "$work/data-test.ccx" "$work/test.ccx"
expect_unused 1 tested_only build "$work/test.build" --emit=obj -o "$work/ordinary.o"
expect_unused 2 tested_only test "$work/test.build" --list

printf 'module tests.usage;\ntypedef char Buffer[sizeof tested_only];\n#test\nvoid sees_size(void) { assert(sizeof(Buffer) > 0); }\n' > "$work/test.ccx"
expect_unused 2 tested_only test "$work/test.build" --list

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
static int hidden;
static char unused_buf[sizeof hidden];
int main(void) { return 0; }
SOURCE
expect_unused_set 'hidden
unused_buf' build "$work/build.ccx" --emit=obj -o "$work/ordinary.o"

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
static int first_bound, second_bound;
static char first[sizeof first_bound], second[sizeof second_bound];
int main(void) { return sizeof second; }
SOURCE
expect_unused_set 'first
first_bound' build "$work/build.ccx" --emit=obj -o "$work/ordinary.o"
sed 's/return sizeof second;/return sizeof first;/' "$work/usage.ccx" > "$work/swapped.ccx"
mv "$work/swapped.ccx" "$work/usage.ccx"
expect_unused_set 'second
second_bound' build "$work/build.ccx" --emit=obj -o "$work/ordinary.o"

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
static int first_bound, second_bound;
struct Item { int value; };
impl Item {
    int first(char bytes[sizeof first_bound]) { return self->value + (bytes != 0); }
    int second(char bytes[sizeof second_bound]) { return self->value + (bytes != 0); }
}
int main(void) { struct Item item = {0}; return item.second(0); }
SOURCE
expect_unused_set 'Item::first
first_bound' build "$work/build.ccx" --emit=obj -o "$work/ordinary.o"
sed 's/return item.second(0);/return item.first(0);/' "$work/usage.ccx" > "$work/swapped.ccx"
mv "$work/swapped.ccx" "$work/usage.ccx"
expect_unused_set 'Item::second
second_bound' build "$work/build.ccx" --emit=obj -o "$work/ordinary.o"

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
static int hidden;
int main(void) { static char unused_buf[sizeof hidden]; return 0; }
SOURCE
expect_unused_set 'hidden
unused_buf' build "$work/build.ccx" --emit=obj -o "$work/ordinary.o"

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
static int first(void);
static int second(void) { return first(); }
static int first(void) { return second(); }
int main(void) { return 0; }
SOURCE
expect_unused 1 second build "$work/build.ccx" --emit=host-c -o "$work/ordinary.c"
has_unused first

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
struct Hidden { int value; };
impl Hidden {
    int idle(void) const { return self->value; }
}
static int lonely(void) { return 0; }
int main(void) { static int counter; return 0; }
SOURCE
expect_unused 1 Hidden::idle build "$work/build.ccx" --emit=obj -o "$work/ordinary.o"
has_unused lonely
has_unused counter

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
static int twice(int value) { return value * 2; }
int main(void) { return twice(0); }
SOURCE
printf 'module tests.usage;\n#test\nvoid passes(void) { assert(1); }\n' > "$work/test.ccx"
sed '/^entry /d' "$work/test.build" > "$work/no-entry.build"
expect_unused 2 main test "$work/no-entry.build" --list
has_unused twice
"$ccx" test "$work/test.build" --list

printf 'static int separate(void) { return 1; }\nint main(void) { return 0; }\n' > "$work/ordinary.c"
"$ccx" --target=riscv64-linux-lp64 --emit=obj "$work/ordinary.c" -o "$work/ordinary.o"

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
static int addressed(void) { return 3; }
static int leaf = 7;
static int *middle = &leaf;
static int size_only;
static int bound_only;
static const int enum_table[] = {1, 2, 3};
static const int typedef_table[] = {1, 2, 3};
static const int member_table[] = {1, 2, 3};
enum { N = sizeof enum_table / sizeof enum_table[0] };
typedef char Buffer[sizeof typedef_table];
struct Box { char data[sizeof member_table]; };
export int (*callback)(void) = addressed;
export int **root = &middle;
export char bound[sizeof bound_only];
int main(void) { return sizeof size_only + callback() - **root; }
SOURCE
"$ccx" build "$work/build.ccx" -o "$work/ordinary"
cat > "$work/test.ccx" <<'SOURCE'
module tests.usage;
static int desc[3];
typedef char TestBuffer[sizeof desc];
#test
void passes(void) { assert(sizeof(TestBuffer) == 12); }
SOURCE
"$ccx" test "$work/test.build" --list

cat > "$work/usage.ccx" <<'SOURCE'
module tests.usage;
static const int table[] = {1, 2, 3};
typedef char Buffer[sizeof table];
static int leaf(void) { return sizeof(Buffer); }
static int a(void) { return leaf(); }
static int b(void) { static int counter = 2; return counter; }
SOURCE
cat > "$work/wasm.build" <<MANIFEST
target targets/wasm32-none.target
module tests.usage $work/usage.ccx
wasm-export a tests.usage::a
wasm-export b tests.usage::b
MANIFEST
"$ccx" build "$work/wasm.build" --emit=obj -o "$work/selected.o"
for pass in cold warm; do
    "$ccx" build "$work/wasm.build" --cache-dir="$work/cache" --stats="$work/$pass.stats" -o "$work/$pass.wasm"
done
grep -Fxq 'reused 1' "$work/warm.stats"
cmp "$work/cold.wasm" "$work/warm.wasm"
sed '/^wasm-export b /d' "$work/wasm.build" > "$work/one-export.build"
expect_unused 1 b build "$work/one-export.build" --cache-dir="$work/cache" -o "$work/unselected.wasm"
has_unused counter
expect_unused 1 b build "$work/one-export.build" --emit=obj -o "$work/unselected.o"

# Keep the checksum valid so the cache reader must validate the graph itself.
for field in origin target; do
    "${PYTHON:-python3}" - "$work/cache" "$field" <<'PYTHON'
import hashlib
from pathlib import Path
import struct
import sys

entry, = Path(sys.argv[1]).glob("*.o")
data = bytearray(entry.read_bytes())
digest_size = hashlib.sha256().digest_size
trailer = len(data) - 16 - 3 * digest_size
object_size, interface_size = struct.unpack_from("<QQ", data, trailer)
graph = object_size + interface_size
definitions, references = struct.unpack_from("<QQ", data, graph)
assert references == 3
# The graph ends with fixed-size reference records (origin followed by NAME_SIZE bytes).
origin_size, name_size = 4, 80
edge = trailer - references * (origin_size + name_size)
if sys.argv[2] == "origin":
    struct.pack_into("<I", data, edge, definitions + 1)
else:
    data[edge + origin_size + name_size - 1] = ord("x")
data[-digest_size:] = hashlib.sha256(data[:-digest_size]).digest()
entry.write_bytes(data)
PYTHON
    "$ccx" build "$work/wasm.build" --cache-dir="$work/cache" --stats="$work/rebuilt.stats" -o "$work/rebuilt.wasm"
    if ! grep -Fxq 'reused 0' "$work/rebuilt.stats"; then
        printf 'accepted cached reference with invalid %s\n' "$field" >&2
        exit 1
    fi
    cmp "$work/cold.wasm" "$work/rebuilt.wasm"
done
"$ccx" build "$work/wasm.build" --cache-dir="$work/cache" --stats="$work/repaired.stats" -o "$work/repaired.wasm"
grep -Fxq 'reused 1' "$work/repaired.stats"
