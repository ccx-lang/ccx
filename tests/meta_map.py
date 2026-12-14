"""Verify native address maps against the emitted executable and object sections."""

import hashlib
import os
from pathlib import Path
import platform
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


def text_section(image, space):
    if space == "file":
        return 0, image
    if image.startswith(b"\x7fELF"):
        _, _, _, address, start, size, *_ = elf_sections(image)[b".text"]
        return address if space == "vma" else 0, image[start:start + size]
    if image.startswith(b"\xcf\xfa\xed\xfe"):
        cursor = 32
        commands, = struct.unpack_from("<I", image, 16)
        for _ in range(commands):
            kind, width = struct.unpack_from("<II", image, cursor)
            if kind == 0x19:
                count, = struct.unpack_from("<I", image, cursor + 64)
                for i in range(count):
                    section = cursor + 72 + 80 * i
                    if image[section:section + 16].rstrip(b"\0") == b"__text":
                        size, start = struct.unpack_from("<QI", image, section + 40)
                        return 0, image[start:start + size]
            cursor += width
    else:
        count, = struct.unpack_from("<H", image, 2)
        optional, = struct.unpack_from("<H", image, 16)
        for i in range(count):
            section = 20 + optional + i * 40
            if image[section:section + 8].rstrip(b"\0") == b".text":
                size, start = struct.unpack_from("<II", image, section + 16)
                return 0, image[start:start + size]
    raise AssertionError("missing text section")


def read_map(contents, image, target, space, source, *, empty=False):
    lines = contents.splitlines()
    assert lines[0] == "ccx-meta-map 1"
    assert lines[1:4] == [f"sha256 {hashlib.sha256(image).hexdigest()}",
                          f"target {target}", f"address-space {space}"]
    base, text = text_section(image, space)
    assert lines[4] == f"text-base {base}"
    assert lines[5] == "module " + os.fsencode(source).hex()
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


def check_invalid(compiler, root, source):
    binary, sidecar = root / "invalid.o", root / "invalid.map"
    args = [source, "-o", binary]
    option = f"--meta-map={sidecar}"
    reject(compiler, "unsupported or duplicate argument", "--meta-map=", *args)
    reject(compiler, "unsupported or duplicate argument", option, option, *args)
    reject(compiler, "native module compilation without coverage", "--emit=ir", option, *args)
    reject(compiler, "native module compilation without coverage", "--input=ir", option, *args)
    reject(compiler, "native module compilation without coverage", "--emit=exe",
           f"--coverage-map={root / 'coverage'}", option, *args)
    reject(compiler, "hosted Linux ELF executable", "--target=aarch64-macos-lp64",
           "--emit=exe", option, *args)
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
        check_vector(compiler, root)
        check_invalid(compiler, root, source)
        check_inherited_rules(compiler, root, source)
        source.write_text("module tests.empty;\n")
        binary, sidecar = root / "empty.o", root / "empty.map"
        subprocess.run([compiler, f"--meta-map={sidecar}", source, "-o", binary], check=True)
        read_map(sidecar.read_text(), binary.read_bytes(), "riscv64-linux-lp64", "text", source, empty=True)


if __name__ == "__main__":
    main(sys.argv[1])
