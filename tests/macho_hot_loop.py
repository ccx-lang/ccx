"""Check hot-loop placement using final Mach-O addresses and local branch words."""

import hashlib
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile

from meta_map import read_map, text_section
from rare_inner_spills import branch_target


TARGET = "aarch64-macos-lp64"
SOURCE = Path("tests/language/macho_hot_loop.ccx").resolve()


def loop_span(text, base, rows):
    line, = (i for i, source in enumerate(SOURCE.read_text().splitlines(), 1) if "j < 48" in source)
    branches = []
    for first, end, symbol, source_line in rows:
        if symbol != b"hot_matrix" or source_line != line:
            continue
        for address in range(first, end, 4):
            word, = struct.unpack_from("<I", text, address - base)
            if word & 0xFC000000 == 0x14000000:
                head = branch_target(word, address, 26)
                if head < address:
                    branches.append((head, address + 4))
    return branches


def loop_placement(image, sidecar):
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
            in_hot_object = Path(bytes.fromhex(fields[2]).decode()).resolve() == SOURCE
        elif in_hot_object:
            first, end, _, name, _, _, line, _ = fields
            rows.append((offset + int(first), offset + int(end), bytes.fromhex(name), int(line)))
    (head, end), = loop_span(text, base, rows)
    return head, end, text[head - base:end - base]


def run(compiler, root):
    provider, entry, manifest = (root / name for name in ("provider.ccx", "entry.ccx", "image.build"))
    entry.write_text("""module tests.hot_entry;
extern "C" unsigned long long hot_matrix(unsigned long long reps);
extern "C" int leading(int n);
static volatile int scale = 1;
export int main(int argc, char **argv)
{
    unsigned long long reps = (unsigned long long)(argc - 1);
    return (int)((hot_matrix(reps) + (unsigned)(leading(argc) * scale)) & 63);
}
""")
    manifest.write_text(f"""target targets/{TARGET}.target
module tests.a_provider {provider}
module tests.macho_hot_loop {SOURCE}
module tests.hot_entry {entry}
link tests.a_provider
link tests.macho_hot_loop
entry tests.hot_entry
""")
    raw, raw_map, image, sidecar, stats = (root / name for name in ("hot.o", "hot.map", "exe", "image.map", "stats"))
    subprocess.run([compiler, f"--target={TARGET}", "-O1", "--emit=obj",
                    f"--meta-map={raw_map}", SOURCE, "-o", raw], check=True)
    original = raw.read_bytes()
    _, text = text_section(original, "text")
    rows = read_map(raw_map.read_text(), original, TARGET, "text", SOURCE)
    (head, end), = loop_span(text, 0, [(first, end, name, line) for first, end, _, name, _, line, _ in rows])
    width, loop = end - head, text[head:end]
    assert 64 < width <= 128
    assert any(word & 0xFF000010 == 0x54000000 and branch_target(word, head + offset, 19) < head
               for offset, (word,) in zip(range(0, width, 4), struct.iter_unpack("<I", loop)))

    def build(opt, cache=False, mapped=True):
        args = [f"--cache-dir={root / 'cache'}"] if cache else []
        if mapped:
            args.append(f"--meta-map={sidecar}")
        subprocess.run([compiler, "build", manifest, opt, "-o", image, f"--stats={stats}", *args], check=True)
        return image.read_bytes()

    # Adjacent inputs cover phases that would exceed two lines even if the
    # executable aligned the start of its entire text section.
    for stores in range(16):
        provider.write_text('module tests.a_provider;\nstatic volatile int sink;\n'
                            'export extern "C" int leading(int n) {\n'
                            + '  sink = n;\n' * (stores + 1) + '  return n;\n}\n')
        candidate = build("-O1", cache=True)
        if stores:
            assert "module tests.macho_hot_loop reused" in stats.read_text()
        start, end, words = loop_placement(candidate, sidecar)
        assert words == loop
        assert (end - 1) // 64 - start // 64 + 1 == (width + 63) // 64, (
            f"{stores} preceding stores, {width}-byte loop at cache-line offset {start % 64}"
        )
        saved_map = sidecar.read_bytes()
        if stores in (0, 10, 15):
            assert build("-O1") == candidate and sidecar.read_bytes() == saved_map
            assert build("-O1", mapped=False) == candidate
            if platform.system() == "Darwin" and platform.machine() == "arm64":
                candidate_statuses = [subprocess.run([image] + ["x"] * reps).returncode for reps in (0, 1, 3)]
                build("-O0")
                assert candidate_statuses == [subprocess.run([image] + ["x"] * reps).returncode for reps in (0, 1, 3)]
                assert candidate_statuses[0] == 1 and candidate_statuses[1] != candidate_statuses[2]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        run(sys.argv[1], Path(directory))
