"""Verify opt-in PE symbols, final addresses, and deterministic sidecars."""
from pathlib import Path
import re
import struct
import subprocess
import sys
import uuid


def pe_fields(image):
    pe, = struct.unpack_from("<I", image, 60)
    assert image[pe:pe + 4] == b"PE\0\0"
    count, = struct.unpack_from("<H", image, pe + 6)
    opt_size, = struct.unpack_from("<H", image, pe + 20)
    optional = pe + 24
    first = optional + opt_size
    sections = {}
    for index in range(count):
        offset = first + index * 40
        name = image[offset:offset + 8].rstrip(b"\0")
        size, rva, raw_size, raw = struct.unpack_from("<4I", image, offset + 8)
        sections[name] = (rva, size, raw, image[raw:raw + raw_size])
    return optional, sections


def read_codeview(path):
    image = path.read_bytes()
    optional, sections = pe_fields(image)
    rva, size = struct.unpack_from("<2I", image, optional + 112 + 6 * 8)
    assert b".debug" in sections, "PE -g output lacks a debug section"
    debug_rva, _, debug_raw, debug = sections[b".debug"]
    assert (rva, size) == (debug_rva, 28)
    kind, length, address, pointer = struct.unpack_from("<4I", debug, 12)
    assert (kind, address, pointer) == (2, debug_rva + 28, debug_raw + 28)
    record = image[pointer:pointer + length]
    assert record[:4] == b"RSDS"
    guid = uuid.UUID(bytes_le=record[4:20])
    age, = struct.unpack_from("<I", record, 20)
    assert age == 1 and guid.int
    pdb = path.with_suffix(".pdb")
    assert record[24:] == pdb.name.encode() + b"\0"
    assert pdb.read_bytes().startswith(b"Microsoft C/C++ MSF 7.00")
    return pdb, guid, age, sections


def msf_streams(data):
    """Read the stream directory and reconstruct each stream from its listed pages."""
    block_size, _, block_count, directory_size, _, block_map = struct.unpack_from("<6I", data, 32)
    assert len(data) == block_size * block_count

    def read_blocks(blocks, size):
        return b"".join(data[start:start + block_size] for start in
                        (index * block_size for index in blocks))[:size]

    def pages(size):
        return (size + block_size - 1) // block_size

    directory_blocks = struct.unpack_from(f"<{pages(directory_size)}I", data, block_map * block_size)
    directory = read_blocks(directory_blocks, directory_size)
    count, = struct.unpack_from("<I", directory)
    sizes = struct.unpack_from(f"<{count}I", directory, 4)
    cursor = 4 * (1 + count)
    streams = []
    for size in sizes:
        if size == 0xffffffff:
            streams.append(b"")
            continue
        blocks = struct.unpack_from(f"<{pages(size)}I", directory, cursor)
        streams.append(read_blocks(blocks, size))
        cursor += 4 * len(blocks)
    assert cursor == directory_size
    return streams


def pdb_name_bucket(name):
    """Apply the PDB v1 name hash and select its public symbol bucket."""
    value = 0
    end = len(name) & ~3
    for word, in struct.iter_unpack("<I", name[:end]):
        value ^= word
    tail = name[end:]
    value ^= int.from_bytes(tail[:2], "little")
    if len(tail) == 3:
        value ^= tail[2]
    value |= 0x20202020
    value ^= value >> 11
    return (value ^ (value >> 16)) % 4096


def bucket_names_in_order(left, right):
    if len(left) != len(right):
        return len(left) < len(right)
    if left.isascii() and right.isascii():
        return left.lower() <= right.lower()
    return left <= right


def check_public_indexes(streams):
    publics_index, _, symbols_index = struct.unpack_from("<3H", streams[3], 16)
    publics, symbols = streams[publics_index], streams[symbols_index]
    records = {}
    at = 0
    while at < len(symbols):
        length, kind = struct.unpack_from("<HH", symbols, at)
        end = at + 2 + length
        assert at + 4 <= end <= len(symbols)
        if kind == 0x110e:  # S_PUB32
            flags, offset, section = struct.unpack_from("<IIH", symbols, at + 4)
            assert flags & 2, "PDB public is missing its CodeView function flag"
            name = symbols[at + 14:symbols.index(b"\0", at + 14, end)]
            records[at] = (section, offset, name)
        at = end

    hash_size, addresses_size = struct.unpack_from("<II", publics)
    address_start = 28 + hash_size
    address_end = address_start + addresses_size
    assert address_end <= len(publics)
    addresses = [offset for offset, in struct.iter_unpack("<I", publics[address_start:address_end])]
    assert sorted(addresses) == sorted(records), "PDB address map is not a permutation of the public records"
    locations = [records[offset] for offset in addresses]
    assert locations == sorted(locations), "PDB address map is out of order"

    signature, version, entries_size, buckets_size = struct.unpack_from("<4I", publics, 28)
    assert (signature, version) == (0xffffffff, 0xf12f091a)
    entries_end = 28 + 16 + entries_size
    assert entries_end + buckets_size == address_start
    entries = [offset - 1 for offset, _ in struct.iter_unpack("<II", publics[28 + 16:entries_end])]
    assert sorted(entries) == sorted(addresses), "PDB hash entries do not match the address map"

    bitmap_end = entries_end + 516
    bitmap = publics[entries_end:bitmap_end]
    buckets = [i for i in range(4096) if bitmap[i // 8] & (1 << (i % 8))]
    offsets = [offset for offset, in struct.iter_unpack("<I", publics[bitmap_end:address_start])]
    # Bucket offsets use 12-byte logical records. Disk entries occupy 8 bytes.
    assert len(buckets) == len(offsets) and all(offset % 12 == 0 for offset in offsets)
    starts = [offset // 12 for offset in offsets] + [len(entries)]
    assert starts[0] == 0
    for bucket, lo, hi in zip(buckets, starts, starts[1:]):
        assert lo < hi <= len(entries), f"invalid PDB hash bucket {bucket}"
        names = [records[offset][2] for offset in entries[lo:hi]]
        assert all(pdb_name_bucket(name) == bucket for name in names), f"wrong symbols in PDB hash bucket {bucket}"
        assert all(bucket_names_in_order(a, b) for a, b in zip(names, names[1:])), (
            f"PDB hash bucket {bucket} is out of order", names)

    return locations


def verify_pair(exe, pdbutil, required):
    pdb, guid, age, sections = read_codeview(exe)
    streams = msf_streams(pdb.read_bytes())
    pdb_age, pdb_guid = struct.unpack_from("<I16s", streams[1], 8)
    assert (pdb_age, uuid.UUID(bytes_le=pdb_guid)) == (age, guid)
    locations = check_public_indexes(streams)
    names = {name.decode() for _, _, name in locations}
    assert required <= names, required - names

    if pdbutil:
        dump = subprocess.check_output([pdbutil, "dump", "-summary", "-publics", str(pdb)], text=True)
        assert f"GUID: {{{str(guid).upper()}}}" in dump
        assert re.search(rf"^  Age: {age}$", dump, re.M)
        llvm_records = re.findall(r'S_PUB32 \[size = \d+\] `([^`]+)`\s+flags = function, addr = (\d+):(\d+)', dump)
        assert sorted(locations) == sorted((int(section), int(offset), name.encode())
                                           for name, section, offset in llvm_records)

    # Verify the actual start of each function against the independently relocated unwind table.
    # Clang leaf functions can omit unwind entries, so this check applies to the pure CCX fixture.
    if exe.name == "imports.exe":
        text_rva = sections[b".text"][0]
        _, pdata_size, _, pdata = sections[b".pdata"]
        starts = {start for start, _, _ in struct.iter_unpack("<3I", pdata[:pdata_size])}
        assert {text_rva + offset for section, offset, _ in locations if section == 1} == starts - {text_rva}
        assert names == required


def main():
    ccx, directory, pdbutil = sys.argv[1:]
    out = Path(directory)
    target = "--target=x86-64-windows-llp64"
    library = "--import-library=tests/targets/user32.imports"
    input_file = "tests/interop/pe/pe.ccx"
    required = {"main", "ccx.module.tests.pe.read_answer"}

    def run(*args):
        subprocess.run([ccx, *args], check=True)

    outputs = []
    for entry in ("module", "ir", "object", "manifest"):
        subdir = out / entry
        subdir.mkdir()
        exe = subdir / "imports.exe"
        sidecar = subdir / "origins.map"
        if entry == "module":
            args = [target, library, input_file, "--emit=exe", f"--meta-map={sidecar}"]
        elif entry == "ir":
            args = [library, out / "imports.ir", "--emit=exe"]
        elif entry == "object":
            args = [target, library, out / "imports.obj", "--emit=exe"]
        else:
            args = ["build", out / "imports.build", f"--meta-map={sidecar}",
                    f"--cache-dir={out / 'symbol-cache'}"]
        run(*args, "-g", "-o", exe)
        if entry in ("module", "manifest"):
            assert sidecar.stat().st_size
        verify_pair(exe, pdbutil, required)
        outputs.append((exe.read_bytes(), exe.with_suffix(".pdb").read_bytes()))
        if entry == "manifest":
            run(*args, "-g", "-o", exe)
            assert outputs[-1] == (exe.read_bytes(), exe.with_suffix(".pdb").read_bytes())

    assert all(output == outputs[0] for output in outputs[1:]), "equivalent links produced different PE/PDB pairs"
    ordinary = (out / "imports.exe").read_bytes()
    optional, sections = pe_fields(ordinary)
    assert struct.unpack_from("<2I", ordinary, optional + 112 + 6 * 8) == (0, 0)
    assert not (out / "imports.pdb").exists()
    debug = pe_fields(outputs[0][0])[1]
    assert {name: data for name, data in debug.items() if name != b".debug"} == sections

    reject = out / "colliding.exe"
    conflict = str(reject.with_suffix(".pdb"))
    result = subprocess.run([ccx, target, library, input_file, "--emit=exe", "-g", "-o", str(reject),
                             f"--meta-map={conflict}"], capture_output=True, text=True)
    assert result.returncode and "PDB path matches another output" in result.stderr
    assert not reject.exists() and not Path(conflict).exists()

    if (out / "pdb-symbols.exe").exists():
        verify_pair(out / "pdb-symbols.exe", pdbutil, {"main", "ccx.module.tests.pdb_symbols.pdb_local", "pdb_verify"})

    # CodeView records and the public index must work across MSF block boundaries.
    many = out / "many.ccx"
    functions = {f"pdb_long_function_name_{i:03d}" for i in range(300)}
    # Bucket zero contains a short name and two equal-length names whose
    # byte order differs from their case-insensitive order.
    functions.update(("pdb_7zbue", "pdb_a1dyrqv6br2z", "pdb_Zsht930ssc0j"))
    many.write_text("module tests.many_pdb;\nint main(void) { return 42; }\n" + "".join(
        f'extern "C" int {name}(void) {{ return {i}; }}\n' for i, name in enumerate(sorted(functions))))
    run(target, many, "--emit=exe", "-O0", "-g", "-o", out / "many.exe")
    verify_pair(out / "many.exe", pdbutil, functions | {"main"})
    print("PE CodeView, PDB public indexes, output paths and deterministic links passed")


if __name__ == "__main__":
    main()
