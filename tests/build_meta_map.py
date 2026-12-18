"""Check manifest address maps using final executable placement and real cache hits."""

import hashlib
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile

from meta_map import TARGETS, elf_symbol, mach_commands, mach_text, pe_sections, reject, text_section


def write_manifest(manifest, target, sources, layout):
    lines = [f"target targets/{target}.target"]
    if target == "riscv64-none-lp64":
        lines.extend(["runtime none", "startup none", "entry-symbol main", f"memory-layout {layout}"])
    lines.extend(f"module maps.{name} {path}" for name, path in sources.items())
    lines.extend(["entry maps.z_entry", "link maps.a_provider", "link maps.b_data", "link maps.c_declare"])
    manifest.write_text("\n".join(lines) + "\n")


def build(compiler, manifest, profile, root, *, mapped=True, cache=None):
    image, sidecar, stats = (root / name for name in ("image", "source.map", "stats"))
    command = [compiler, "build", manifest, profile, f"--stats={stats}", "-o", image]
    if cache:
        command.append(f"--cache-dir={cache}")
    if mapped:
        command.append(f"--meta-map={sidecar}")
    subprocess.run(command, check=True)
    return image.read_bytes(), sidecar.read_bytes() if mapped else None, stats.read_text().splitlines()


def main_address(image):
    if image.startswith(b"\x7fELF"):
        return elf_symbol(image, b"main")[0]
    if image.startswith(b"\xcf\xfa\xed\xfe"):
        address, _, raw = mach_text(image)
        entry, = [struct.unpack_from("<Q", image, start + 8)[0]
                  for kind, start in mach_commands(image) if kind == 0x80000028]
        return address + entry - raw
    base, sections = pe_sections(image)
    rva, _, raw = sections[b".text"]
    _, _, pdata = sections[b".pdata"]
    entry, end, unwind = struct.unpack_from("<III", image, pdata)
    assert entry == rva and end > entry
    xdata, _, raw_unwind = sections[b".xdata"]
    call = image[raw_unwind + unwind - xdata + 1]
    assert image[raw + call] == 0xE8
    return base + rva + call + 5 + struct.unpack_from("<i", image, raw + call + 1)[0]


def check_map(image, contents, target, manifest, sources):
    lines = contents.splitlines()
    base, text = text_section(image, "vma")
    assert lines[:6] == [b"ccx-meta-map 2", b"sha256 " + hashlib.sha256(image).hexdigest().encode(),
                         f"target {target}".encode(), b"address-space vma", f"text-base {base}".encode(),
                         b"manifest " + os.fsencode(manifest).hex().encode()]
    groups = {}
    ranges = []
    for line in lines[6:]:
        fields = line.split()
        if fields[0] == b"object":
            _, address, path = fields
            source = os.fsdecode(bytes.fromhex(path.decode()))
            assert source not in groups
            offset = int(address)
            assert base <= offset <= base + len(text)
            rows = []
            groups[source] = offset, rows
        else:
            first, end, anchor, symbol, ordinal, path, row, column = fields
            first, end, anchor, ordinal, row, column = map(int, (first, end, anchor, ordinal, row, column))
            assert 0 <= first < end <= base + len(text) - offset
            assert anchor > (rows[-1][2] if rows else 0)
            assert ordinal > 0 and row > 0 and column > 0
            assert bytes.fromhex(path.decode()) == os.fsencode(source)
            rows.append((first, end, anchor, bytes.fromhex(symbol.decode())))
            ranges.append((offset + first, offset + end))
    assert list(groups) == [str(sources[name]) for name in ("a_provider", "b_data", "z_entry")]
    provider, data, entry = groups.values()
    assert provider[1] and not data[1] and entry[1]
    assert {row[-1] for row in entry[1]} == {b"main"}
    assert entry[0] == main_address(image)
    assert entry[0] > provider[0]
    if "-linux-" in target:
        symbols = {row[-1] for row in provider[1]}
        assert b"provider" in symbols
        assert provider[0] == min(elf_symbol(image, name)[0] for name in symbols) > elf_symbol(image, b"_start")[0]
    if target == "riscv64-none-lp64":
        assert base == 0x80000000
    for (_, end), (start, _) in zip(sorted(ranges), sorted(ranges)[1:]):
        assert end <= start
    return groups


def check_cache_changes(compiler, manifest, profile, root, cache, layout, sources, previous):
    provider = sources["a_provider"]
    original = provider.read_text()
    provider.write_text(original + '\nextern "C" int extra(int n) { return n * n + 9; }\n')
    image, sidecar, stats = build(compiler, manifest, profile, root, cache=cache)
    entry = str(sources["z_entry"])
    assert "module maps.a_provider generated" in stats and "module maps.z_entry reused" in stats
    assert build(compiler, manifest, profile, root)[:2] == (image, sidecar)
    changed = check_map(image, sidecar, "aarch64-linux-lp64", manifest, sources)
    assert changed[entry][0] > previous[entry][0] and changed[entry][1] == previous[entry][1]

    provider.write_text(original)
    renamed_sources = dict(sources, z_entry=root / "renamed.ccx")
    renamed = renamed_sources["z_entry"]
    renamed.write_bytes(sources["z_entry"].read_bytes())
    write_manifest(manifest, "aarch64-linux-lp64", renamed_sources, layout)
    image, sidecar, stats = build(compiler, manifest, profile, root, cache=cache)
    assert "module maps.a_provider reused" in stats and "module maps.z_entry generated" in stats
    assert os.fsencode(entry).hex().encode() not in sidecar
    check_map(image, sidecar, "aarch64-linux-lp64", manifest, renamed_sources)
    assert build(compiler, manifest, profile, root)[:2] == (image, sidecar)

    key, = [path for path in cache.glob("*.o") if os.fsencode(renamed).hex().encode() in path.read_bytes()]
    good = key.read_bytes()
    rejected = root / "rejected"
    reject(compiler, "output path matches input", "build", manifest, profile, f"--cache-dir={cache}",
           f"--meta-map={key}", "-o", rejected)
    assert key.read_bytes() == good and not rejected.exists()
    key.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
    regenerated = build(compiler, manifest, profile, root, cache=cache)
    assert "module maps.z_entry generated" in regenerated[2] and regenerated[:2] == (image, sidecar)
    broken = bytearray(good)
    object_size, interface_size = struct.unpack_from("<QQ", broken, len(broken) - 112)
    broken[object_size + interface_size + 8] = ord("o")
    broken[-32:] = hashlib.sha256(broken[:-32]).digest()
    key.write_bytes(broken)
    regenerated = build(compiler, manifest, profile, root, cache=cache)
    assert "module maps.z_entry generated" in regenerated[2] and regenerated[:2] == (image, sidecar)


def check_output_paths(compiler, manifest, root):
    cache = root / "new-cache"
    image, sidecar, stats = (cache / name for name in ("image", "source.map", "stats"))
    command = [compiler, "build", manifest, f"--cache-dir={cache}", f"--meta-map={sidecar}",
               f"--stats={stats}", "-o", image]
    subprocess.run(command, check=True)
    assert hashlib.sha256(image.read_bytes()).hexdigest().encode() in sidecar.read_bytes()
    other = root / "other-cache"
    other.symlink_to(cache, target_is_directory=True)
    absent = cache / "absent"
    reject(compiler, "statistics path matches output", "build", manifest,
           f"--stats={other / absent.name}", f"--meta-map={sidecar}", "-o", absent)
    assert not absent.exists()

    probe = cache / "case-check"
    probe.touch()
    if probe.with_name("CASE-CHECK").exists():
        reject(compiler, "statistics path matches output", "build", manifest,
               f"--stats={cache / 'ABSENT'}", f"--meta-map={sidecar}", "-o", absent)
        assert absent.read_bytes().startswith(image.read_bytes()[:4])


def check_imported_rows(image, sidecar, target, manifest, sources, optimized, left_line):
    base, text = text_section(image, "vma")
    lines = sidecar.splitlines()
    assert lines[:6] == [b"ccx-meta-map 2", b"sha256 " + hashlib.sha256(image).hexdigest().encode(),
                         f"target {target}".encode(), b"address-space vma", f"text-base {base}".encode(),
                         b"manifest " + os.fsencode(manifest).hex().encode()]
    groups = {}
    for line in lines[6:]:
        fields = line.split()
        if fields[0] == b"object":
            _, address, path = fields
            start, rows = int(address), []
            groups[Path(os.fsdecode(bytes.fromhex(path.decode())))] = start, rows
        else:
            first, end, anchor, symbol, ordinal, path, row, column = fields
            rows.append((start + int(first), start + int(end), int(anchor),
                         bytes.fromhex(symbol.decode()), int(ordinal),
                         Path(os.fsdecode(bytes.fromhex(path.decode()))), int(row), int(column)))
    assert set(groups) == set(sources.values())
    main, rows = groups[sources["entry"]]
    assert main == main_address(image)
    main_end = elf_symbol(image, b"main")[1] if "-linux-" in target else base + len(text)
    instructions = [(address, struct.unpack_from("<I", text, address - base)[0])
                    for address in range(main, main_end, 4)]
    calls = [address for address, word in instructions if word & 0xFC000000 == 0x94000000]
    assert len(calls) == (0 if optimized else 5)
    assert [row[2] for row in rows] == sorted({row[2] for row in rows})
    assert all(main <= first < end <= main_end for first, end, *_ in rows)
    caller_rows = [row for row in rows if row[5] == sources["entry"]]
    assert caller_rows and all(row[3] == b"main" for row in caller_rows)
    loads = [address for address, word in instructions if word & 0xFFC00000 == 0x39400000]
    if not optimized:
        assert not loads and len(caller_rows) == len(rows)
        return

    keys = []
    for provider, line, column in (("left", left_line, 5), ("right", 4, 18)):
        path = sources[provider]
        start, rows = groups[path]
        assert all(row[5] == path for row in rows)
        symbol = f"ccx.module.imap.{provider}.read_cell".encode()
        provider_loads = [address for address in range(start, max(row[1] for row in rows), 4)
                          if struct.unpack_from("<I", text, address - base)[0] & 0xFFC00000 == 0x39400000]
        address, = provider_loads
        key, = [row[3:] for row in rows if row[0] <= address < row[1]]
        assert key == (symbol, 3, path, line, column)
        keys.append(key)
    rows = groups[sources["entry"]][1]
    imported_loads = [row for address in loads for row in rows if row[0] <= address < row[1]]
    assert len(loads) == len(imported_loads) == 3
    assert [row[3:] for row in imported_loads] == [keys[0], keys[0], keys[1]]
    assert len({row[2] for row in imported_loads}) == 3
    # Both calls to the pure function fold to one EOR with a shared provider key.
    xors = [address for address, word in instructions if word & 0x7FE0FC00 == 0x4A000000]
    first, second = xors
    left = sources["left"]
    mix, = [row[3:] for row in rows if row[0] <= first < row[1]]
    right, = [row[3:] for row in rows if row[0] <= second < row[1]]
    assert mix == (b"ccx.module.imap.left.mix", 3, left, 8 + left_line - 4, 18)
    assert right == keys[1]
    assert mix in [row[3:] for row in groups[left][1]]


def inline_cache_entry(cache, path):
    marker = b" " + os.fsencode(path).hex().encode() + b" "
    for entry in cache.glob("*.o"):
        data = entry.read_bytes()
        obj, interface = struct.unpack_from("<QQ", data, len(data) - 112)
        map_size, = struct.unpack_from("<Q", data, obj + interface)
        start = obj + interface + 8
        if marker in data[start:start + map_size].split(b"\n", 1)[0]:
            return entry, start + map_size
    raise AssertionError(path)


def check_imported_cache(compiler, target, manifest, root, sources):
    oracle = build(compiler, manifest, "-O1", root)[:2]
    mapped_cache = root / "mapped"
    plain_cache = root / "ordinary"
    plain = build(compiler, manifest, "-O1", root, mapped=False, cache=plain_cache)
    assert plain[0] == oracle[0]
    cold = build(compiler, manifest, "-O1", root, cache=mapped_cache)
    warm = build(compiler, manifest, "-O1", root, cache=mapped_cache)
    assert cold[:2] == warm[:2] == oracle
    assert "generated 3" in cold[2] and "reused 3" in warm[2]
    entry_key, _ = inline_cache_entry(mapped_cache, sources["entry"])
    entry_key.unlink()
    mixed = build(compiler, manifest, "-O1", root, cache=mapped_cache)
    assert mixed[:2] == oracle and "reused 2" in mixed[2]
    assert "module imap.entry generated" in mixed[2]
    left_key, offset = inline_cache_entry(mapped_cache, sources["left"])
    original = left_key.read_bytes()
    length, = struct.unpack_from("<Q", original, offset)
    assert length >= 64
    version = offset + 8 + 32
    for position, replacement in ((offset, 0),                        # missing/incorrect extent
                                  (offset + 8, original[offset + 8] ^ 1),  # body digest
                                  (version, 0),                       # old version
                                  (version + 8 + 8, 1)):              # parent of the first node
        altered = bytearray(original)
        struct.pack_into("<I", altered, position, replacement)
        altered[-32:] = hashlib.sha256(altered[:-32]).digest()
        left_key.write_bytes(altered)
        fallback = build(compiler, manifest, "-O1", root, cache=mapped_cache)
        assert fallback[:2] == oracle and "reused 2" in fallback[2]
        assert "module imap.left generated" in fallback[2]

    left = sources["left"]
    left.write_text(left.read_text().replace("    return", "\n    return", 1))
    shifted = build(compiler, manifest, "-O1", root, cache=mapped_cache)
    assert shifted[0] == oracle[0] and shifted[1] != oracle[1]
    assert "module imap.left generated" in shifted[2] and "module imap.entry generated" in shifted[2]
    assert build(compiler, manifest, "-O1", root)[:2] == shifted[:2]
    check_imported_rows(*shifted[:2], target, manifest, sources, True, 5)
    plain = build(compiler, manifest, "-O1", root, mapped=False, cache=plain_cache)
    assert plain[0] == shifted[0] and "module imap.entry reused" in plain[2]

    renamed = left.with_name("renamed.ccx")
    renamed.write_bytes(left.read_bytes())
    manifest.write_text(manifest.read_text().replace(str(left), str(renamed)))
    moved = build(compiler, manifest, "-O1", root, cache=mapped_cache)
    assert moved[0] == oracle[0]
    assert "module imap.left generated" in moved[2] and "module imap.entry generated" in moved[2]
    assert build(compiler, manifest, "-O1", root)[:2] == moved[:2]
    check_imported_rows(*moved[:2], target, manifest, dict(sources, left=renamed), True, 5)
    plain = build(compiler, manifest, "-O1", root, mapped=False, cache=plain_cache)
    assert plain[0] == moved[0] and "reused 3" in plain[2]


def check_imported_inline(compiler, root):
    root.mkdir()
    sources = {name: root / f"{name}.ccx" for name in ("left", "right", "entry")}
    for name, expr in (("left", "*cell"), ("right", "*cell ^ 73U")):
        sources[name].write_text(f"""module imap.{name};
export unsigned read_cell(const volatile unsigned char *cell)
{{
    return {expr};
}}
""")
    with sources["left"].open("a") as source:
        source.write("""export unsigned mix(unsigned value)
{
    return value ^ 17U;
}
""")
    sources["entry"].write_text("""module imap.entry;
import imap.left as left;
import imap.right as right;
int main(int argc, char **argv)
{
    volatile unsigned char cell = (unsigned char)argc;
    unsigned first = left::read_cell(&cell);
    cell = 5;
    unsigned mixed = left::mix((unsigned)argc);
    unsigned repeated = left::mix((unsigned)argc);
    return (int)(first + left::read_cell(&cell) + right::read_cell(&cell) + mixed + repeated + 1U);
}
""")
    manifest = root / "program.build"
    for target in ("aarch64-linux-lp64", "aarch64-macos-lp64"):
        manifest.write_text(f"target targets/{target}.target\n" +
                            "".join(f"module imap.{name} {path}\n" for name, path in sources.items()) +
                            "entry imap.entry\n")
        for profile in ("-O0", "-O1"):
            plain, _, _ = build(compiler, manifest, profile, root, mapped=False)
            image, sidecar, _ = build(compiler, manifest, profile, root)
            assert plain == image
            if ((platform.machine() == "arm64" and sys.platform == "darwin" and "-macos-" in target) or
                    (platform.machine() == "aarch64" and sys.platform == "linux" and "-linux-" in target)):
                assert subprocess.run([root / "image"], check=False).returncode == 115
            check_imported_rows(image, sidecar, target, manifest, sources, profile == "-O1", 4)
        if "-linux-" in target:
            cache_root = root / "cache-tests"
            cache_root.mkdir()
            check_imported_cache(compiler, target, manifest, cache_root, sources)
            sources["left"].write_text(sources["left"].read_text().replace("\n\n    return", "\n    return"))


def main(compiler):
    with tempfile.TemporaryDirectory(prefix="ccx-manifest-map-") as tmp:
        root = Path(tmp)
        manifest = root / "program.build"
        layout = root / "memory.layout"
        layout.write_bytes(Path("boards/riscv64-virt.layout").read_bytes())
        source = {
            "a_provider": 'extern "C" int value; extern "C" int provider(int n) { return n + value; }',
            "b_data": 'extern "C" int value = 2;',
            "c_declare": 'export enum Unused { item };',
            "z_entry": 'extern "C" int provider(int n); int main(void) { return provider(40); }',
        }
        sources = {name: root / f"{name}.ccx" for name in source}
        for name, path in sources.items():
            path.write_text(f"module maps.{name};\n{source[name]}\n")
        for target in (*TARGETS, "riscv64-none-lp64"):
            for profile in ("-O0", "-O1"):
                write_manifest(manifest, target, sources, layout)
                cache = root / f"cache-{target}-{profile[1:]}"
                plain, _, _ = build(compiler, manifest, profile, root, mapped=False, cache=cache)
                image, sidecar, cold = build(compiler, manifest, profile, root, cache=cache)
                assert image == plain and "generated 3" in cold and "reused 0" in cold
                assert build(compiler, manifest, profile, root)[:2] == (image, sidecar)
                warm = build(compiler, manifest, profile, root, cache=cache)
                assert warm[:2] == (image, sidecar) and "reused 3" in warm[2]
                assert "module maps.c_declare declarations reused" in warm[2]
                groups = check_map(image, sidecar, target, manifest, sources)
                if sys.platform == "darwin" and "-macos-" in target and target.startswith(
                    {"arm64": "aarch64", "x86_64": "x86-64"}[platform.machine()] + "-"
                ):
                    assert subprocess.run([root / "image"], check=False).returncode == 42
                if target == "aarch64-linux-lp64":
                    check_cache_changes(compiler, manifest, profile, root, cache, layout, sources, groups)

        rejected = root / "rejected"
        for protected in (manifest, layout, sources["a_provider"]):
            alias = root / f"alias-{protected.name}"
            os.link(protected, alias)
            original = protected.read_bytes()
            reject(compiler, "output path matches input", "build", manifest, f"--meta-map={alias}", "-o", rejected)
            assert protected.read_bytes() == original and not rejected.exists()
        reject(compiler, "meta map path matches another output", "build", manifest,
               f"--stats={rejected}", f"--meta-map={rejected}", "-o", root / "unused")
        reject(compiler, "meta map requires native executable", "build", manifest, "--emit=obj",
               f"--meta-map={root / 'unused.map'}", "-o", rejected)
        check_output_paths(compiler, manifest, root)
        macho_paths = root / "macho-paths"
        macho_paths.mkdir()
        write_manifest(manifest, "aarch64-macos-lp64", sources, layout)
        check_output_paths(compiler, manifest, macho_paths)
        check_imported_inline(compiler, root / "imported")


if __name__ == "__main__":
    main(sys.argv[1])
