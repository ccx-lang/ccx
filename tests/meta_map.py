"""Verify native address maps against the emitted executable and object sections."""

import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile


TARGETS = (
    "aarch64-linux-lp64", "aarch64-macos-lp64", "riscv64-linux-lp64",
    "x86-64-linux-lp64", "x86-64-macos-lp64", "x86-64-windows-llp64",
)
ELF_SECTION = struct.Struct("<IIQQQQIIQQ")
ELF_SYMBOL = struct.Struct("<IBBHQQ")


def elf_sections(image):
    start, = struct.unpack_from("<Q", image, 40)
    width, count, names = struct.unpack_from("<HHH", image, 58)
    sections = [ELF_SECTION.unpack_from(image, start + i * width) for i in range(count)]
    strings = sections[names][4]
    return {image[strings + row[0]:].split(b"\0", 1)[0]: row for row in sections}


def elf_symbol(image, name):
    sections = elf_sections(image)
    table = sections[b".symtab"]
    strings = sections[b".strtab"][4]
    for entry in ELF_SYMBOL.iter_unpack(image[table[4]:table[4] + table[5]]):
        if image[strings + entry[0]:].split(b"\0", 1)[0] == name:
            return entry[4], entry[4] + entry[5]
    raise AssertionError(name)


def mach_commands(image):
    cursor = 32
    commands, = struct.unpack_from("<I", image, 16)
    for _ in range(commands):
        kind, width = struct.unpack_from("<II", image, cursor)
        yield kind, cursor
        cursor += width


def mach_text_section(image):
    for kind, cursor in mach_commands(image):
        if kind == 0x19:
            count, = struct.unpack_from("<I", image, cursor + 64)
            for i in range(count):
                section = cursor + 72 + 80 * i
                if image[section:section + 16].rstrip(b"\0") == b"__text":
                    return section
    raise AssertionError("missing Mach-O text section")


def mach_text(image):
    return struct.unpack_from("<QQI", image, mach_text_section(image) + 32)


def pe_sections(image):
    header, = struct.unpack_from("<I", image, 60)
    assert image[header:header + 4] == b"PE\0\0"
    count, = struct.unpack_from("<H", image, header + 6)
    optional, = struct.unpack_from("<H", image, header + 20)
    assert struct.unpack_from("<H", image, header + 24) == (0x20B,)
    image_base, = struct.unpack_from("<Q", image, header + 48)
    sections = {}
    for i in range(count):
        section = header + 24 + optional + i * 40
        name = image[section:section + 8].rstrip(b"\0")
        size, rva, _, raw = struct.unpack_from("<IIII", image, section + 8)
        sections[name] = rva, size, raw
    return image_base, sections


def text_section(image, space):
    if space == "file":
        return 0, image
    if image.startswith(b"\x7fELF"):
        _, _, _, address, start, size, *_ = elf_sections(image)[b".text"]
        return address if space == "vma" else 0, image[start:start + size]
    if image.startswith(b"\xcf\xfa\xed\xfe"):
        base, size, start = mach_text(image)
        return base if space == "vma" else 0, image[start:start + size]
    if image.startswith(b"MZ"):
        base, sections = pe_sections(image)
        rva, size, start = sections[b".text"]
        return base + rva, image[start:start + size]
    else:
        count, = struct.unpack_from("<H", image, 2)
        optional, = struct.unpack_from("<H", image, 16)
        for i in range(count):
            section = 20 + optional + i * 40
            if image[section:section + 8].rstrip(b"\0") == b".text":
                size, start = struct.unpack_from("<II", image, section + 16)
                return 0, image[start:start + size]
    raise AssertionError("missing text section")


def read_map(contents, image, target, space, source, *, module=None, empty=False):
    lines = contents.splitlines()
    assert lines[0] == "ccx-meta-map 1"
    assert lines[1:4] == [f"sha256 {hashlib.sha256(image).hexdigest()}",
                          f"target {target}", f"address-space {space}"]
    base, text = text_section(image, space)
    assert lines[4] == f"text-base {base}"
    assert lines[5] == "module " + os.fsencode(module if module is not None else source).hex()
    rows = []
    for line in lines[6:]:
        first, end, anchor, symbol, ordinal, path, row, column = line.split()
        assert bytes.fromhex(path) == os.fsencode(source)
        rows.append((int(first), int(end), int(anchor), bytes.fromhex(symbol),
                     int(ordinal), int(row), int(column)))
    assert bool(rows) != empty
    anchors = [r[2] for r in rows]
    assert anchors == sorted(set(anchors))
    end = base
    for first, stop, anchor, symbol, ordinal, row, column in sorted(rows):
        assert end <= first < stop <= base + len(text)
        assert anchor > 0 and symbol and ordinal > 0 and row > 0 and column > 0
        end = stop
    return rows


def reject(compiler, message, *args):
    result = subprocess.run([compiler, *args], capture_output=True, check=False)
    assert result.returncode == 1 and message.encode() in result.stderr, result.stderr


def check_artifacts(compiler, root, source):
    linux_maps = {}
    machines = {"aarch64": "aarch64", "riscv64": "riscv64", "x86_64": "x86-64"}
    for target in TARGETS:
        formats = {"obj": "text", "bin": "file"}
        if "-linux-" in target:
            formats["exe"] = "vma"
        for profile in ("-O0", "-O1"):
            for output_format, space in formats.items():
                binary = root / "program"
                plain = root / "plain"
                sidecar = root / "meta.map"
                cmd = [compiler, f"--target={target}", f"--emit={output_format}", profile, source]
                subprocess.run([*cmd, "-o", plain], check=True)
                subprocess.run([*cmd, f"--meta-map={sidecar}", "-o", binary], check=True)
                image = binary.read_bytes()
                assert image == plain.read_bytes(), (target, profile, output_format)
                rows = read_map(sidecar.read_text(), image, target, space, source)
                if space == "vma":
                    # The linker-generated startup before the first function has no source location.
                    assert all(row[0] >= elf_symbol(image, b"_start")[1] for row in rows)
                    if sys.platform == "linux" and target.startswith(machines.get(platform.machine(), "_") + "-"):
                        subprocess.run([binary], check=True)
                if target == "aarch64-linux-lp64" and space == "vma":
                    linux_maps[profile] = (image, rows)
                    old = sidecar.read_bytes()
                    subprocess.run([*cmd, f"--meta-map={sidecar}", "-o", binary], check=True)
                    assert old == sidecar.read_bytes()
    _, before = linux_maps["-O0"]
    image, after = linux_maps["-O1"]
    start, end = elf_symbol(image, b"calculate")
    inlined = [row for row in after if start <= row[0] < end and row[3].endswith(b".mul7") and row[5] == 5]
    assert inlined and all(row[3:] in {r[3:] for r in before} for row in inlined)
    # The MIR anchors keep lowering order even though a final block moves.
    assert any(a[0] > b[0] for a, b in zip(after, after[1:]))


def main_offset(obj):
    if obj.startswith(b"\xcf\xfa\xed\xfe"):
        symtab, = [start for kind, start in mach_commands(obj) if kind == 2]
        symbols, count, strings, _ = struct.unpack_from("<IIII", obj, symtab + 8)
        for i in range(count):
            start = symbols + i * 16
            name, = struct.unpack_from("<I", obj, start)
            if obj[strings + name:].split(b"\0", 1)[0] == b"_main":
                return struct.unpack_from("<Q", obj, start + 8)[0] - mach_text(obj)[0]
    else:
        symbols, count = struct.unpack_from("<II", obj, 8)
        for i in range(count):
            start = symbols + i * 18
            if obj[start:start + 8].rstrip(b"\0") == b"main":
                return struct.unpack_from("<I", obj, start + 8)[0]
    raise AssertionError("missing main in object")


def linked_placement(image, obj):
    if image.startswith(b"MZ"):
        _, sections = pe_sections(image)
        rva, _, raw = sections[b".text"]
        _, _, pdata = sections[b".pdata"]
        entry, end, unwind = struct.unpack_from("<III", image, pdata)
        assert entry == rva
        xdata, _, raw_unwind = sections[b".xdata"]
        call = image[raw_unwind + unwind - xdata + 1]
        assert image[raw + call] == 0xE8
        main = main_offset(obj)
        assert main > 0
        bias = call + 5 + struct.unpack_from("<i", image, raw + call + 1)[0] - main
        assert bias >= end - rva > 0
        return bias
    if image.startswith(b"\xcf\xfa\xed\xfe"):
        _, _, raw = mach_text(image)
        entry, = [struct.unpack_from("<Q", image, start + 8)[0]
                  for kind, start in mach_commands(image) if kind == 0x80000028]
        main = main_offset(obj)
        assert main > 0
        return entry - raw - main
    base, _ = text_section(image, "vma")
    boot = elf_symbol(obj, b"ccx_boot")[0]
    assert boot > 0
    return elf_symbol(image, b"ccx_boot")[0] - base - boot


def check_linked_maps(compiler, root):
    source = root / "entry.ccx"
    source.write_text("""module tests.entry;
extern "C" int first(void) { return 42; }
int main(void) { return first(); }
""")
    macho = root / "entry-macho.ccx"
    macho.write_text("""module tests.entry;
extern "C" long write(int fd, const char *bytes, unsigned long size);
extern "C" int first(void) { return 42; }
int main(void) { return write(1, "", 0) == 0 ? first() : 1; }
""")
    bare = root / "entry-bare.ccx"
    bare.write_text("""module tests.entry;
extern "C" int first(void) { return 42; }
extern "C" void ccx_boot(void) {}
""")
    layout = root / "memory.layout"
    shutil.copyfile("boards/riscv64-virt.layout", layout)
    distant_layout = root / "shifted.layout"
    distant_layout.write_text(layout.read_text().replace("text 0x80000000;", "text 0x80010000;"))
    target = root / "aarch64-macos-lp64.target"
    target.write_text(Path("targets", target.name).read_text().replace("imports.from libsystem.imports;\n", ""))
    shutil.copyfile("targets/aarch64-linux-lp64.target", root / "aarch64-linux-lp64.target")
    library = root / "custom.imports"
    library.write_text('imports 1;\nmacho "@rpath/fake/library/with/a/long/nondefault/install/name.dylib";\nsymbol write;\n')
    custom = f"--target-file={target}"
    imports = f"--import-library={library}"
    bare_options = ("--runtime=none", "--startup=none", "--entry-symbol=ccx_boot", f"--memory-layout={layout}")
    virt_options = ("--runtime=none", "--startup=rv64.virt", "--entry-symbol=_start", f"--memory-layout={distant_layout}")
    options = [
        ("x86-64-windows-llp64", source, (), (), False),
        ("aarch64-macos-lp64", macho, (), (), sys.platform == "darwin" and platform.machine() == "arm64"),
        ("x86-64-macos-lp64", macho, (), (), sys.platform == "darwin" and platform.machine() == "x86_64"),
        ("aarch64-macos-lp64", macho, (custom,), (imports,), False),
        ("riscv64-none-lp64", bare, (), bare_options, False),
        ("riscv64-none-lp64", bare, (), virt_options, False),
    ]
    map_path, obj, linked, plain = (root / name for name in ("entry.map", "entry.o", "linked", "unmapped"))
    for profile in ("-O0", "-O1"):
        bases = {}
        for name, input_file, target_args, link_args, execute in options:
            command = [compiler, f"--target={name}", *target_args, profile, input_file]
            subprocess.run([*command, "--emit=obj", f"--meta-map={map_path}", "-o", obj], check=True)
            object_bytes = obj.read_bytes()
            original = read_map(map_path.read_text(), object_bytes, name, "text", input_file)
            exe = [*command, "--emit=exe", *link_args]
            subprocess.run([*exe, "-o", plain], check=True)
            subprocess.run([*exe, f"--meta-map={map_path}", "-o", linked], check=True)
            image = linked.read_bytes()
            assert image == plain.read_bytes(), (name, profile, link_args)
            base, _ = text_section(image, "vma")
            bias = linked_placement(image, object_bytes)
            rows = read_map(map_path.read_text(), image, name, "vma", input_file)
            assert rows == [(first + base + bias, end + base + bias, *origin)
                            for first, end, *origin in original], (name, profile, link_args)
            if "--startup=rv64.virt" in link_args:
                assert all(row[1] <= elf_symbol(image, b"_start")[0] for row in rows)
            if execute:
                assert subprocess.run([linked], check=False).returncode == 42
            bases[name, link_args] = base
        assert bases["aarch64-macos-lp64", ()] != bases["aarch64-macos-lp64", (imports,)]
        assert bases["riscv64-none-lp64", bare_options] == 0x80000000
        assert bases["riscv64-none-lp64", virt_options] == 0x80010000

    for protected, target_args, link_args, input_file in (
        (layout, ("--target=riscv64-none-lp64",), bare_options, bare),
        (library, (custom, imports), (), macho),
    ):
        alias = root / f"alias-{protected.name}"
        os.link(protected, alias)
        original = protected.read_bytes()
        rejected = root / "no-image"
        reject(compiler, "output path matches input", *target_args, "--emit=exe", *link_args,
               f"--meta-map={alias}", input_file, "-o", rejected)
        assert not rejected.exists() and protected.read_bytes() == alias.read_bytes() == original


def check_vector(compiler, root):
    source = root / "vector.ccx"
    source.write_text("""module tests.vector;
extern "C" unsigned long long seeded_sum(unsigned long long sum, unsigned long n, const unsigned long long *p) {
    unsigned long i = 0;
    while (i < n) {
        unsigned long long term = *p;
        sum += term;
        p += 1;
        i += 1;
    }
    return sum;
}
""")
    binary, sidecar = root / "vector.o", root / "vector.map"
    target = "aarch64-macos-lp64"
    subprocess.run([compiler, f"--target={target}", "--emit=obj", "-O1", f"--meta-map={sidecar}",
                    source, "-o", binary], check=True)
    image = binary.read_bytes()
    rows = read_map(sidecar.read_text(), image, target, "text", source)
    _, text = text_section(image, "text")
    # Both vector load pairs are emitted by the rules that implement the loop accumulation.
    words = [word for (word,) in struct.iter_unpack("<I", text)]
    loads = [4 * i for i, word in enumerate(words) if word & ~0x3E0 in {0xACC10C02, 0xACC11C06}]
    assert len(loads) >= 2
    fast_return = words.index(0xD65F03C0)
    tail, = [i for i in range(fast_return - 2)
             if words[i:i + 3] == [0xF9400140, 0x9100214A, 0x8B00016B]]

    def require_line(address, line):
        hits = [row for row in rows if row[0] <= address < row[1]]
        assert len(hits) == 1 and hits[0][3] == b"seeded_sum" and hits[0][5] == line, hits
        return hits[0][4]

    for address in loads:
        require_line(address, 6)
    assert require_line(4 * tail, 5) != require_line(4 * (tail + 2), 6)
    padding = [4 * i for i in range(fast_return + 1, len(words)) if words[i] == 0xD503201F]
    assert padding and all(not any(row[0] <= addr < row[1] for row in rows) for addr in padding)


def check_ir_roundtrip(compiler, root):
    source = root / 'keyed "source" ☃.ccx'
    source.write_text("""module maps.roundtrip;
static unsigned mix(unsigned value)
{
    return (value ^ 73U) + 5U;
}

int main(void)
{
    volatile unsigned seed = 1;
    if (0)
        seed = seed * 17U;
    return (int)(mix(seed) + 1U);
}
""")
    direct, from_ir = (root / name for name in ("key-direct", "key-readback"))
    direct_map, ir_map = (root / name for name in ("key-direct.map", "key-readback.map"))
    saved, reprinted = (root / name for name in ("keyed.ir", "keyed-reprinted.ir"))
    for target in TARGETS:
        for profile in ("-O0", "-O1"):
            command = [compiler, f"--target={target}", profile, source]
            subprocess.run([*command, "--emit=obj", f"--meta-map={direct_map}", "-o", direct], check=True)
            image = direct.read_bytes()
            original = read_map(direct_map.read_text(), image, target, "text", source)
            for level in ("origin", "all"):
                subprocess.run([*command, "--emit=ir", f"--ir-meta={level}", "-o", saved], check=True)
                contents = saved.read_bytes()
                if profile == "-O1" and level == "origin":
                    # The removed assignment held ordinal 5. The return must keep ordinal 6.
                    main_keys = set(map(int, re.findall(rb'key: \{ordinal: (\d+), symbol: "main"', contents)))
                    assert 6 in main_keys and 5 not in main_keys, (target, main_keys)
                subprocess.run([compiler, "--input=ir", "-O0", "--emit=ir", f"--ir-meta={level}",
                                saved, "-o", reprinted], check=True)
                assert reprinted.read_bytes() == contents
                subprocess.run([compiler, "--input=ir", profile, "--emit=obj", f"--meta-map={ir_map}",
                                saved, "-o", from_ir], check=True)
                assert from_ir.read_bytes() == image, (target, profile, level)
                assert read_map(ir_map.read_text(), image, target, "text", source, module=saved) == original
            if profile == "-O1":
                entry = elf_symbol(image, b"main")[0] if image.startswith(b"\x7fELF") else main_offset(image)
                assert any(first >= entry and symbol.endswith(b".mix")
                           for first, _, _, symbol, *_ in original), target
        if target == "aarch64-macos-lp64":
            # V1 maps from either input attach to the linked object's V2 address group.
            linked = []
            for obj, obj_map, owner in ((direct, direct_map, source), (from_ir, ir_map, saved)):
                executable, map_path = root / "key-linked", root / "key-linked.map"
                subprocess.run([compiler, "--input=obj", "--emit=exe", f"--target={target}",
                                f"--input-meta-map=1:{obj_map}", f"--meta-map={map_path}",
                                obj, "-o", executable], check=True)
                lines = map_path.read_bytes().splitlines()
                group, address, path = lines[6].split()
                assert group == b"object" and bytes.fromhex(path.decode()) == os.fsencode(owner)
                linked.append((executable.read_bytes(), address, lines[:6] + lines[7:]))
            assert linked[0] == linked[1]
        for fmt, space in (("bin", "file"), ("exe", "vma")):
            subprocess.run([*command, f"--emit={fmt}", f"--meta-map={direct_map}", "-o", direct], check=True)
            subprocess.run([compiler, "--input=ir", profile, f"--emit={fmt}", f"--meta-map={ir_map}",
                            saved, "-o", from_ir], check=True)
            image = direct.read_bytes()
            assert from_ir.read_bytes() == image, (target, fmt)
            assert read_map(ir_map.read_text(), image, target, space, source, module=saved) == \
                read_map(direct_map.read_text(), image, target, space, source)

    # Legacy textual IR has locations but no assigned lexical ordinals.
    legacy = root / "unkeyed.ir"
    legacy.write_text("""ir 1
target riscv64-linux-lp64
!1 = distinct src.construct {kind: "function", loc: "legacy.ccx":11:2}
func @legacy() -> i32 !origin(!1) {
entry:
  ret 42 !origin(!1)
}
""")
    subprocess.run([compiler, "--emit=obj", legacy, "-o", direct], check=True)
    subprocess.run([compiler, "--input=ir", "--emit=obj", f"--meta-map={ir_map}", legacy, "-o", from_ir], check=True)
    image = direct.read_bytes()
    assert image == from_ir.read_bytes()
    read_map(ir_map.read_text(), image, "riscv64-linux-lp64", "text", source, module=legacy, empty=True)
    reject(compiler, "output path matches input", "--input=ir", legacy, f"--meta-map={legacy}", "-o", from_ir)
    keyed = root / "external-origin.ir"
    keyed.write_text(legacy.read_text().replace('loc: "legacy.ccx":11:2}',
                                              'loc: "legacy.ccx":11:2, key: {symbol: "inlined.provider", ordinal: 4097}}'))
    subprocess.run([compiler, "--input=ir", "--emit=obj", f"--meta-map={ir_map}", keyed, "-o", from_ir], check=True)
    assert image == from_ir.read_bytes()
    rows = read_map(ir_map.read_text(), image, "riscv64-linux-lp64", "text", "legacy.ccx", module=keyed)
    assert all(row[3:] == (b"inlined.provider", 4097, 11, 2) for row in rows)
    subprocess.run([compiler, "--input=ir", "--emit=ir", "--ir-meta=code", keyed, "-o", reprinted], check=True)
    assert b"key:" not in reprinted.read_bytes()
    wasm = root / "wasm-map.ir"
    wasm.write_text("ir 1\ntarget wasm32-none\n")
    reject(compiler, "--meta-map requires native compilation", "--input=ir", wasm, f"--meta-map={ir_map}", "-o", from_ir)


def check_unmappable_origins(compiler, root):
    target = "aarch64-macos-lp64"
    source = root / "unmappable.ir"
    direct, mapped = root / "unmappable-before.o", root / "unmappable.o"
    sidecar, linked = root / "unmappable.map", root / "unmappable-linked"
    linked_map = root / "unmappable-linked.map"
    start = "!1 = distinct x.inline_origin {source: !2}\n"
    origin = '!2 = distinct src.construct {kind: "function", loc: "source.ccx":1:1, key: {ordinal: 1, symbol: "main"}}\n'
    for nodes, empty in (
        (start + '!2 = distinct x.inline_origin {source: !1}\n', True),
        ('!1 = distinct x.inline_origin {source: !1}\n', True),
        ('!1 = distinct x.inline_origin {source: uint(2)}\n' + origin, True),
        (start + origin.replace('"source.ccx"', '""'), True),
        (start + origin.replace('"source.ccx"', r'"source\x00.ccx"'), True),
        (start + r'!2 = distinct x.inline_source {loc: "source.ccx":1:1, ordinal: 1, symbol: "bad\x00name"}' + "\n", True),
        (start + '!2 = distinct x.inline_origin {source: !3}\n' + origin.replace('!2', '!3'), False),
    ):
        source.write_text(f"ir 1\ntarget {target}\n{nodes}"
                          "func @main() -> i32 !origin(!1) {\nentry:\n  ret 1 !origin(!1)\n}\n")
        command = [compiler, "--input=ir", "--emit=obj", source]
        subprocess.run([*command, "-o", direct], check=True)
        subprocess.run([*command, f"--meta-map={sidecar}", "-o", mapped], check=True, timeout=5)
        image = mapped.read_bytes()
        assert image == direct.read_bytes()
        read_map(sidecar.read_text(), image, target, "text", "source.ccx", module=source, empty=empty)
        subprocess.run([compiler, "--input=obj", "--emit=exe", f"--target={target}",
                        f"--input-meta-map=1:{sidecar}", f"--meta-map={linked_map}",
                        mapped, "-o", linked], check=True)


def check_terminal_hints(compiler, root):
    source, binary, sidecar = (root / name for name in ("terminal.ir", "terminal.o", "terminal.map"))
    plain, printed = root / "terminal-plain.o", root / "terminal-printed.ir"
    cases = (
        # The output orders are for a normal zero test and for a fused flag test.
        ("default", "", "", "", (True, False)),
        ("false weight", " !hint.prob(0:18446744073709551615)", "", "", (False, False)),
        ("true weight", " !hint.prob(18446744073709551615:1)", " !hint.cold(true)", "", (True, True)),
        ("true cold", "", " !hint.cold(true)", "", (False, False)),
        ("false cold", "", "", " !hint.cold(true)", (True, True)),
        ("tie", " !hint.prob(1:1)", "", "", (True, False)),
        ("both cold", "", " !hint.cold(true)", " !hint.cold(true)", (True, False)),
        ("block weight", "", " !hint.prob(0:4)", "", (True, False)),
        ("relocation", " !hint.prob(19:1)", "", "", (False, False)),
        ("reversed order", " !hint.prob(1:19)", "", "", (False, False)),
    )
    for target in TARGETS:
        fused = target.startswith("aarch64-")
        for name, weight, yes, no, (plain_true_first, flags_true_first) in cases:
            reversed_order = name == "reversed order"
            if reversed_order and not fused:
                continue
            true_tail = f"yes{yes}:\n  ret 41 !origin(!4)\n"
            false_tail = f"no{no}:\n  ret 17 !origin(!3)\n"
            flags_blocks = true_tail + false_tail if reversed_order else false_tail + true_tail
            contents = f"""ir 1
target {target}
!1 = distinct src.construct {{kind: "return", loc: "terminal.ccx":10:1, key: {{ordinal: 2, symbol: "choose"}}}}
!2 = distinct src.construct {{kind: "return", loc: "terminal.ccx":20:1, key: {{ordinal: 3, symbol: "choose"}}}}
!3 = distinct src.construct {{kind: "return", loc: "terminal.ccx":30:1, key: {{ordinal: 2, symbol: "flags"}}}}
!4 = distinct src.construct {{kind: "return", loc: "terminal.ccx":40:1, key: {{ordinal: 3, symbol: "flags"}}}}
func @choose(%out: ptr, %flag: i32, %a: i32, %b: i32) -> i32 {{
entry:
  cbr i32 %flag, yes(%b, %a), no{weight}
no{no}:
  store volatile i32 %out, %a, align 4
  ret %b !origin(!1)
yes(%first: i32, %second: i32){yes}:
  store volatile i32 %out, %first, align 4
  ret %second !origin(!2)
}}
func @flags(%flag: i32) -> i32 {{
entry:
  %take = cmp lt.s i32 %flag, 0
  cbr i32 %take, yes, no{weight}
{flags_blocks}}}
"""
            if name == "relocation":
                contents = contents.replace("func @choose", "extern @observe() -> void;\nfunc @choose")
                for value in ("%second", "41"):
                    contents = contents.replace(f"  ret {value}", f"  call void @observe()\n  ret {value}")
            source.write_text(contents)
            command = [compiler, "--input=ir", "--emit=obj", source]
            subprocess.run([*command, "-O0", "-o", plain], check=True)
            if name == "default":
                unoptimized = plain.read_bytes()
            if name != "relocation" and not reversed_order:
                assert plain.read_bytes() == unoptimized, (target, name)
            subprocess.run([*command, "-O1", f"--meta-map={sidecar}", "-o", binary], check=True)
            image = binary.read_bytes()
            rows = read_map(sidecar.read_text(), image, target, "text", "terminal.ccx", module=source)
            first = {line: min(row[0] for row in rows if row[5] == line) for line in (10, 20, 30, 40)}
            assert (first[20] < first[10]) == plain_true_first, (target, name, first)
            assert (first[40] < first[30]) == (flags_true_first if fused else plain_true_first), (target, name, first)
            if name == "default":
                default_image = image
            if name in ("true weight", "false weight"):
                subprocess.run([*command, "-O1", "-o", plain], check=True)
                assert plain.read_bytes() == image
                for level in ("code", "origin", "all", "none"):
                    subprocess.run([compiler, "--input=ir", "--emit=ir", "-O1", f"--ir-meta={level}",
                                    source, "-o", printed], check=True)
                    subprocess.run([compiler, "--input=ir", "--emit=obj", "-O1", printed, "-o", plain], check=True)
                    assert plain.read_bytes() == (default_image if level == "none" else image), (target, level)


def check_hinted_short_branch_limits(compiler, root):
    source, plain, hinted = (root / name for name in ("terminal-range.ir", "range-before", "range-after"))
    call = "  icall void %callback(byval(4096, 8) %data)\n"
    for hot, copies in ((True, 72), (True, 320), (False, 320)):
        cold_body = "" if hot else call * copies
        hot_body = call * copies if hot else ""
        text = f"""ir 1
target aarch64-macos-lp64
func @check(%flag: i32, %callback: ptr, %data: ptr) -> i32 {{
entry:
  %test = cmp lt.s i32 %flag, 0
  cbr i32 %test, yes, no
no:
{cold_body}  ret 17
yes:
{hot_body}  ret 41
}}
"""
        source.write_text(text)
        command = [compiler, "--input=ir", "-O1", "--emit=bin", source, "-o"]
        subprocess.run([*command, plain], check=True)
        source.write_text(text.replace("yes, no", "yes, no !hint.prob(25:1)"))
        subprocess.run([*command, hinted], check=True)
        # A large cold span already needed relaxation. A large hot span only
        # exceeds B.cond's range when the proposed layout puts it before no.
        assert (plain.read_bytes() == hinted.read_bytes()) == (copies == 320), (hot, copies)


def check_cold_diamond(compiler, root):
    source, output, sidecar = (root / name for name in ("diamond.ir", "diamond", "diamond.map"))
    origins = "".join(
        f'!{i} = distinct src.construct {{kind: "statement", loc: "diamond.ccx":{10 * i}:1, '
        f'key: {{ordinal: {i}, symbol: "choose"}}}}\n' for i in range(1, 7)
    )
    for target in ("aarch64-linux-lp64", "aarch64-macos-lp64", "x86-64-linux-lp64"):
        text = f"""ir 1
target {target}
{origins}func @choose(%skip: i32, %flag: i32) -> i32 {{
entry:
  %take_bypass = cmp ne i32 %skip, 0
  cbr i32 %take_bypass, bypass, select !origin(!1)
select:
  %negative = cmp lt.s i32 %flag, 0
  cbr i32 %negative, hot, cold !origin(!2)
cold:
  %x = add.wrap.i32 %flag, 17 !origin(!3)
  br join(%x, %flag) !origin(!3)
hot:
  %y = sub.wrap.i32 %flag, 41 !origin(!4)
  br join(%flag, %y)
join(%first: i32, %second: i32):
  %delta = sub.wrap.i32 %first, %second !origin(!5)
  ret %delta !origin(!5)
bypass:
  ret 23 !origin(!6)
}}
func @main() -> i32 {{
entry:
  %a = call i32 @choose(0, -6)
  %b = call i32 @choose(0, 9)
  %c = call i32 @choose(1, -7)
  %twice_hot = add.wrap.i32 %a, %a
  %sum = add.wrap.i32 %twice_hot, %b
  %result = add.wrap.i32 %sum, %c
  ret %result
}}
"""
        native = platform.machine() in ("arm64", "aarch64") and (
            (sys.platform == "darwin" and target == "aarch64-macos-lp64")
            or (sys.platform == "linux" and target == "aarch64-linux-lp64")
        )
        cases = (
            ("probability", text, "hot, cold !hint.prob(19:1) !origin(!2)", True),
            ("cold block", text, "hot, cold !origin(!2)", True),
            ("near preferred", text, "hot, cold !hint.prob(1:19) !origin(!2)", False),
            ("extra predecessor", text.replace("%take_bypass, bypass, select", "%take_bypass, cold, select"),
             "hot, cold !hint.prob(19:1) !origin(!2)", False),
            ("symbol relocation",
             text.replace("func @choose", "extern @observe() -> void;\nfunc @choose").replace(
                 "bypass:\n", "bypass:\n  call void @observe()\n"),
             "hot, cold !hint.prob(19:1) !origin(!2)", False),
        )
        for name, original, conditional, eligible in cases:
            hinted = original.replace("hot, cold !origin(!2)", conditional)
            if name == "cold block":
                hinted = hinted.replace("cold:\n", "cold !hint.cold(true):\n")
            for opt in ("-O0", "-O1"):
                command = [compiler, "--input=ir", "--emit=obj", opt, source, "-o", output]
                source.write_text(original)
                subprocess.run(command, check=True)
                baseline = output.read_bytes()
                source.write_text(hinted)
                subprocess.run([*command, f"--meta-map={sidecar}"], check=True)
                image = output.read_bytes()
                moved = eligible and opt == "-O1" and target.startswith("aarch64-")
                assert len(image) == len(baseline)
                assert (image != baseline) == moved, (target, name, opt)
                if moved:
                    rows = read_map(sidecar.read_text(), image, target, "text", "diamond.ccx", module=source)
                    first = {line: min(row[0] for row in rows if row[5] == line) for line in (20, 30, 40, 50, 60)}
                    assert first[20] < first[40] < first[50] < first[60] < first[30], (target, name, first)
                    _, code = text_section(image, "text")
                    branch, = struct.unpack_from("<I", code, first[20])
                    assert branch & 0xff000010 == 0x54000000
                    assert first[20] + ((branch >> 5) & 0x7ffff) * 4 == first[30]
                    after_branch = first[20] + 4
                    assert after_branch == first[40]
                    subprocess.run(command, check=True)
                    assert output.read_bytes() == image
                if native and name != "symbol relocation":
                    subprocess.run([compiler, "--input=ir", "--emit=exe", opt, source, "-o", output], check=True)
                    expected = 116 if name == "extra predecessor" else 122
                    assert subprocess.run([output], check=False).returncode == expected, (target, name, opt)

    # The conditional must reach the new cold arm. The cold arm's ordinary
    # jump must also reach backward to join under a custom short-jump rule.
    target_file = root / "short-jump.target"
    rules = Path("targets/aarch64-linux-lp64.target").read_text()
    short_jump = rules.replace("b 0x14000000 (s 28 2) { 0 26", "b 0x14000000 (s 7 2) { 0 5")
    assert short_jump != rules
    target_file.write_text(short_jump)
    for target, copies, options in (
        ("aarch64-macos-lp64", 320, []),
        ("aarch64-linux-lp64", 1, [f"--target-file={target_file}"]),
    ):
        original = text.replace("x86-64-linux-lp64", target).replace(
            "%skip: i32, %flag: i32", "%skip: i32, %flag: i32, %callback: ptr, %data: ptr")
        original = original.split("func @main", 1)[0].replace(
            "bypass:\n", "bypass:\n" + "  icall void %callback(byval(4096, 8) %data)\n" * copies)
        command = [compiler, "--input=ir", "--emit=bin", "-O1", *options, source, "-o", output]
        source.write_text(original)
        subprocess.run(command, check=True)
        baseline = output.read_bytes()
        source.write_text(original.replace("hot, cold !origin", "hot, cold !hint.prob(19:1) !origin"))
        subprocess.run(command, check=True)
        assert output.read_bytes() == baseline, target


def check_terminal_suffix_hints(compiler, root):
    source, output, sidecar = (root / name for name in ("suffix.ir", "suffix", "suffix.map"))
    for target in ("aarch64-linux-lp64", "aarch64-macos-lp64", "x86-64-linux-lp64"):
        for entry_target, expected_exit in (("bypass", 81), ("no", 75)):
            contents = f"""ir 1
target {target}
!1 = distinct src.construct {{kind: "return", loc: "suffix.ccx":10:1, key: {{ordinal: 2, symbol: "choose"}}}}
!2 = distinct src.construct {{kind: "return", loc: "suffix.ccx":20:1, key: {{ordinal: 3, symbol: "choose"}}}}
func @choose(%skip: i32, %value: i32) -> i32 {{
entry:
  cbr i32 %skip, {entry_target}, select
bypass:
  ret 23
select:
  %negative = cmp lt.s i32 %value, 0
  cbr i32 %negative, yes, no
no:
  ret 17 !origin(!1)
yes:
  ret 41 !origin(!2)
}}
func @main() -> i32 {{
entry:
  %a = call i32 @choose(0, -6)
  %b = call i32 @choose(0, 9)
  %c = call i32 @choose(1, -7)
  %sum = add.wrap.i32 %a, %b
  %result = add.wrap.i32 %sum, %c
  ret %result
}}
"""
            hinted = contents.replace("yes, no\n", "yes, no !hint.prob(19:1)\n")
            native = platform.machine() in ("arm64", "aarch64") and (
                (sys.platform == "darwin" and "-macos-" in target) or
                (sys.platform == "linux" and target == "aarch64-linux-lp64")
            )
            for mode in ("-O0", "-O1"):
                command = [compiler, "--input=ir", mode, "--emit=exe", source, "-o", output]
                source.write_text(contents)
                subprocess.run(command, check=True)
                baseline = output.read_bytes()
                source.write_text(hinted)
                subprocess.run([*command, f"--meta-map={sidecar}"], check=True)
                image = output.read_bytes()
                moved = mode == "-O1" and target.startswith("aarch64-") and entry_target == "bypass"
                assert (image != baseline) == moved, (target, entry_target, mode)
                rows = read_map(sidecar.read_text(), image, target, "vma", "suffix.ccx", module=source)
                before, after = (min(row[0] for row in rows if row[5] == line) for line in (10, 20))
                assert (after < before) == moved, (target, entry_target, mode, before, after)
                if native:
                    result = subprocess.run([output], check=False).returncode
                    assert result == expected_exit, (target, entry_target, mode, result, expected_exit)


def loop_hint_source(target):
    source = f"""ir 1
target {target}
global @counter data 8, 8 = {{0}};
!1 = distinct src.construct {{kind: "loop", loc: "loop.ccx":10:1, key: {{ordinal: 1, symbol: "walk"}}}}
!2 = distinct src.construct {{kind: "loop", loc: "loop.ccx":20:1, key: {{ordinal: 1, symbol: "calling"}}}}
"""
    for function, origin, body in (
        ("walk", 1, "  store volatile i64 %out, %left, align 8\n"),
        ("calling", 2, "  call void @observe(%out, %left)\n"),
    ):
        source += f"""func @{function}(%out: ptr, %n: i64) -> i64 {{
entry:
  br head(%n)
head(%left: i64):
  %again = cmp ne i64 %left, 0 !origin(!{origin})
  cbr i32 %again, body, exit !origin(!{origin})
body:
{body}  %remaining = sub.wrap.i64 %left, 1
  br head(%remaining)
exit:
  %last = load volatile i64 %out, align 8
  ret %last
}}
"""
    return source + """func @observe(%out: ptr, %n: i64) -> void {
entry:
  %next = add.wrap.i64 %n, 5
  store volatile i64 %out, %next, align 8
  ret
}

func @main(%argc: i32, %argv: ptr) -> i32 {
entry:
  %out = addr @counter
  %n = sext i64 %argc
  %a = call i64 @walk(%out, %n)
  %b = call i64 @calling(%out, %n)
  %total = add.wrap.i64 %a, %b
  %ok = cmp eq i64 %total, 7
  cbr i32 %ok, yes, no
yes:
  ret 0
no:
  ret 1
}
"""


def check_loop_alignment(compiler, root):
    source, exe, sidecar, plain, printed = (root / name for name in (
        "alignment.ir", "alignment", "alignment.map", "alignment-plain", "alignment-printed.ir"))
    nop = bytes.fromhex("1f2003d5")
    for target in ("aarch64-linux-lp64", "aarch64-macos-lp64", "x86-64-linux-lp64"):
        original = loop_hint_source(target)
        hinted = original.replace("head(%left: i64):", "head(%left: i64) !hint.align(true):")
        command = [compiler, "--input=ir", source]
        reference = {}
        for contents in (original, hinted):
            source.write_text(contents)
            for mode in ("-O0", "-O1"):
                for fmt in ("obj", "exe"):
                    subprocess.run([*command, mode, f"--emit={fmt}", f"--meta-map={sidecar}", "-o", exe],
                                   check=True)
                    image = exe.read_bytes()
                    space = "text" if fmt == "obj" else "vma"
                    rows = read_map(sidecar.read_text(), image, target, space, "loop.ccx", module=source)
                    if contents == original:
                        reference[mode, fmt] = (image, rows)
                        continue
                    before, old_rows = reference[mode, fmt]
                    if mode == "-O0" or fmt == "obj" or not target.startswith("aarch64-"):
                        assert (image, rows) == (before, old_rows), (target, mode, fmt)
                        continue
                    base, text = text_section(image, "vma")
                    _, old_text = text_section(before, "vma")
                    original_heads = [min(row[0] for row in old_rows if row[5] == line) for line in (10, 20)]
                    heads = [min(row[0] for row in rows if row[5] == line) for line in (10, 20)]
                    assert any(head % 16 for head in original_heads), (target, original_heads)
                    assert all(head % 16 == 0 for head in heads), (target, heads)
                    assert len(text) > len(old_text) and text.count(nop) > old_text.count(nop)
                    if "-linux-" in target:
                        assert elf_sections(image)[b".text"][8] == 16
                    else:
                        power, = struct.unpack_from("<I", image, mach_text_section(image) + 52)
                        assert power == 4
                    assert [row[2:] for row in rows] == [row[2:] for row in old_rows]
                    for row, old in zip(rows, old_rows):
                        assert row[1] - row[0] == old[1] - old[0]
                        span = text[row[0] - base:row[1] - base]
                        assert span == old_text[old[0] - base:old[1] - base]
                        assert nop not in span
                    subprocess.run([*command, "-O1", "--emit=exe", "-o", plain], check=True)
                    assert plain.read_bytes() == image
                    if platform.machine() in ("arm64", "aarch64") and (
                        (sys.platform == "darwin" and "-macos-" in target) or
                        (sys.platform == "linux" and "-linux-" in target)
                    ):
                        subprocess.run([exe], check=True)
                    for level in ("code", "origin", "all", "none"):
                        subprocess.run([*command, "-O1", "--emit=ir", f"--ir-meta={level}", "-o", printed], check=True)
                        assert ("!hint.align(true)" in printed.read_text()) == (level != "none")
                        subprocess.run([compiler, "--input=ir", "-O1", "--emit=exe", printed, "-o", plain], check=True)
                        assert plain.read_bytes() == (before if level == "none" else image), (target, level)


def check_loop_alignment_capacity(compiler, root):
    source, exe = root / "alignment-capacity.ir", root / "alignment-capacity"
    call = "  icall void %callback(byval(4096, 8) %data)\n"
    store = "  store volatile i64 %p, %value, align 8\n"
    limit = 8 * 1024 * 1024
    for target in ("aarch64-linux-lp64", "aarch64-macos-lp64"):
        program = loop_hint_source(target)

        def emit(calls, stores, *, hint=False):
            ir = program
            if hint:
                ir = ir.replace("head(%left: i64):", "head(%left: i64) !hint.align(true):")
            for i in range(6):
                ir += (f"func @fill{i}(%callback: ptr, %data: ptr) -> void {{\nentry:\n"
                       + call * (calls // 6 + (i < calls % 6)) + "  ret\n}\n")
            ir += "func @tail(%p: ptr, %value: i64) -> void {\nentry:\n" + store * stores + "  ret\n}\n"
            source.write_text(ir)
            subprocess.run([compiler, "--input=ir", "-O1", "--emit=exe", source, "-o", exe], check=True)
            image = exe.read_bytes()
            return image, len(text_section(image, "vma")[1])

        first_batch = 1800
        _, base_size = emit(first_batch, 1)
        _, next_size = emit(first_batch + 6, 1)
        call_width = (next_size - base_size) // 6
        calls = first_batch + (limit - base_size) // call_width
        remaining = limit - base_size - (calls - first_batch) * call_width
        assert remaining % 4 == 0
        plain, size = emit(calls, 1 + remaining // 4)
        assert size == limit, (target, size)
        hinted, _ = emit(calls, 1 + remaining // 4, hint=True)
        assert hinted == plain, target


def check_loop_alignment_addend(compiler, root):
    source, exe = root / "alignment-addend.ir", root / "alignment-addend"
    original = loop_hint_source("aarch64-linux-lp64")
    cmd = [compiler, "--input=ir", "-O1", "--emit=exe", source, "-o", exe]
    source.write_text(original)
    subprocess.run(cmd, check=True)
    _, _, _, _, text_start, text_size, *_ = elf_sections(exe.read_bytes())[b".text"]
    # Place the end of read-only bytes at 60 KiB. Even a single NOP moves
    # writable data to the next file page while eliminating a 64 KiB VMA gap.
    padding = 60 * 1024 - text_start - text_size
    original = original.replace("!1 =", f"""global @pad rodata {padding}, 1;
global @pointer data 8, 8;
reloc @pointer, 0, @counter, -150000;
!1 =""", 1)
    source.write_text(original)
    subprocess.run(cmd, check=True)
    plain = exe.read_bytes()
    assert elf_sections(plain)[b".data"][3] == 0x2f000
    source.write_text(original.replace("head(%left: i64):", "head(%left: i64) !hint.align(true):"))
    subprocess.run(cmd, check=True)
    assert exe.read_bytes() == plain


def check_invalid(compiler, root, source):
    binary, sidecar = root / "invalid.o", root / "invalid.map"
    args = [source, "-o", binary]
    option = f"--meta-map={sidecar}"
    reject(compiler, "unsupported or duplicate argument", "--meta-map=", *args)
    reject(compiler, "unsupported or duplicate argument", option, option, *args)
    reject(compiler, "native compilation without coverage", "--emit=ir", option, *args)
    reject(compiler, "native compilation without coverage", "--emit=exe",
           f"--coverage-map={root / 'coverage'}", option, *args)
    reject(compiler, "--meta-map requires native compilation", "--target=wasm32-none",
           "--emit=obj", option, *args)
    reject(compiler, "meta map path matches primary output", f"--meta-map={binary}", *args)
    reject(compiler, "output path matches input", f"--meta-map={source}", *args)

    other = root / "via-symlink"
    other.symlink_to(root, target_is_directory=True)
    original = source.read_bytes()
    reject(compiler, "output path matches input", f"--meta-map={other / source.name}", *args)
    assert source.read_bytes() == original
    reject(compiler, "meta map path matches primary output", f"--meta-map={other / binary.name}", *args)
    assert not binary.exists() and not sidecar.exists()
    hard_link = root / "hard-linked-source"
    os.link(source, hard_link)
    reject(compiler, "output path matches input", f"--meta-map={hard_link}", *args)
    assert source.read_bytes() == hard_link.read_bytes() == original

    target_root = root / "targets"
    target_root.mkdir()
    for file in ("aarch64-linux-lp64.target", "aarch64-linux-lp64.target.reloc",
                 "aarch64-macos-lp64.target", "libsystem.imports"):
        destination = target_root / file
        shutil.copyfile(Path("targets", file), destination)
        assert destination.stat().st_size
    linux = target_root / "aarch64-linux-lp64.target"
    macos = target_root / "aarch64-macos-lp64.target"
    for target, dependency in ((linux, linux), (linux, linux.with_suffix(".target.reloc")),
                               (macos, linux), (macos, target_root / "libsystem.imports")):
        original = dependency.read_bytes()
        reject(compiler, "output path matches input", f"--target-file={target}",
               f"--meta-map={other / 'targets' / dependency.name}", *args)
        assert dependency.read_bytes() == original and not binary.exists()

    probe = root / "case-test"
    probe.touch()
    if probe.with_name("CASE-TEST").exists():
        reject(compiler, "meta map path matches primary output", f"--meta-map={binary.with_name('INVALID.O')}", *args)
        assert binary.read_bytes().startswith(b"\x7fELF")


def check_inherited_rules(compiler, root, source):
    legacy = root / "legacy"
    legacy.mkdir()
    for profile in ("aarch64-linux-lp64", "x86-64-linux-lp64"):
        name = f"{profile}.target"
        lines = (Path("targets") / name).read_bytes().splitlines(keepends=True)
        (legacy / name).write_bytes(b"".join(line for line in lines if not line.startswith(b"syscall SYS_HOST_")))
    for name in ("libsystem.imports", "kernel32.imports"):
        shutil.copyfile(Path("targets") / name, legacy / name)
    for profile in ("aarch64-macos-lp64", "x86-64-macos-lp64", "x86-64-windows-llp64"):
        name = f"{profile}.target"
        shutil.copyfile(Path("targets") / name, legacy / name)
        old_target = f"--target-file={legacy / name}"
        new_target = f"--target-file=targets/{name}"
        old, new = root / f"{profile}-old.o", root / f"{profile}-new.o"
        subprocess.run([compiler, old_target, "--emit=obj", source, "-o", old], check=True)
        subprocess.run([compiler, new_target, "--emit=obj", source, "-o", new], check=True)
        assert old.read_bytes() == new.read_bytes(), profile
        for target, obj in ((old_target, new), (new_target, old)):
            subprocess.run([compiler, target, "--emit=exe", obj, "-o", root / "relinked"], check=True)


def main(compiler):
    with tempfile.TemporaryDirectory(prefix="ccx-meta-map-") as temporary:
        root = Path(temporary)
        source = root / 'source "quoted"\t☃.ccx'
        source.write_text("""module tests.probe;

static int mul7(int value)
{
    return (value * 7) ^ 11;
}

extern "C" int calculate(int n)
{
    int sum = 1;
    while (n > 0) {
        sum = (sum + mul7(n)) ^ n;
        --n;
    }
    return sum;
}

int main(int argc, char **argv)
{
    return (calculate(argc) == 12 && argv != nullptr) ? 0 : 1;
}
""")
        check_artifacts(compiler, root, source)
        check_linked_maps(compiler, root)
        check_ir_roundtrip(compiler, root)
        check_unmappable_origins(compiler, root)
        check_terminal_hints(compiler, root)
        check_hinted_short_branch_limits(compiler, root)
        check_terminal_suffix_hints(compiler, root)
        check_cold_diamond(compiler, root)
        check_loop_alignment(compiler, root)
        check_loop_alignment_capacity(compiler, root)
        check_loop_alignment_addend(compiler, root)
        check_vector(compiler, root)
        check_invalid(compiler, root, source)
        check_inherited_rules(compiler, root, source)
        source.write_text("module tests.empty;\n")
        binary, sidecar = root / "empty.o", root / "empty.map"
        subprocess.run([compiler, f"--meta-map={sidecar}", source, "-o", binary], check=True)
        read_map(sidecar.read_text(), binary.read_bytes(), "riscv64-linux-lp64", "text", source, empty=True)


if __name__ == "__main__":
    main(sys.argv[1])
