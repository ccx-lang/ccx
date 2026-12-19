"""Check relocated source sidecars for already-compiled native objects."""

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

from build_meta_map import main_address
from meta_map import ELF_SECTION, TARGETS, elf_sections, elf_symbol, main_offset, reject, text_section


def check_grouped_map(contents, image, target, groups):
    base, text = text_section(image, "vma")
    lines = contents.splitlines()
    assert lines[:6] == [b"ccx-meta-map 2", b"sha256 " + hashlib.sha256(image).hexdigest().encode(),
                        f"target {target}".encode(), b"address-space vma",
                        f"text-base {base}".encode(), b"link"]
    cursor = 6
    for address, source, original in groups:
        assert lines[cursor] == f"object {address} {os.fsencode(source).hex()}".encode()
        rows = original.splitlines()[6:]
        assert rows and lines[cursor + 1:cursor + 1 + len(rows)] == rows
        for row in rows:
            first, last = map(int, row.split()[:2])
            assert base <= address + first < address + last <= base + len(text)
        cursor += 1 + len(rows)
    assert cursor == len(lines)


def write_external(clang, root, target, obj):
    if not clang:
        return False
    settings = {
        "aarch64-linux-lp64": ("aarch64-linux-gnu", ".text\n.p2align 6\nret\n"),
        "aarch64-macos-lp64": ("arm64-apple-macos11", ".text\nret\n"
                              ".section __TEXT,__extra,regular,pure_instructions\nret\n"),
        "x86-64-windows-llp64": ("x86_64-pc-windows-msvc", '.section .text$extra,"xr"\nretq\n'),
    }
    if target not in settings:
        return False
    triple, asm = settings[target]
    source = root / "extra.s"
    source.write_text(asm)
    subprocess.run([clang, f"--target={triple}", "-c", source, "-o", obj], check=True)
    return True


def check_errors(compiler, root, link, provider_object, maps, executable, sidecar, external):
    bad = root / "bad.map"
    valid = maps[0].read_bytes()
    lines = valid.splitlines()
    first = lines[6].split()
    changed = first.copy()
    changed[1] = b"999999999"
    changed_anchor = first.copy()
    changed_anchor[2] = b"999999"
    changed_hex = first.copy()
    changed_hex[3] = b"gg"
    replacements = (
        (1, b"sha256 " + b"0" * 64, "SHA-256 does not match"),
        (2, b"target x86-64-linux-lp64", "invalid object meta map header"),
        (3, b"address-space vma", "invalid object meta map header"),
        (4, b"text-base 1", "invalid object meta map header"),
        (6, b" ".join(changed), "invalid decimal field"),
        (6, b" ".join(changed_hex), "invalid hexadecimal field"),
    )
    executable.unlink()
    sidecar.unlink()
    flags = (f"--meta-map={sidecar}", "-o", executable)

    def denied(diagnostic, *switches):
        reject(compiler, diagnostic, *link, *flags, *switches)
        assert not executable.exists() and not sidecar.exists()

    for number, replacement, diagnostic in replacements:
        bad.write_bytes(b"\n".join([*lines[:number], replacement, *lines[number + 1:]]) + b"\n")
        denied(diagnostic, f"--input-meta-map=1:{bad}")
    bad.write_bytes(valid + b" ".join(changed_anchor) + b"\n")
    denied("overlapping text range", f"--input-meta-map=1:{bad}")
    bad.write_bytes(valid.rstrip(b"\n"))
    denied("missing object meta map field", f"--input-meta-map=1:{bad}")
    denied("SHA-256 does not match", f"--input-meta-map=3:{maps[0]}")
    if external:
        denied("requires a supported single text section", f"--input-meta-map=2:{maps[0]}")
    denied("duplicate meta map for object input", f"--input-meta-map=1:{maps[0]}", f"--input-meta-map=1:{maps[0]}")
    denied("input number has no object", f"--input-meta-map=4:{maps[0]}")
    denied("one-based input number", f"--input-meta-map=0:{maps[0]}")
    denied("requires --input-meta-map")
    reject(compiler, "requires native object linking", *link, "-o", executable, f"--input-meta-map=1:{maps[0]}")
    assert not executable.exists()
    os.link(maps[0], executable)
    reject(compiler, "output path matches input", *link, *flags, f"--input-meta-map=1:{maps[0]}")
    assert executable.read_bytes() == valid and not sidecar.exists()
    executable.unlink()
    sidecar.symlink_to(maps[0])
    reject(compiler, "output path matches input", *link, *flags, f"--input-meta-map=1:{maps[0]}")
    assert sidecar.read_bytes() == valid and not executable.exists()
    sidecar.unlink()
    original_object = provider_object.read_bytes()
    directory_alias = root / "same-directory"
    directory_alias.symlink_to(root, target_is_directory=True)
    reject(compiler, "output path matches input", *link, f"--meta-map={sidecar}",
           f"--input-meta-map=1:{maps[0]}", "-o", directory_alias / provider_object.name)
    assert provider_object.read_bytes() == original_object and not sidecar.exists()


def with_elf_text_alignment(image, alignment):
    edited = bytearray(image)
    table, = struct.unpack_from("<Q", image, 40)
    header = table + ELF_SECTION.size
    assert ELF_SECTION.unpack_from(image, header) == elf_sections(image)[b".text"]
    struct.pack_into("<Q", edited, header + 48, alignment)
    return bytes(edited)


def check_elf_text_alignment(compiler, root, target, options, entry, provider, provider_map, external):
    alignment = 64
    original, aligned, data = (root / name for name in ("unaligned", "aligned", "data.o"))
    flagged, plain = root / "aligned.o", root / "nomap-aligned"
    source_map, linked_map = root / "aligned-source.map", root / "aligned-linked.map"
    cmd = [compiler, f"--target={target}", "--input=obj", "--emit=exe", *options]
    # Put a full function with a reference to the provider before its aligned input section.
    prefix = [entry, external] if external is not None else [entry]
    subprocess.run([*cmd, *prefix, provider, "-o", original], check=True)
    old_provider, _ = elf_symbol(original.read_bytes(), b"provider")
    if old_provider % alignment == 0:
        padding, padding_object = root / "prefix.ir", root / "prefix.o"
        padding.write_text(f"ir 1\ntarget {target}\nfunc @sentinel() -> void {{ entry: ret }}\n")
        subprocess.run([compiler, "--emit=obj", padding, "-o", padding_object], check=True)
        prefix.append(padding_object)
        subprocess.run([*cmd, *prefix, provider, "-o", original], check=True)
        old_provider, _ = elf_symbol(original.read_bytes(), b"provider")
    assert old_provider % alignment, (target, old_provider)
    provider_bytes = provider.read_bytes()
    unaligned_image = original.read_bytes()
    for legacy in (0, 1):
        flagged.write_bytes(with_elf_text_alignment(provider_bytes, legacy))
        subprocess.run([*cmd, *prefix, flagged, "-o", plain], check=True)
        assert plain.read_bytes() == unaligned_image
    object_bytes = with_elf_text_alignment(provider_bytes, alignment)
    flagged.write_bytes(object_bytes)
    rows = provider_map.read_bytes().splitlines(keepends=True)
    rows[1] = f"sha256 {hashlib.sha256(object_bytes).hexdigest()}\n".encode()
    source_map.write_bytes(b"".join(rows))
    subprocess.run([*cmd, *prefix, flagged, "-o", plain], check=True)
    subprocess.run([*cmd, *prefix, flagged, f"--input-meta-map={len(prefix) + 1}:{source_map}",
                    f"--meta-map={linked_map}", "-o", aligned], check=True)
    image = aligned.read_bytes()
    assert image == plain.read_bytes()
    provider_address, _ = elf_symbol(image, b"provider")
    section = elf_sections(image)[b".text"]
    assert section[3] % alignment == 0 and section[8] == alignment
    expected = (old_provider + alignment - 1) & -alignment
    assert provider_address == expected
    base, text = text_section(image, "vma")
    _, object_text = text_section(object_bytes, "text")
    assert text[old_provider - base:expected - base] == bytes(expected - old_provider)
    assert text[expected - base:expected - base + len(object_text)] == object_text
    owner = os.fsdecode(bytes.fromhex(rows[5].split()[1].decode()))
    check_grouped_map(linked_map.read_bytes(), image, target, [(provider_address, owner, source_map.read_bytes())])

    arch = target.split("-linux-")[0]
    host = {"aarch64": "aarch64", "x86_64": "x86-64", "riscv64": "riscv64"}
    if sys.platform == "linux" and "-linux-" in target:
        runner = () if host.get(platform.machine()) == arch else {
            "aarch64": (os.getenv("QEMU_AARCH64") or shutil.which("qemu-aarch64"),),
            "x86-64": (os.getenv("QEMU_X86_64") or shutil.which("qemu-x86_64"),),
            "riscv64": (os.getenv("QEMU_RISCV64") or shutil.which("qemu-riscv64"),),
        }[arch]
        if all(runner):
            assert subprocess.run([*runner, aligned], check=False).returncode == 42

    empty = root / "empty-section.ccx"
    empty.write_text("module empty;\n")
    subprocess.run([compiler, f"--target={target}", "--emit=obj", empty, "-o", data], check=True)
    empty_bytes = data.read_bytes()
    subprocess.run([*cmd, *prefix, data, flagged, "-o", original], check=True)
    data.write_bytes(with_elf_text_alignment(empty_bytes, alignment))
    subprocess.run([*cmd, *prefix, data, flagged, "-o", plain], check=True)
    assert original.read_bytes() == plain.read_bytes() == image

    for invalid in (3, 512):
        data.write_bytes(with_elf_text_alignment(object_bytes, invalid))
        reject(compiler, "unsupported ELF text alignment", *cmd[1:], entry, data, "-o", root / "rejected")
        assert not (root / "rejected").exists()


def check_elf_alignment_capacity(compiler, clang, root, entry, provider):
    target = "aarch64-linux-lp64"
    limit = 8 * 1024 * 1024
    output, rejected = root / "at-limit", root / "over-limit"
    source, filler, aligned = root / "fill.s", root / "fill.o", root / "strong-align.o"
    cmd = [compiler, f"--target={target}", "--input=obj", "--emit=exe", entry]
    subprocess.run([*cmd, provider, "-o", output], check=True)
    text_size = elf_sections(output.read_bytes())[b".text"][5]
    source.write_text(f".text\n.globl filler\n.type filler,%function\nfiller:\n"
                      f".zero {limit - text_size}\n.size filler, .-filler\n")
    subprocess.run([clang, "--target=aarch64-linux-gnu", "-c", source, "-o", filler], check=True)
    subprocess.run([*cmd, filler, provider, "-o", output], check=True)
    image = output.read_bytes()
    assert elf_sections(image)[b".text"][5] == limit
    assert elf_symbol(image, b"provider")[0] % 64
    aligned.write_bytes(with_elf_text_alignment(provider.read_bytes(), 64))
    reject(compiler, "object code exceeds size limit", *cmd[1:], filler, aligned, "-o", rejected)
    assert not rejected.exists()


def check_following_elf_alignment_capacity(compiler, clang, root, entry, provider):
    target = "aarch64-linux-lp64"
    limit, required_alignment = 8 * 1024 * 1024, 256
    output, rejected = root / "following-at-limit", root / "following-over-limit"
    prefix, tail, aligned = (root / name for name in ("prefix.o", "tail.o", "aligned-provider.o"))
    command = [compiler, f"--target={target}", "--input=obj", "--emit=exe", entry]

    def assemble(path, source):
        assembly = path.with_suffix(".s")
        assembly.write_text(source)
        subprocess.run([clang, "--target=aarch64-linux-gnu", "-c", assembly, "-o", path], check=True)

    def link(inputs):
        subprocess.run([*command, *inputs, "-o", output], check=True)
        return output.read_bytes()

    image = link([provider])
    base, _ = text_section(image, "vma")
    start, end = elf_symbol(image, b"provider")
    assert (end - start) % 16, "provider must end at the boundary from an unaligned start"
    prefix_size = (base - end) % required_alignment
    assemble(prefix, f".text\n.zero {prefix_size}\n")
    # The provider originally ends at the next section's alignment boundary.
    # Padding the provider's start forces the following section to skip a whole interval.
    tail_source = '.text\n.p2align 8\n.globl tail\n.type tail,%function\ntail:\n.zero '
    assemble(tail, tail_source + "4\n")
    image = link([prefix, provider, tail])
    old_tail = elf_symbol(image, b"tail")[0]
    aligned.write_bytes(with_elf_text_alignment(provider.read_bytes(), 16))
    moved = link([prefix, aligned, tail])
    assert elf_symbol(moved, b"tail")[0] == old_tail + required_alignment
    remaining = limit - elf_sections(image)[b".text"][5]
    assemble(tail, f"{tail_source}{4 + remaining}\n")
    image = link([prefix, provider, tail])
    assert elf_sections(image)[b".text"][5] == limit
    if sys.platform == "linux" and platform.machine() in ("arm64", "aarch64"):
        assert subprocess.run([output], check=False).returncode == 42
    reject(compiler, "external ELF text exceeds size or alignment limit", *command[1:], prefix, aligned, tail,
           "-o", rejected)
    assert not rejected.exists()


def check_public_elf_alignment(compiler, clang, root):
    """A relocatable carrier works beside ordinary Clang ELF objects."""
    root.mkdir()
    target = "aarch64-linux-lp64"
    source, ir, ordinary, carrier, object_map = (
        root / name for name in ("entry.ccx", "entry.ir", "ordinary.o", "carrier.o", "object.map"))
    source.write_text('''module align.fixture;
extern "C" int bias(int n);
static int (*volatile hook)(int) = &bias;
extern "C" int bump(int n) { return n + 1; }
extern "C" int spare(int n) { return n + 2; }
extern "C" int walk(int n, volatile int *destination) {
    int sum = 0;
    while (n > 0) {
        sum += n;
        *destination = sum;
        --n;
    }
    return hook(sum) + bias(2);
}
int main(void) {
    volatile int n = 3;
    int sink = 0;
    return walk(n, &sink);
}
''')
    command = (compiler, f"--target={target}")
    subprocess.run([*command, "-O1", "--emit=ir", "--ir-meta=all", source, "-o", ir], check=True)
    text = ir.read_text()
    start, end = text.index("func @walk"), text.index("\n}", text.index("func @walk"))
    requested, count = re.subn(r"(\) )(!loop\()", r"\1!hint.align(true) \2", text[start:end])
    assert count == 1
    ir.write_text(text[:start] + requested + text[end:])
    subprocess.run([*command, "-O1", "--emit=obj", ir, "-o", ordinary], check=True)
    subprocess.run([*command, "-O1", "--emit=obj", "--elf-align", f"--meta-map={object_map}",
                    ir, "-o", carrier], check=True)
    original, decorated = ordinary.read_bytes(), carrier.read_bytes()
    assert decorated.startswith(original)
    records = decorated[len(original):-40]
    assert len(records) == 8 and decorated[-8:] == struct.pack("<I4s", 1, b"CCA1")
    assert decorated[-40:-8] == hashlib.sha256(original).digest()
    function, head = struct.unpack("<II", records)
    assert function == elf_symbol(original, b"walk")[0] and function < head

    def assemble(name, assembly):
        asm, obj = root / f"{name}.s", root / f"{name}.o"
        asm.write_text(assembly)
        subprocess.run([clang, "--target=aarch64-linux-gnu", "-c", asm, "-o", obj], check=True)
        return obj

    bias = assemble("bias", ".text\n.globl bias\n.type bias,%function\nbias:\n"
                    "add w0, w0, #17\nret\n.size bias, .-bias\n")
    data = assemble("data", ".data\n.p2align 3\n.globl saved_walk\n.type saved_walk,%object\n"
                    "saved_walk: .quad walk\n.size saved_walk, .-saved_walk\n")
    tail = assemble("tail", ".text\n.p2align 8\n.globl tail\n.type tail,%function\n"
                    "tail: ret\n.size tail, .-tail\n")
    prefix = None

    def link(name, *, aligned=False, extra=(), entry=carrier, mapping=object_map, with_tail=True):
        output = root / name
        flags = ["--elf-align"] if aligned else []
        sidecar = output.with_suffix(".map")
        if mapping is not None:
            flags += [f"--input-meta-map={2 if prefix else 1}:{mapping}", f"--meta-map={sidecar}"]
        objects = (entry, bias, data, tail) if with_tail else (entry, bias, data)
        if prefix:
            objects = (prefix, *objects)
        subprocess.run([*command, "--emit=exe", *flags, *objects, *extra, "-o", output], check=True)
        if sys.platform == "linux" and platform.machine() in ("arm64", "aarch64"):
            assert subprocess.run([output], check=False).returncode == 42
        return output.read_bytes(), sidecar.read_bytes() if mapping is not None else b""

    baseline, baseline_map = link("normal")
    if (elf_symbol(baseline, b"walk")[0] + head - function) % 16 == 0:
        # Ensure the ordinary loop needs padding even if instruction selection changed its offset.
        prefix = assemble("prefix", ".text\nnop\n")
        baseline, baseline_map = link("normal")
    assert link("standard-object", entry=ordinary, mapping=None)[0] == baseline
    assert link("standard-enabled", aligned=True, entry=ordinary, mapping=None)[0] == baseline
    aligned, aligned_map = link("chosen", aligned=True)
    assert link("chosen-no-map", aligned=True, mapping=None)[0] == aligned
    old_walk = elf_symbol(baseline, b"walk")[0]
    new_walk = elf_symbol(aligned, b"walk")[0]
    assert new_walk > old_walk
    assert (new_walk + head - function) % 16 == 0 and (old_walk + head - function) % 16
    assert elf_symbol(aligned, b"tail")[0] % 256 == 0
    data_section = elf_sections(aligned)[b".data"]
    saved_walk = elf_symbol(aligned, b"saved_walk")[0]
    assert struct.unpack_from("<Q", aligned, data_section[4] + saved_walk - data_section[3])[0] == new_walk
    normal_lines, shifted_lines = baseline_map.splitlines(), aligned_map.splitlines()
    old_base, new_base = (int(lines[6].split()[1]) for lines in (normal_lines, shifted_lines))
    padding = new_walk - new_base - (old_walk - old_base)
    assert padding > 0
    for old, new in zip(normal_lines[7:], shifted_lines[7:], strict=True):
        first, end, origin = old.split(b" ", 2)
        shift = padding if int(first) >= function else 0
        assert int(end) <= function or shift
        assert new == f"{int(first) + shift} {int(end) + shift} ".encode() + origin

    # Data references inside a moved definition keep their meaning. An
    # addend reaching a different function or section requires the ordinary group.
    inside = assemble("inside-function", ".data\n.quad walk + 4\n")
    inside_image = link("inside-chosen", aligned=True, extra=(inside,))[0]
    assert elf_symbol(inside_image, b"walk")[0] == new_walk
    outside_offset = old_walk - elf_symbol(baseline, b"bump")[0] + 4
    outside = assemble("outside-function", f".data\n.quad bump + {outside_offset}\n")
    assert link("outside-chosen", aligned=True, extra=(outside,)) == link("outside-normal", extra=(outside,))

    def section_reference(name, expression):
        return assemble(name, f""".section .rodata,"a",%progbits
.Lsection_start:
.globl first_data
.type first_data,%object
first_data: .quad 7
.size first_data, .-first_data
.data
.globl last_data
.type last_data,%object
last_data: .quad 9
.size last_data, .-last_data
.quad {expression}
""")

    separate = section_reference("separate-sections", "last_data")
    separate_base = link("sections-normal", extra=(separate,), with_tail=False)[0]
    separate_candidate = link("sections-chosen", aligned=True, extra=(separate,), with_tail=False)[0]
    first_data = elf_symbol(separate_base, b"first_data")[0]
    last_data = elf_symbol(separate_base, b"last_data")[0]
    assert elf_symbol(separate_candidate, b"first_data")[0] - first_data != (
        elf_symbol(separate_candidate, b"last_data")[0] - last_data)
    section_addend = section_reference("section-addend", f".Lsection_start + {last_data - first_data}")
    assert link("section-addend-chosen", aligned=True, extra=(section_addend,), with_tail=False) == link(
        "section-addend-normal", extra=(section_addend,), with_tail=False)

    limit = assemble("limit", ".data\n.globl critical\n.type critical,%object\n"
                     f"critical: .word walk + {0xFFFFFFFF - old_walk}\n.size critical, .-critical\n")
    assert link("overflow-chosen", aligned=True, extra=(limit,)) == link("overflow-normal", extra=(limit,))
    # A map can describe a boundary-ending range, but a range spanning padding
    # would assign the inserted instructions to source. Keep the ordinary group.
    map_lines = object_map.read_bytes().splitlines()
    suffix = map_lines[6].split(b" ", 2)[2]
    boundary = root / "boundary.map"
    boundary.write_bytes(b"\n".join(map_lines[:6] + [f"{function - 4} {function} ".encode() + suffix]) + b"\n")
    assert link("ends-at-insert", aligned=True, mapping=boundary)[0] == aligned
    boundary.write_bytes(b"\n".join(map_lines[:6] + [f"{function - 4} {function + 4} ".encode() + suffix]) + b"\n")
    assert link("cross-insert", aligned=True, mapping=boundary) == link("cross-normal", mapping=boundary)

    # A digest binds the carrier to an object. It cannot vouch for code that
    # transfers to another function without a relocation or materializes a PC-relative address.
    text_start = elf_sections(original)[b".text"][4]
    bump = elf_symbol(original, b"bump")[0]
    branch = 0x14000000 | (((function - bump) // 4) & 0x03FFFFFF)
    for name, word in (("bare-branch", branch), ("bare-page", 0x90000000)):
        changed = bytearray(original)
        struct.pack_into("<I", changed, text_start + bump, word)
        obj = root / f"{name}.o"
        obj.write_bytes(changed + records + hashlib.sha256(changed).digest() + decorated[-8:])
        assert link(f"{name}-selected", aligned=True, entry=obj, mapping=None) == link(
            f"{name}-normal", entry=obj, mapping=None)

    invalid = root / "invalid.o"
    invalid.write_bytes(decorated[:-40] + bytes(32) + decorated[-8:])
    assert link("invalid-hash", aligned=True, entry=invalid, mapping=None)[0] == baseline
    reject(compiler, "--elf-align compilation requires --emit=obj", *command[1:], "--elf-align",
           "--emit=exe", ir, "-o", root / "wrong-mode")
    malformed = root / "malformed.o"
    malformed.write_bytes(bytes(64))
    errors = []
    for flags in ((), ("--elf-align",)):
        result = subprocess.run([*command, "--emit=exe", *flags, malformed, root / "missing.o",
                                 "-o", root / "bad-link"], capture_output=True, check=False)
        assert result.returncode != 0 and b"expected an ELF64 object" in result.stderr
        errors.append(result.stderr)
    assert errors[0] == errors[1]


def main(compiler):
    clang = os.environ.get("CCX_TEST_CLANG") or shutil.which("clang")
    with tempfile.TemporaryDirectory(prefix="ccx-object-map-") as tmp:
        root = Path(tmp)
        if clang:
            check_public_elf_alignment(compiler, clang, root / "alignment")
        provider, extra, entry = (root / f"{name}.ccx" for name in ("provider", "extra", "entry"))
        provider.write_text('module provider; extern "C" int provider(void) { return 41; }\n')
        extra.write_text('module standalone; extern "C" int extra(void) { return 100; }\n')
        entry.write_text('module entry; extern "C" int provider(void); int main(void) { return provider() + 1; }\n')
        provider_object, extra_object, entry_object = (root / f"{name}.o" for name in ("one", "two", "three"))
        maps = (root / "source:one.map", root / "source:three.map")
        executable, plain, sidecar = (root / name for name in ("mapped", "plain", "result.map"))
        layout = root / "memory.layout"
        shutil.copyfile("boards/riscv64-virt.layout", layout)

        for target in (*TARGETS, "riscv64-none-lp64"):
            target_arg = f"--target={target}"
            external = write_external(clang, root, target, extra_object)
            for opt in ("-O0", "-O1"):
                cmd = [compiler, target_arg, opt, "--emit=obj"]
                subprocess.run([*cmd, provider, f"--meta-map={maps[0]}", "-o", provider_object], check=True)
                subprocess.run([*cmd, entry, f"--meta-map={maps[1]}", "-o", entry_object], check=True)
                if not external:
                    subprocess.run([*cmd, extra, "-o", extra_object], check=True)
                link = [target_arg, "--input=obj", "--emit=exe", provider_object, extra_object, entry_object]
                if target == "riscv64-none-lp64":
                    link += ["--runtime=none", "--startup=none", "--entry-symbol=main", f"--memory-layout={layout}"]
                subprocess.run([compiler, *link, "-o", plain], check=True)
                subprocess.run([compiler, f"--input-meta-map=3:{maps[1]}", *link, f"--meta-map={sidecar}",
                                f"--input-meta-map=1:{maps[0]}", "-o", executable], check=True)
                image = executable.read_bytes()
                assert image == plain.read_bytes()
                base, linked_text = text_section(image, "vma")
                _, provider_text = text_section(provider_object.read_bytes(), "text")
                offset = linked_text.index(provider_text)
                assert linked_text.count(provider_text) == 1
                entry_bytes = entry_object.read_bytes()
                local_main = (elf_symbol(entry_bytes, b"main")[0] if image.startswith(b"\x7fELF")
                              else main_offset(entry_bytes))
                if image.startswith(b"\x7fELF"):
                    assert base + offset == elf_symbol(image, b"provider")[0] - elf_symbol(provider_object.read_bytes(), b"provider")[0]
                check_grouped_map(sidecar.read_bytes(), image, target,
                                  [(base + offset, provider, maps[0].read_bytes()),
                                   (main_address(image) - local_main, entry, maps[1].read_bytes())])
                host = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86-64", "riscv64": "riscv64"}
                if target.startswith(host.get(platform.machine(), "_") + "-") and (
                    (sys.platform == "darwin" and "-macos-" in target) or
                    (sys.platform == "linux" and "-linux-" in target)
                ):
                    assert subprocess.run([executable], check=False).returncode == 42
                if target == "aarch64-linux-lp64" and opt == "-O0":
                    check_errors(compiler, root, link, provider_object, maps, executable, sidecar, external)
                    if clang:
                        check_elf_alignment_capacity(compiler, clang, root, entry_object, provider_object)
                        check_following_elf_alignment_capacity(compiler, clang, root, entry_object, provider_object)
                if image.startswith(b"\x7fELF"):
                    options = link[6:]
                    check_elf_text_alignment(compiler, root, target, options, entry_object, provider_object, maps[0],
                                             extra_object if external else None)


if __name__ == "__main__":
    main(sys.argv[1])
