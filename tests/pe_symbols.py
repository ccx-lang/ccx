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


def verify_pair(exe, pdbutil, required):
    pdb, guid, age, sections = read_codeview(exe)
    if not pdbutil:
        return
    dump = subprocess.check_output([pdbutil, "dump", "-summary", "-publics", str(pdb)], text=True)
    assert f"GUID: {{{str(guid).upper()}}}" in dump
    assert re.search(rf"^  Age: {age}$", dump, re.M)
    names = re.findall(r'S_PUB32 \[size = \d+\] `([^`]+)`\s+flags = function, addr = (\d+):(\d+)', dump)
    assert required <= {name for name, _, _ in names}, dump

    # Verify the actual start of each function against the independently relocated unwind table.
    # Clang leaf functions can omit unwind entries, so this check applies to the pure CCX fixture.
    if exe.name == "imports.exe":
        text_rva = sections[b".text"][0]
        _, pdata_size, _, pdata = sections[b".pdata"]
        starts = {start for start, _, _ in struct.iter_unpack("<3I", pdata[:pdata_size])}
        assert {text_rva + int(offset) for _, section, offset in names if int(section) == 1} == starts - {text_rva}
        assert {name for name, _, _ in names} == required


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
    many.write_text("module tests.many_pdb;\nint main(void) { return 42; }\n" + "".join(
        f'extern "C" int {name}(void) {{ return {i}; }}\n' for i, name in enumerate(sorted(functions))))
    run(target, many, "--emit=exe", "-O0", "-g", "-o", out / "many.exe")
    verify_pair(out / "many.exe", pdbutil, functions | {"main"})
    print("PE CodeView, PDB symbols, output paths and deterministic links passed")


if __name__ == "__main__":
    main()
