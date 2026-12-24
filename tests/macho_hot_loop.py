"""Check hot-loop placement using final Mach-O addresses and local branch words."""

import hashlib
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile

from macho_symbols import VM_PAGE, object_symbols, same_layout
from meta_map import mach_commands, read_map, text_section
from rare_inner_spills import branch_target


TARGET = "aarch64-macos-lp64"
SOURCE = Path("tests/language/macho_hot_loop.ccx").resolve()
MATRICES = (b"hot_matrix", b"hot_matrix_second")


def loop_spans(text, base, rows, source):
    lines = {i for i, line in enumerate(source.read_text().splitlines(), 1) if "j < 48" in line}
    branches = {}
    for first, end, symbol, source_line in rows:
        if symbol not in MATRICES or source_line not in lines:
            continue
        for address in range(first, end, 4):
            word, = struct.unpack_from("<I", text, address - base)
            if word & 0xFC000000 == 0x14000000:
                head = branch_target(word, address, 26)
                if head < address:
                    assert symbol not in branches
                    branches[symbol] = (head, address + 4)
    assert set(branches) == set(MATRICES), branches
    return {symbol: (start, end, text[start - base:end - base]) for symbol, (start, end) in branches.items()}


def mapped_object(image, sidecar, source):
    base, text = text_section(image, "vma")
    rows = []
    lines = sidecar.read_text().splitlines()
    assert lines[1] == f"sha256 {hashlib.sha256(image).hexdigest()}"
    assert lines[4] == f"text-base {base}"
    in_hot_object = False
    for row in lines[6:]:
        fields = row.split()
        if fields[0] == "object":
            offset = int(fields[1])
            in_hot_object = Path(bytes.fromhex(fields[2]).decode()).resolve() == source
        elif in_hot_object:
            first, end, _, name, _, _, line, _ = fields
            rows.append((offset + int(first), offset + int(end), bytes.fromhex(name), int(line)))
    return text, base, rows


def run(compiler, root):
    provider, source, entry, manifest = (root / name for name in ("provider.ccx", "matrices.ccx", "entry.ccx", "image.build"))
    source = source.resolve()
    fixture = SOURCE.read_text()
    matrix = fixture[fixture.index('export extern "C" U64 hot_matrix'):]
    second = matrix.replace("hot_matrix(", "hot_matrix_second(").replace("i * 7 &", "i * 11 &")
    source.write_text(fixture + "\n" + second + """
static U64 (*volatile selected)(U64) = hot_matrix_second;
export extern "C" U64 hot_matrix_indirect(U64 reps)
{
    return selected(reps);
}
""")
    entry.write_text("""module tests.hot_entry;
extern "C" unsigned long long hot_matrix(unsigned long long reps);
extern "C" unsigned long long hot_matrix_second(unsigned long long reps);
extern "C" unsigned long long hot_matrix_indirect(unsigned long long reps);
extern "C" int leading(int n);
export int main(int argc, char **argv)
{
    unsigned long long reps = (unsigned long long)(argc - 1);
    unsigned long long direct = hot_matrix_second(reps);
    if (hot_matrix_indirect(reps) != direct)
        return 73;
    return (int)((hot_matrix(reps) + direct + (unsigned)leading(argc)) & 63);
}
""")
    manifest.write_text(f"""target targets/{TARGET}.target
module tests.a_provider {provider}
module tests.macho_hot_loop {source}
module tests.hot_entry {entry}
link tests.a_provider
link tests.macho_hot_loop
entry tests.hot_entry
""")
    raw, raw_map, image, sidecar, stats = (root / name for name in ("hot.o", "hot.map", "exe", "image.map", "stats"))
    subprocess.run([compiler, f"--target={TARGET}", "-O1", "--emit=obj",
                    f"--meta-map={raw_map}", source, "-o", raw], check=True)
    original = raw.read_bytes()
    _, text = text_section(original, "text")
    rows = read_map(raw_map.read_text(), original, TARGET, "text", source)
    original_loops = loop_spans(text, 0, [(first, end, name, line) for first, end, _, name, _, line, _ in rows], source)
    for head, end, loop in original_loops.values():
        assert end - head == 80
        assert any(word & 0xFF000010 == 0x54000000 and branch_target(word, head + offset, 19) < head
                   for offset, (word,) in zip(range(0, 80, 4), struct.iter_unpack("<I", loop)))

    original_functions = {name[1:]: offset for name, _, section, offset in object_symbols(original)
                          if section == b"__text" and name[1:] in MATRICES}

    def build(opt, cache=False, mapped=True, debug=False):
        args = [f"--cache-dir={root / 'cache'}"] if cache else []
        if debug:
            args.append("-g")
        if mapped:
            args.append(f"--meta-map={sidecar}")
        subprocess.run([compiler, "build", manifest, opt, "-o", image, f"--stats={stats}", *args], check=True)
        return image.read_bytes()

    # Adjacent inputs cover phases that would exceed two lines even if the
    # executable aligned the start of its entire text section.
    shifted_function = False
    for stores in range(16):
        provider.write_text('module tests.a_provider;\nstatic volatile int sink;\n'
                            'export extern "C" int leading(int n) {\n'
                            + '  sink = n;\n' * (stores + 1) + '  return n;\n}\n')
        candidate = build("-O1", cache=True)
        if stores:
            assert "module tests.macho_hot_loop reused" in stats.read_text()
        linked_loops = loop_spans(*mapped_object(candidate, sidecar, source), source)
        for symbol, (start, end, words) in linked_loops.items():
            assert words == original_loops[symbol][2]
            assert (end - 1) // 64 - start // 64 + 1 == 2, (
                symbol, f"{stores + 1} preceding stores, 80-byte loop at cache-line offset {start % 64}"
            )
        saved_map = sidecar.read_bytes()
        debug = build("-O1", cache=True, debug=True)
        linked_symbols = same_layout(candidate, debug)
        debug_loops = loop_spans(*mapped_object(debug, sidecar, source), source)
        placed_functions = {name[1:]: value for name, _, section, value in linked_symbols
                            if section == b"__text" and name[1:] in MATRICES}
        for symbol in MATRICES:
            head, end, words = linked_loops[symbol]
            assert debug_loops[symbol] == (head + VM_PAGE, end + VM_PAGE, words)
            assert debug_loops[symbol][0] - placed_functions[symbol] == original_loops[symbol][0] - original_functions[symbol]
        first, second = MATRICES
        shifted_function |= (placed_functions[second] - placed_functions[first] !=
                             original_functions[second] - original_functions[first])
        if stores in (0, 10, 15):
            assert build("-O1") == candidate and sidecar.read_bytes() == saved_map
            assert build("-O1", mapped=False) == candidate
            if platform.system() == "Darwin" and platform.machine() == "arm64":
                candidate_statuses = [subprocess.run([image] + ["x"] * reps).returncode for reps in (0, 1, 3)]
                build("-O0")
                assert candidate_statuses == [subprocess.run([image] + ["x"] * reps).returncode for reps in (0, 1, 3)]
                assert candidate_statuses[0] == 1 and candidate_statuses[1] != candidate_statuses[2]
                assert 73 not in candidate_statuses
    assert shifted_function


def check_loop_dispatch(compiler, root):
    source = Path("benchmarks/integer.ccx").resolve()
    manifest = Path("benchmarks/integer_macos.build")
    source_text = source.read_text()
    variant, padded, image, sidecar = (root / name for name in ("integer.ccx", "dispatch.build", "dispatch", "dispatch.map"))
    padded.write_text(manifest.read_text().replace("module benchmarks.integer benchmarks/integer.ccx",
                                                  f"module benchmarks.integer {variant}"))
    particles = "static U64 particles(U64 steps)"
    tail = "    free(items);\n    return h;"
    assert source_text.count(particles) == source_text.count(tail) == 1
    expected = None
    for stores in (0, 5, 9, 16):
        current = padded if stores else manifest
        current_source = variant.resolve() if stores else source
        current_text = source_text
        if stores:
            # Change code near the VM in the same object. An earlier object's
            # layout can be absorbed by intervening function alignment.
            current_text = source_text.replace(particles, f"static volatile U64 dispatch_pad_sink;\n\n{particles}")
            current_text = current_text.replace(tail, "    free(items);\n" + "    dispatch_pad_sink = h;\n" * stores +
                                                "    return h;")
            variant.write_text(current_text)
        dispatch_line, = (i for i, line in enumerate(current_text.splitlines(), 1) if "code[pc++]" in line)
        subprocess.run([compiler, "build", current, "-O1", f"--meta-map={sidecar}", "-o", image], check=True)
        text, base, rows = mapped_object(image.read_bytes(), sidecar, current_source)
        vm = [(first, end, line) for first, end, name, line in rows if name == b"ccx.module.benchmarks.integer.vm"]
        head = min(first for first, _, line in vm if line == dispatch_line)
        end = next(address + 4 for address in range(head, max(end for _, end, _ in vm), 4)
                   if struct.unpack_from("<I", text, address - base)[0] & 0xFF000010 == 0x54000000)
        span = text[head - base:end - base]
        assert 32 <= len(span) <= 64 and head // 64 == (end - 1) // 64, (stores, head % 64, len(span))
        if expected is None:
            expected = span
        assert span == expected
        if not stores and platform.system() == "Darwin" and platform.machine() == "arm64":
            actual = subprocess.check_output([image, "vm", "16"])
            subprocess.run([compiler, "build", current, "-O0", "-o", image], check=True)
            assert subprocess.check_output([image, "vm", "16"]) == actual


def check_standalone_link(compiler, root):
    source, obj, image, input_map, output_map = (
        root / name for name in ("standalone.ccx", "standalone.o", "standalone", "input.map", "standalone.map"))
    source.write_text("""module tests.macho_standalone;
static volatile int result;
export extern "C" int first(int n) { return n + result; }
export int main(void)
{
    for (int i = 0; i < 20; ++i)
        result = first(i);
    return result & 63;
}
""")
    subprocess.run([compiler, f"--target={TARGET}", "-O0", "--emit=obj", source, "-o", obj], check=True)
    original = obj.read_bytes()
    # An explicit object map may legitimately span multiple functions.
    command, = (start for kind, start in mach_commands(original) if kind == 0x2)
    symtab, symbols, strings = struct.unpack_from("<3I", original, command + 8)
    for index in range(symbols):
        name, _, section, _, offset = struct.unpack_from("<IBBHQ", original, symtab + 16 * index)
        if section == 1 and original[strings + name:].startswith(b"_main\0"):
            main = offset
            break
    else:
        raise AssertionError("missing main symbol")

    link = [compiler, f"--target={TARGET}", "--input=obj", "--emit=exe", obj, "-o", image]
    subprocess.run(link, check=True)
    ordinary = image.read_bytes()
    base, _ = text_section(ordinary, "vma")
    head = main + (4 if (base + main) % 64 == 0 else 0)
    requested = original + struct.pack("<4I", 0x324C4843, main, head, 64)
    obj.write_bytes(requested)
    path = bytes(source).hex()
    row = f"0 {main + 4} 1 6d61696e 1 {path} 1 1"
    input_map.write_text(f"ccx-meta-map 1\nsha256 {hashlib.sha256(requested).hexdigest()}\ntarget {TARGET}\n"
                         f"address-space text\ntext-base 0\nmodule {path}\n{row}\n")
    subprocess.run([*link, f"--input-meta-map=1:{input_map}", f"--meta-map={output_map}"], check=True)
    assert image.read_bytes() == ordinary
    assert output_map.read_text().splitlines()[7:] == [row]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        run(sys.argv[1], Path(directory))
        check_standalone_link(sys.argv[1], Path(directory))
        check_loop_dispatch(sys.argv[1], Path(directory))
