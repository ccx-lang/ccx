#!/bin/sh
set -eu

ccx=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
target=riscv64-none-lp64
layout=tests/targets/bare_elf.layout

# A standalone platform-none target can omit the Linux exit and syscall rules.
sed -e 's/^platform linux /platform none /' -e '/^syscall /d' -e '/^rule exit/d' \
    -e '/^rule syscall\./d' -e '/^abi\.leaf\.registers /d' -e '/^abi\.call\.preserved /d' \
    targets/riscv64-linux-lp64.target > "$tmp/no-runtime.target"
"$ccx" target check "$tmp/no-runtime.target"
sed 's/^platform none /platform linux /' "$tmp/no-runtime.target" > "$tmp/hosted.target"
if "$ccx" target check "$tmp/hosted.target" 2>"$tmp/error"; then
    exit 1
fi
grep -Fq 'missing backend rule: exit' "$tmp/error"

cat > "$tmp/support.ccx" <<'C'
module board.library;
extern "C" const long read_only = 3;
extern "C" long initialized = 39;
static long zeroed[8];
extern "C" long read_value(void) { return read_only + initialized + zeroed[0]; }
C
cat > "$tmp/start.ccx" <<'C'
module board.startup;
extern "C" long read_value(void);
extern "C" long initialized;
extern "C" char __bss_start, __bss_end, __stack_top;
extern "C" void *bounds[] = { &__bss_start, &__bss_end, &__stack_top, &initialized };
extern "C" int _start(void) {
    return (int)read_value() + (&__bss_start == &__bss_end || &__stack_top == &__bss_end);
}
C
"$ccx" --target="$target" --emit=obj "$tmp/start.ccx" -o "$tmp/start.o"
"$ccx" --target="$target" --emit=ir "$tmp/support.ccx" -o "$tmp/support.ir"
"$ccx" --emit=obj "$tmp/support.ir" -o "$tmp/support.o"
link() {
    "$ccx" --target="$target" --emit=exe --runtime=none --startup=none "$@"
}
link --entry-symbol=_start --memory-layout="$layout" "$tmp/support.o" "$tmp/start.o" -o "$tmp/image"
cat > "$tmp/board.build" <<MANIFEST
target targets/$target.target
runtime none
startup none
entry-symbol _start
memory-layout $layout
module board.library $tmp/support.ccx
module board.startup $tmp/start.ccx
MANIFEST
"$ccx" build "$tmp/board.build" --cache-dir="$tmp/cache" -o "$tmp/manifest"
{ printf 'module board.one;\n'; sed 1d "$tmp/support.ccx"; sed 1d "$tmp/start.ccx"; } > "$tmp/one.ccx"
link --entry-symbol=_start --memory-layout="$layout" "$tmp/one.ccx" -o "$tmp/direct"
"$ccx" --target="$target" --emit=ir "$tmp/one.ccx" -o "$tmp/one.ir"
link --entry-symbol=_start --memory-layout="$layout" "$tmp/one.ir" -o "$tmp/direct-ir"
cmp "$tmp/direct" "$tmp/direct-ir"

# Check ELF64 fields, data relocation values and the target of the emitted RV64 call.
cat > "$tmp/check_image.py" <<'PY'
import struct
import sys

image = open(sys.argv[1], "rb").read()
assert image[:7] == b"\x7fELF\x02\x01\x01"
kind, machine, _, entry, phoff, shoff, _, _, phsize, phnum, shsize, shnum, shnames = struct.unpack_from(
    "<HHIQQQIHHHHHH", image, 16
)
assert (kind, machine, phsize, phnum, shsize) == (2, 243, 56, 4, 64)
headers = [struct.unpack_from("<IIQQQQQQ", image, phoff + i * phsize) for i in range(phnum)]
assert [(hdr[1], hdr[3]) for hdr in headers] == [
    (5, 0x80000000), (4, 0x80040000), (6, 0x80080000), (6, 0x80090000)
]
for kind, _, offset, address, physical, filesz, memsz, align in headers:
    assert kind == 1 and address == physical and align == 4096
    assert offset % align == address % align and offset + filesz <= len(image)
    assert 0 <= filesz <= memsz
text, rodata, data, bss = headers
assert text[5] == text[6] and rodata[5:7] == (8, 8)
assert data[5:7] == (40, 40) and bss[5:7] == (0, 64)
assert struct.unpack_from("<Q", image, rodata[2]) == (3,)
assert struct.unpack_from("<Q", image, data[2]) == (39,)
sections = [struct.unpack_from("<IIQQQQIIQQ", image, shoff + i * shsize) for i in range(shnum)]
assert sections[shnames][1] == 3
symtab = next(hdr for hdr in sections if hdr[1] == 2)
strings = sections[symtab[6]][4]
symbols = {}
for offset in range(symtab[4] + 24, symtab[4] + symtab[5], 24):
    name, info, _, section, address, size = struct.unpack_from("<IBBHQQ", image, offset)
    if name:
        start = strings + name
        symbols[image[start:image.index(b"\0", start)].decode()] = (info, section, address, size)
assert symbols["_start"][2] == entry and text[3] < entry < text[3] + text[6]
assert symbols["ccx.module.board.library.zeroed"][2:] == (bss[3], bss[6])
boundary = (bss[3], bss[3] + bss[6], 0x80100000)
for symbol, address in zip(("__bss_start", "__bss_end", "__stack_top"), boundary):
    assert symbols[symbol][1:3] == (0xFFF1, address)
bounds = data[2] + symbols["bounds"][2] - data[3]
assert struct.unpack_from("<4Q", image, bounds) == (*boundary, symbols["initialized"][2])

def signed(bits, width):
    return bits - (1 << width) if bits >> (width - 1) else bits

def pc_relative_target(pc, first, second):
    return pc + signed(first & 0xFFFFF000, 32) + signed(second >> 20, 12)

offset = text[2] + entry - text[3]
words = [word for (word,) in struct.iter_unpack("<I", image[offset:offset + symbols["_start"][3]])]
targets = {
    (second & 0x7F, pc_relative_target(entry + i * 4, first, second))
    for i, (first, second) in enumerate(zip(words, words[1:]))
    if first & 0x7F == 0x17
}
assert (0x67, symbols["read_value"][2]) in targets
assert (0x13, boundary[0]) in targets and (0x13, boundary[1]) in targets

print(entry)
for header in headers:
    print(*header)
    offset, size = header[2], header[5]
    print(image[offset:offset + size].hex())
for name, symbol in sorted(symbols.items()):
    print(name, *symbol)
PY
# The two paths order symbol table entries differently. Compare the loaded image and the symbols by name.
for image in "$tmp/image" "$tmp/manifest"; do
    python3 "$tmp/check_image.py" "$image" > "$image.layout"
done
cmp "$tmp/image.layout" "$tmp/manifest.layout"

reject() {
    diagnostic=$1
    shift
    if "$@" -o "$tmp/rejected" 2>"$tmp/error"; then
        printf 'unexpected success: %s\n' "$*" >&2
        exit 1
    fi
    grep -F "$diagnostic" "$tmp/error" >/dev/null || { cat "$tmp/error" >&2; exit 1; }
    test ! -e "$tmp/rejected"
}
reject 'missing bare ELF entry definition: missing' link --entry-symbol=missing --memory-layout="$layout" "$tmp/start.o"
reject 'bare ELF entry must be a text function: initialized' link --entry-symbol=initialized --memory-layout="$layout" "$tmp/support.o"
reject 'undefined linked symbol: read_value' link --entry-symbol=_start --memory-layout="$layout" "$tmp/start.o"
reject 'bare ELF requires runtime none, startup, entry-symbol and memory-layout' "$ccx" --target="$target" --emit=exe "$tmp/start.o"
reject 'bare ELF options require an ELF target with platform none' "$ccx" --target=riscv64-linux-lp64 --emit=exe --runtime=none "$tmp/one.ccx"
reject 'bare ELF options require executable output' "$ccx" --target="$target" --emit=obj --startup=none "$tmp/one.ccx"
reject 'coverage requires a hosted executable' link --entry-symbol=_start --memory-layout="$layout" --coverage-map="$tmp/map" "$tmp/one.ccx"
test ! -e "$tmp/map"
reject 'empty or duplicate bare ELF option: runtime' link --runtime=none "$tmp/start.o"

printf 'module board.hosted_start;\nint main(void) { return 42; }\nextern "C" void _start(void) {}\n' \
    > "$tmp/hosted-start.ccx"
reject 'symbol reserved by executable startup: _start' "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/hosted-start.ccx"
"$ccx" --target=riscv64-linux-lp64 --emit=obj "$tmp/hosted-start.ccx" -o "$tmp/hosted-start.o"
reject 'symbol reserved by executable startup: _start' "$ccx" --target=riscv64-linux-lp64 --emit=exe "$tmp/hosted-start.o"
if "$ccx" test tests/native/bare_elf.build --target-file="targets/$target.target" 2>"$tmp/error"; then
    printf 'bare ELF target unexpectedly ran native tests\n' >&2
    exit 1
fi
grep -Fq 'native test execution requires a hosted target' "$tmp/error"

virt_link() {
    "$ccx" --target="$target" --emit=exe --runtime=none --entry-symbol=_start \
        --memory-layout=boards/riscv64-virt.layout "$@"
}
reject 'unsupported bare ELF startup: invalid' virt_link --startup=invalid "$tmp/support.o"
reject 'rv64.virt startup requires a definition of ccx_boot' virt_link --startup=rv64.virt "$tmp/support.o"
printf 'module board.invalid_boot;\nextern "C" int ccx_boot(void) { return 0; }\n' > "$tmp/invalid-boot.ccx"
reject 'rv64.virt startup requires void ccx_boot(void)' virt_link --startup=rv64.virt "$tmp/invalid-boot.ccx"
printf 'module board.duplicate_entry;\nextern "C" void ccx_boot(void) {}\nextern "C" void _start(void) {}\n' \
    > "$tmp/duplicate-entry.ccx"
reject 'duplicate linked symbol: _start' virt_link --startup=rv64.virt "$tmp/duplicate-entry.ccx"
long_entry=$(printf '%080d' 0 | tr 0 x)
reject 'bare ELF startup symbol is too long' "$ccx" --target="$target" --emit=exe --runtime=none --startup=rv64.virt \
    --entry-symbol="$long_entry" --memory-layout="$layout" "$tmp/duplicate-entry.ccx"
sed -e 's/^platform linux /platform none /' -e '/^syscall /d' targets/aarch64-linux-lp64.target > "$tmp/other.target"
cp targets/aarch64-linux-lp64.target.reloc "$tmp/other.target.reloc"
reject 'rv64.virt startup requires an RV64 LP64 target' "$ccx" --target-file="$tmp/other.target" \
    --emit=exe --runtime=none --startup=rv64.virt --entry-symbol=_start --memory-layout="$layout" "$tmp/duplicate-entry.ccx"

printf 'module board.reserved;\nextern "C" int _start(void) { return 1; }\nextern "C" char __bss_start = 0;\n' \
    > "$tmp/reserved.ccx"
reject 'symbol reserved by bare ELF layout: __bss_start' link --entry-symbol=_start --memory-layout="$layout" "$tmp/reserved.ccx"

reject_layout() {
    sed "$1" "$layout" > "$tmp/invalid.layout"
    reject "$2" link --entry-symbol=_start --memory-layout="$tmp/invalid.layout" "$tmp/support.o" "$tmp/start.o"
}
reject_layout 's/memory 1/memory 2/' 'unsupported bare ELF layout version'
reject_layout 's/0x100000/0xffffffffffffffff/' 'invalid bare ELF RAM range'
reject_layout 's/text 0x80000000/text 0x80000001/' 'misaligned bare ELF range: text'
reject_layout 's/text 0x80000000/text 0x7ffff000/' 'bare ELF ranges overlap or are out of order: text'
reject_layout 's/rodata 0x80040000/rodata 0x80000000/' 'bare ELF ranges overlap or are out of order: rodata'
reject_layout 's/0x100000/0x90020/' 'bare ELF range exceeds RAM: bss'
reject_layout 's/stack 0x800f0000/stack 0x80090000/' 'bare ELF ranges overlap or are out of order: stack'
reject_layout 's/stack 0x800f0000 0x10000/stack 0x800f0000 0x10001/' 'invalid bare ELF stack size'
sed 's/0x100000/0xfff00000/;s/0x80040000/0xff000000/;s/0x80080000/0xff001000/;s/0x80090000/0xff002000/;s/0x800f0000/0xff003000/' "$layout" > "$tmp/far.layout"
sed 's/0x80000000/0x10000/g' "$tmp/far.layout" > "$tmp/invalid.layout"
reject 'operands outside target encoding range: addr.high' link --entry-symbol=_start --memory-layout="$tmp/invalid.layout" "$tmp/support.o" "$tmp/start.o"

# The fixed BSS address sits at the split address limit when both conditional
# branches use their long form. Shortening the nearby branch moves the address
# instruction earlier and puts the high part of the displacement out of range.
cat > "$tmp/branch-boundary.layout" <<'LAYOUT'
memory 1;
ram 0x10000 0x90000000;
text 0x10000;
rodata 0x20000;
data 0x30000;
bss 0x80010000;
stack 0x80020000 0x10000;
LAYOUT
cat > "$tmp/branch-boundary.ir" <<'IR'
ir 1
target riscv64-none-lp64
global @padding bss 2568, 4;
global @fixed bss 8, 4;
func @_start(%first: i32, %second: i32, %out: ptr) -> i32 {
entry:
  cbr i32 %first, middle, far
middle:
  cbr i32 %second, near, skip
near:
  store volatile i64 %out, 99, align 8
  br skip
skip:
IR
awk 'BEGIN { for (i = 0; i < 380; ++i) printf "  store volatile i64 %%out, %d, align 8\n", i }' \
    >> "$tmp/branch-boundary.ir"
cat >> "$tmp/branch-boundary.ir" <<'IR'
  %where = addr @fixed
  store volatile i64 %where, 1, align 8
  %pad = addr @padding
  store volatile i64 %pad, 1, align 8
  ret 1
far:
  ret 2
}
IR
link -O1 --entry-symbol=_start --memory-layout="$tmp/branch-boundary.layout" "$tmp/branch-boundary.ir" \
    -o "$tmp/branch-boundary-direct"
"$ccx" --emit=obj -O1 "$tmp/branch-boundary.ir" -o "$tmp/branch-boundary.o"
link --entry-symbol=_start --memory-layout="$tmp/branch-boundary.layout" "$tmp/branch-boundary.o" \
    -o "$tmp/branch-boundary-linked"
cmp "$tmp/branch-boundary-direct" "$tmp/branch-boundary-linked"

# Layout changes re-link the same cached module object and move the entry address.
cat > "$tmp/boot.ccx" <<'CCX'
module board.boot;
extern "C" int boot(void) { return 42; }
CCX
cat > "$tmp/module.build" <<MANIFEST
target targets/$target.target
runtime none
startup none
entry-symbol boot
memory-layout $layout
module board.boot $tmp/boot.ccx
MANIFEST
"$ccx" build "$tmp/module.build" --cache-dir="$tmp/cache" --stats="$tmp/cold" -o "$tmp/module"
sed 's/text 0x80000000/text 0x80001000/' "$layout" > "$tmp/moved.layout"
sed "s|$layout|$tmp/moved.layout|" "$tmp/module.build" > "$tmp/moved.build"
"$ccx" build "$tmp/moved.build" --cache-dir="$tmp/cache" --stats="$tmp/warm" -o "$tmp/moved"
grep -Fxq 'generated 1' "$tmp/cold"
grep -Fxq 'reused 1' "$tmp/warm"
python3 - "$tmp/module" "$tmp/moved" <<'PY'
import struct
import sys
for path, address in zip(sys.argv[1:3], (0x80000000, 0x80001000)):
    data = open(path, "rb").read()
    assert struct.unpack_from("<Q", data, 24) == (address,)
    assert struct.unpack_from("<H", data, 56) == (1,)
PY

python3 tests/virt/rv64_virt.py "$ccx" "$tmp/virt" --compile-only
