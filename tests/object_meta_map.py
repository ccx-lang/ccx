"""Check relocated source sidecars for already-compiled native objects."""

import hashlib
import os
from pathlib import Path
import platform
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


def main(compiler):
    clang = os.environ.get("CCX_TEST_CLANG") or shutil.which("clang")
    with tempfile.TemporaryDirectory(prefix="ccx-object-map-") as tmp:
        root = Path(tmp)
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
