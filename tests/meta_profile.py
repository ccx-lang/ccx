"""Exercise address-based profile feedback through the compiler's native layout."""

import hashlib
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

from meta_map import elf_symbol, read_map, text_section


MAC = "aarch64-macos-lp64"
LINUX = "aarch64-linux-lp64"
WINDOWS = "x86-64-windows-llp64"
PROGRAM = """module profile.fixture;
static volatile int score = 0;
extern "C" int choose(volatile int *value, int v)
{
    if (v > 0) {
        *value += 3;
        return *value;
    }
    *value += 11;
    return *value;
}
"""
LOOPS = """module profile.loops;
static volatile int sink = 0;
extern "C" int prefix(void) { return 7; }

extern "C" int warmup(volatile int *value, int n)
{
    while (n > 1) {
        *value = n;
        n -= 1;
    }
    return n;
}

extern "C" int walk(volatile int *value, int n, int m)
{
    while (n > 1) {
        *value = n;
        n -= 1;
    }
    *value = 91;
    while (m > 1) {
        *value = m + 10;
        m -= 1;
    }
    return n + m;
}

int main(int argc, char **argv)
{
    return 39 + warmup(&sink, argc + 2) + walk(&sink, argc + 3, argc + 4) + (argv == nullptr);
}
"""


def run(*args):
    subprocess.run(args, check=True)


def reject(message, *args):
    result = subprocess.run(args, capture_output=True)
    assert result.returncode and message in result.stderr.decode(), result.stderr


def mapped_arms(sidecar):
    lines = sidecar.read_text().splitlines()
    object_base = 0
    addresses = {}
    for line in lines[6:]:
        if line.startswith("object "):
            object_base = int(line.split()[1])
            continue
        first, _, _, symbol, ordinal, _, _, _ = line.split()
        if bytes.fromhex(symbol) == b"choose" and int(ordinal) in (5, 7):
            pc = object_base + int(first)
            addresses[int(ordinal)] = min(pc, addresses.get(int(ordinal), pc))
    assert set(addresses) == {5, 7}, lines
    return lines[1], int(lines[4].split()[1]), addresses


def write_samples(path, sidecar, weights):
    digest, base, addresses = mapped_arms(sidecar)
    load_base = 0x78001100
    path.write_text(f"ccx-pc-samples 1\n{digest}\ntext-load {load_base}\n" +
                    "".join(f"{load_base + addresses[ordinal] - base} {weight}\n" for ordinal, weight in weights))


def source_args(compiler, target, source):
    return compiler, f"--target={target}", source


def check_source(compiler, root, target):
    main = ("int main(void) { return choose(&score, 1); }" if target == WINDOWS else
            "int main(int argc, char **argv) { return choose(&score, argc - 1 + (argv == nullptr)); }")
    root.mkdir()
    source = root / 'source with space.ccx'
    source.write_text(PROGRAM + main + "\n")
    exe, binary, meta, after_map, samples, profile, baseline, ir = (
        root / name for name in ("plain", "profiled", "source.map", "after.map", "samples", "feedback", "O0", "program.ir"))
    command = source_args(compiler, target, source)
    tool = (sys.executable, "tools/profile_feedback.py", exe, meta, samples, "-o", profile)
    run(*command, "-O1", "--emit=exe", f"--meta-map={meta}", "-o", exe)
    run(*command, "-O0", "--emit=exe", "-o", baseline)
    write_samples(samples, meta, ((7, 51), (5, 1), (7, 2)))
    run(*tool)
    contents = profile.read_text()
    assert f'target {target}\n' in contents
    expected = [f'sample x"{os.fsencode(source).hex()}" x"63686f6f7365" {ordinal} {count}'
                for ordinal, count in ((5, 1), (7, 53))]
    assert contents.splitlines()[3:] == expected
    option = f"--profile={profile}"
    run(*command, "-O0", "--emit=exe", option, "-o", binary)
    assert binary.read_bytes() == baseline.read_bytes()
    run(*command, "-O1", "--emit=exe", option, f"--meta-map={after_map}", "-o", binary)
    if target != WINDOWS:
        _, _, old = mapped_arms(meta)
        _, _, new = mapped_arms(after_map)
        assert old[5] < old[7] and new[7] < new[5], (target, old, new)
        assert binary.read_bytes() != exe.read_bytes()
    if platform.machine() in ("arm64", "aarch64") and (
        (sys.platform == "darwin" and target == MAC) or (sys.platform == "linux" and target == LINUX)
    ):
        for image in (exe, binary):
            assert subprocess.run([image]).returncode == 11
            assert subprocess.run([image, "argument"]).returncode == 3
    run(*command, "-O1", "--emit=ir", "--ir-meta=all", option, "-o", ir)
    assert ir.read_text().count("!prof.count(uint(") == 2
    original_ir = ir.read_text()
    hot = profile.read_bytes()
    if target == MAC:
        roundtrip = root / "roundtrip"
        for level in ("code", "origin", "all", "none"):
            run(*command, "-O1", "--emit=ir", f"--ir-meta={level}", option, "-o", ir)
            run(compiler, "--input=ir", "-O1", "--emit=exe", ir, "-o", roundtrip)
            assert roundtrip.read_bytes() == (exe if level == "none" else binary).read_bytes()
        ir.write_text(original_ir.replace("b1, b2", "b1, b2 !hint.prob(7:1)", 1))
        run(compiler, "--input=ir", "-O1", "--emit=exe", option, ir, "-o", roundtrip)
        assert roundtrip.read_bytes() == exe.read_bytes()
        ir.write_text(original_ir.replace("b1, b2", "b1, b2 !hint.prob(1:1)", 1))
        run(compiler, "--input=ir", "-O1", "--emit=exe", option, ir, "-o", roundtrip)
        assert roundtrip.read_bytes() == binary.read_bytes()
        ir.write_text(original_ir.replace(
            "b1, b2", "b1, b2 !hint.prob(18446744073709551615:18446744073709551614)", 1
        ))
        run(compiler, "--input=ir", "-O1", "--emit=exe", option, ir, "-o", roundtrip)
        assert roundtrip.read_bytes() == exe.read_bytes()

        for weights in (((5, 1),), ((5, 3), (7, 3))):
            write_samples(samples, meta, weights)
            run(*tool)
            run(*command, "-O1", "--emit=exe", option, "-o", roundtrip)
            assert roundtrip.read_bytes() == exe.read_bytes()
        # Feeding a different profile clears counts carried by already printed IR.
        write_samples(samples, meta, ((7, 1),))
        run(*tool)
        ir.write_text(original_ir)
        run(compiler, "--input=ir", "-O1", "--emit=exe", option, ir, "-o", roundtrip)
        assert roundtrip.read_bytes() == exe.read_bytes()
    profile.write_bytes(hot)
    return source, meta, samples, profile, exe


def check_inputs(compiler, root, files):
    source, meta, samples, profile, exe = files
    target = LINUX
    result = root / "result"
    tool = (sys.executable, "tools/profile_feedback.py", exe, meta, samples, "-o", result)
    contents = meta.read_text()
    write_samples(samples, meta, ((5, 1), (7, 3)))
    good_samples = samples.read_text()
    good_profile = profile.read_text()
    good_map = meta.read_text()

    meta.write_text(contents.replace("address-space vma", "address-space text"))
    reject("requires a linked VMA", *tool)
    meta.write_text(contents.replace("text-base ", "text-base 1", 1))
    reject("text base does not match executable", *tool)
    meta.write_text(contents.replace(hashlib.sha256(exe.read_bytes()).hexdigest(), "0" * 64, 1))
    reject("address map SHA-256 does not match", *tool)
    rows = good_map.splitlines()
    overlap = rows[6].split()
    overlap[2] = str(int(rows[-1].split()[2]) + 1)
    meta.write_text(good_map + " ".join(overlap) + "\n")
    reject("overlapping address map ranges", *tool)
    meta.write_text(good_map)
    samples.write_text(good_samples.replace(hashlib.sha256(exe.read_bytes()).hexdigest(), "0" * 64, 1))
    reject("PC samples SHA-256 does not match", *tool)
    samples.write_text(good_samples.replace(good_samples.splitlines()[2], "text-load 0"))
    reject("sample address is outside", *tool)
    assert not result.exists()

    cmd = (compiler, f"--target={target}", "-O1", f"--profile={profile}", source)
    profile.write_text(good_profile + good_profile.splitlines(keepends=True)[-1])
    reject("keys must be sorted and unique", *cmd, "-o", result)
    profile.write_text(good_profile.replace(f"target {target}", f"target {MAC}"))
    reject("target does not match", *cmd, "-o", result)
    profile.write_text(good_profile)
    result.symlink_to(profile)
    reject("output path matches input", *cmd, "-o", result)
    result.unlink()
    reject("output path matches input", *cmd, f"--meta-map={profile}", "-o", result)
    assert profile.read_text() == good_profile and not result.exists()


def check_group_offsets(compiler, root, source):
    extra, first, code, obj_map, exe, meta, samples, profile = (
        root / name for name in ("prefix.ccx", "prefix.o", "source.o", "source-object.map", "grouped",
                                 "grouped.map", "grouped.samples", "grouped.profile"))
    extra.write_text("module profile.prefix; extern \"C\" int prefix(void) { return 7; }\n")
    run(compiler, f"--target={LINUX}", "-O1", extra, "-o", first)
    run(compiler, f"--target={LINUX}", "-O1", f"--meta-map={obj_map}", source, "-o", code)
    run(compiler, f"--target={LINUX}", "--emit=exe", f"--input-meta-map=2:{obj_map}", f"--meta-map={meta}",
        first, code, "-o", exe)
    lines = meta.read_text().splitlines()
    assert lines[0] == "ccx-meta-map 2"
    group = next(line for line in lines if line.startswith("object "))
    assert int(group.split()[1]) > int(lines[4].split()[1])
    write_samples(samples, meta, ((5, 20), (7, 40)))
    run(sys.executable, "tools/profile_feedback.py", exe, meta, samples, "-o", profile)
    expected = [f'sample x"{os.fsencode(source).hex()}" x"63686f6f7365" {ordinal} {count}'
                for ordinal, count in ((5, 20), (7, 40))]
    assert profile.read_text().splitlines()[3:] == expected

    manifest = root / "manifest.build"
    # Manifests use a token for each path. Keep the source spelling in its
    # original single-file cases and use a space-free path for this entry.
    manifest_source = root / "manifest-source.ccx"
    manifest_source.write_bytes(source.read_bytes())
    manifest.write_text(f"target targets/{LINUX}.target\nmodule profile.fixture {manifest_source}\n"
                        "entry profile.fixture\n")
    run(compiler, "build", manifest, "-O1", f"--meta-map={meta}", "-o", exe)
    assert meta.read_text().splitlines()[5].startswith("manifest ")
    write_samples(samples, meta, ((5, 20), (7, 40)))
    run(sys.executable, "tools/profile_feedback.py", exe, meta, samples, "-o", profile)
    old_path, new_path = os.fsencode(source).hex(), os.fsencode(manifest_source).hex()
    assert profile.read_text().splitlines()[3:] == [row.replace(old_path, new_path, 1) for row in expected]


def loop_rows(sidecar, image, manifest=None):
    base, _ = text_section(image, "vma")
    lines = sidecar.read_text().splitlines()
    version = 2 if manifest else 1
    assert lines[:5] == [f"ccx-loop-map {version}", f"sha256 {hashlib.sha256(image).hexdigest()}",
                         f"target {LINUX}", "address-space vma", f"text-base {base}"]
    if manifest:
        assert lines[5] == f"manifest {os.fsencode(manifest).hex()}"
    rows = {}
    object_base = None if manifest else 0
    object_size = None
    for line in lines[6 if manifest else 5:]:
        if manifest and line.startswith("object "):
            _, origin, size, _ = line.split()
            object_base, object_size = int(origin), int(size)
            assert object_base >= base
            continue
        kind, entry, first, head, end, symbol, ordinal, path = line.split()
        assert kind == "loop" and object_base is not None
        assert object_size is None or int(end) <= object_size
        key = bytes.fromhex(symbol), int(ordinal), os.fsdecode(bytes.fromhex(path))
        assert key not in rows
        rows[key] = tuple(object_base + int(address) for address in (entry, first, head, end))
    return rows


def loop_samples(samples, image, positions):
    text_base, _ = text_section(image, "vma")
    load_base = 0x78001100
    samples.write_text(f"ccx-pc-samples 1\nsha256 {hashlib.sha256(image).hexdigest()}\ntext-load {load_base}\n" +
                       "".join(f"{load_base + pc - text_base} {weight}\n" for pc, weight in positions))


def check_loop_ranges(compiler, root):
    source, exe, ordinary, meta, loop_map, samples, output, ir = (
        root / name for name in ("loops.ccx", "loops", "ordinary", "origins.map", "loops.map", "loops.samples",
                                 "loop.feedback", "loops.ir"))
    source.write_text(LOOPS)
    command = source_args(compiler, LINUX, source)
    run(*command, "-O1", "--emit=exe", f"--meta-map={meta}", "-o", ordinary)
    run(*command, "-O1", "--emit=exe", f"--loop-map={loop_map}", "-o", exe)
    image = exe.read_bytes()
    assert image == ordinary.read_bytes()
    rows = loop_rows(loop_map, image)
    assert list(rows) == [(b"warmup", 3, str(source)), (b"walk", 3, str(source)), (b"walk", 8, str(source))]
    warmup, (entry, first, head, end), (later_entry, later, later_head, later_end) = rows.values()
    base, machine = text_section(image, "vma")
    assert entry < first < head < end < later == later_entry == later_head < later_end
    jump = int.from_bytes(machine[entry - base:entry - base + 4], "little")
    assert jump & 0xfc000000 == 0x14000000 and entry + 4 * (jump & 0x03ffffff) == head
    backedge = int.from_bytes(machine[end - base - 4:end - base], "little")
    assert backedge & 0xff000010 == 0x54000000
    displacement = ((backedge >> 5) & 0x7ffff) - 0x80000
    assert end - 4 + 4 * displacement == first

    def profile(sidecar, positions):
        loop_samples(samples, image, positions)
        run(sys.executable, "tools/profile_feedback.py", exe, sidecar, samples, "-o", output)
        return output.read_text().splitlines()

    entered = profile(meta, [(entry, 1000)])
    assert entered == profile(meta, [(head, 1000)])
    path, symbol = os.fsencode(source).hex(), b"walk".hex()
    assert entered[3:] == [f'sample x"{path}" x"{symbol}" 3 1000']
    entered = profile(loop_map, [(entry, 1000)])
    assert entered[0] == "ccx-loop-profile 1" and entered[3:] == [f'loop x"{path}" x"{symbol}" 3 1000 0']
    inside = profile(loop_map, [(head, 1000), (end - 4, 5), (later, 2), (later_end - 4, 9)])
    assert inside[3:] == [f'loop x"{path}" x"{symbol}" 3 0 1005', f'loop x"{path}" x"{symbol}" 8 0 11']

    good = loop_map.read_text()
    rows_text = good.splitlines()
    loop_map.write_text(good + rows_text[6] + "\n")
    tool = (sys.executable, "tools/profile_feedback.py", exe, loop_map, samples, "-o", output)
    reject("overlapping loop map ranges", *tool)
    words = rows_text[7].split()
    words[6] = "3"
    loop_map.write_text("\n".join(rows_text[:7] + [" ".join(words)]) + "\n")
    assert profile(loop_map, [(entry, 1000)])[3:] == []
    loop_map.write_text(good)

    run(*command, "-O0", "--emit=exe", f"--loop-map={loop_map}", "-o", ordinary)
    assert loop_rows(loop_map, ordinary.read_bytes()) == {}
    reject("choose one of --meta-map and --loop-map", *command, "--emit=exe", f"--meta-map={meta}",
           f"--loop-map={loop_map}", "-o", ordinary)
    reject("requires hosted AArch64 Linux", compiler, f"--target={MAC}", "-O1", "--emit=exe", source,
           f"--loop-map={loop_map}", "-o", ordinary)
    reject("output path matches input", *command, "-O1", "--emit=exe", f"--loop-map={source}", "-o", ordinary)
    assert source.read_text() == LOOPS

    run(*command, "-O1", "--emit=ir", "--ir-meta=all", "-o", ir)
    original = ir.read_text()
    ir_command = (compiler, "-O1", "--emit=exe", f"--loop-map={loop_map}", ir, "-o", ordinary)
    run(*ir_command)
    original_image = ordinary.read_bytes()
    before = loop_rows(loop_map, original_image)
    start = original.index("func @warmup")
    past = original.index("\n}", start)
    hinted, changes = re.subn(r"(\) )(!loop\()", r"\1!hint.align(true) \2", original[start:past])
    assert changes == 1
    ir.write_text(original[:start] + hinted + original[past:])
    run(*ir_command)
    aligned_image = ordinary.read_bytes()
    after = loop_rows(loop_map, aligned_image)
    shift = elf_symbol(aligned_image, b"warmup")[0] - elf_symbol(original_image, b"warmup")[0]
    assert shift > 0 and after[b"warmup", 3, str(source)][2] % 16 == 0
    assert after == {key: tuple(address + shift for address in addresses) for key, addresses in before.items()}
    assert warmup[2] % 16 != 0
    if sys.platform == "linux" and platform.machine() in ("arm64", "aarch64"):
        assert subprocess.run([exe]).returncode == subprocess.run([ordinary]).returncode == 42


def check_multiblock_loop(compiler, root):
    source, exe, ordinary, meta, sidecar = (
        root / name for name in ("multiblock.ir", "multiblock", "plain-loop", "multiblock.map", "multiblock.loops")
    )
    fixture = Path("tests/ir/multiblock_loop.ir").read_text()
    observer = """global @observed bss 8, 8;
func @observe(%value: i64) -> void {
entry:
  %symbol = addr @observed
  store volatile i64 %symbol, %value, align 8
  ret
}
"""
    large = fixture.replace("func @walk", """global @padding bss 4096, 8;
func @consume(%value: byval(4096, 8)) -> void {
entry:
  ret
}
func @walk""").replace("%b: i64) -> i64", "%b: i64, %callback: ptr, %data: ptr) -> i64").replace(
        "  %trace = alloc", "  %callback = addr @consume\n  %data = addr @padding\n  %trace = alloc").replace(
        ", 2, 7)", ", 2, 7, %callback, %data)")
    copy = "  icall void %callback(byval(4096, 8) %data)\n"
    # The ordinary condition reaches forward across the small body. After
    # rotation its backward displacement also spans the head.
    cases = (
        ("rotate", fixture, True),
        ("early exit", fixture.replace("store volatile i64 %trace, %two, align 8\n  br latch(%left, %second, %first)",
                                       "store volatile i64 %trace, %two, align 8\n  br exit").replace(
                                           "%bad_four = cmp ne i64 %four, 2", "%bad_four = cmp ne i64 %four, 7"), None),
        ("body side entry", fixture.replace("ret 99", "br latch(%n, %a, %b)").replace(
            "%bad_skip = cmp ne i64 %skip, 99", "%bad_skip = cmp ne i64 %skip, 2"), None),
        ("symbol relocation", fixture.replace("func @walk", observer + "func @walk").replace(
            "  %prior = load", "  call void @observe(%left)\n  %prior = load"), False),
        ("within range", large.replace("  %again = cmp", copy * 72 + "  %again = cmp"), True),
        ("past range", large.replace("  %again = cmp", copy * 320 + "  %again = cmp"), False),
    )
    for name, contents, moved in cases:
        source.write_text(contents)
        command = [compiler, "--input=ir", "--emit=exe", source]
        run(*command, "-O1", f"--meta-map={meta}", "-o", ordinary)
        run(*command, "-O1", f"--loop-map={sidecar}", "-o", exe)
        image = exe.read_bytes()
        assert image == ordinary.read_bytes(), name
        rows = loop_rows(sidecar, image)
        key = b"walk", 1, "multiblock_loop.ir"
        if moved is None:
            assert not rows, name
        else:
            assert list(rows) == [key], name
            entry, first, head, end = rows[key]
            base, code = text_section(image, "vma")
            origins = read_map(meta.read_text(), image, LINUX, "vma", "multiblock_loop.ir", module=source)
            assert end == min(row[0] for row in origins if row[5] == 33), name
            if moved:
                assert entry <= first - 4 < first < head < end, name
                jump = int.from_bytes(code[first - base - 4:first - base], "little")
                assert jump & 0xfc000000 == 0x14000000 and first - 4 + 4 * (jump & 0x03ffffff) == head
                backedge = int.from_bytes(code[end - base - 4:end - base], "little")
                assert backedge & 0xff000010 == 0x54000000
                displacement = ((backedge >> 5) & 0x7ffff) - 0x80000
                assert end - 4 + 4 * displacement == first, name
            else:
                assert entry <= first == head < end, name

        if sys.platform == "linux" and platform.machine() == "aarch64":
            run(exe)
            run(*command, "-O0", "-o", ordinary)
            run(ordinary)
        if sys.platform == "darwin" and platform.machine() == "arm64":
            source.write_text(contents.replace(LINUX, MAC, 1))
            for opt in ("-O0", "-O1"):
                run(*command, opt, "-o", exe)
                run(exe)


def check_manifest_loops(compiler, root):
    source, padding, manifest, exe, sidecar, stats, cache, samples, output = (
        root / name for name in ("loop-source.ccx", "pad.ccx", "loops.build", "manifest.exe", "manifest.map", "stats",
                                 "loop-cache", "manifest.samples", "manifest.feedback"))
    source.write_text(LOOPS)
    padding.write_text('module profile.a_padding; extern "C" int padding(void) { return 7; }\n')
    manifest.write_text(f"target targets/{LINUX}.target\nmodule profile.a_padding {padding}\n"
                        f"module profile.loops {source}\nentry profile.loops\nlink profile.a_padding\n")
    command = compiler, "build", manifest, "-O1", f"--stats={stats}", "-o", exe

    def build(option, cached=True):
        args = (f"--cache-dir={cache}",) if cached else ()
        run(*command, f"--{option}={sidecar}", *args)
        return exe.read_bytes(), sidecar.read_bytes(), stats.read_text().splitlines()

    ordinary_image, ordinary_map, ordinary_stats = build("meta-map")
    assert "generated 2" in ordinary_stats and "reused 0" in ordinary_stats
    image, original_map, cold = build("loop-map")
    assert image == ordinary_image and original_map != ordinary_map
    assert "generated 2" in cold and "reused 0" in cold
    rows = loop_rows(sidecar, image, manifest)
    warm_image, warm_map, warm = build("loop-map")
    assert (warm_image, warm_map) == (image, original_map)
    assert "generated 0" in warm and "reused 2" in warm
    ordinary_warm_image, ordinary_warm_map, ordinary_warm = build("meta-map")
    assert (ordinary_warm_image, ordinary_warm_map) == (ordinary_image, ordinary_map)
    assert "generated 0" in ordinary_warm and "reused 2" in ordinary_warm

    padding.write_text('module profile.a_padding; static volatile int sink = 0;\n'
                       'extern "C" int padding(void) { sink = 7; return sink; }\n')
    moved_image, moved_map, mixed = build("loop-map")
    assert "generated 1" in mixed and "reused 1" in mixed
    moved = loop_rows(sidecar, moved_image, manifest)
    shift = elf_symbol(moved_image, b"walk")[0] - elf_symbol(image, b"walk")[0]
    assert shift > 0 and moved == {key: tuple(address + shift for address in span) for key, span in rows.items()}
    uncached_image, uncached_map, _ = build("loop-map", cached=False)
    assert (uncached_image, uncached_map) == (moved_image, moved_map)

    entry, _, head, _ = moved[b"walk", 3, str(source)]
    _, _, later, _ = moved[b"walk", 8, str(source)]
    loop_samples(samples, moved_image, [(entry, 13), (head, 17), (later, 19)])
    run(sys.executable, "tools/profile_feedback.py", exe, sidecar, samples, "-o", output)
    path, symbol = os.fsencode(source).hex(), b"walk".hex()
    assert output.read_text().splitlines()[3:] == [f'loop x"{path}" x"{symbol}" 3 13 17',
                                                   f'loop x"{path}" x"{symbol}" 8 0 19']
    lines = sidecar.read_text().splitlines()
    last_object = next(line for line in reversed(lines) if line.startswith("object "))
    _, origin, size, _ = last_object.split()
    base, text = text_section(moved_image, "vma")
    assert int(origin) + int(size) + 4 <= base + len(text)
    last_loop = lines[-1].split()
    last_loop[4] = str(int(size) + 4)
    sidecar.write_text("\n".join(lines[:-1] + [" ".join(last_loop)]) + "\n")
    reject("loop map range exceeds object text", sys.executable, "tools/profile_feedback.py", exe, sidecar, samples,
           "-o", output)
    if sys.platform == "linux" and platform.machine() in ("arm64", "aarch64"):
        assert subprocess.run([exe]).returncode == 42



def check_manifest_alignment(compiler, root, parted=False):
    root.mkdir()
    source, padding, manifest, requests, exe, sidecar, stats, cache = (
        root / name for name in ("loops.ccx", "pad.ccx", "loops.build", "requests", "program", "sidecar", "stats", "cache"))
    source.write_text(LOOPS)
    plain_padding = 'module profile.a_padding; extern "C" int padding(void) { return 7; }\n'
    padding.write_text(plain_padding)
    loops = f"module profile.loops {source}\n"
    if parted:
        # The loops live in a module part, whose path keys the requests.
        head = root / "head.ccx"
        head.write_text("module profile.loops;\n")
        loops = f"module profile.loops {head}\nmodule-part profile.loops {source}\n"
    manifest.write_text(f"target targets/{LINUX}.target\nmodule profile.a_padding {padding}\n"
                        f"{loops}entry profile.loops\nlink profile.a_padding\n")
    command = compiler, "build", manifest
    request_flag = f"--loop-align={requests}"
    header = f"ccx-loop-align 1\ntarget {LINUX}\n"

    def request(*ordinals):
        return header + "".join(f'loop x"{os.fsencode(source).hex()}" x"{b"walk".hex()}" {ordinal}\n'
                                for ordinal in ordinals)

    def build(*, select=True, mapped="loop-map", cached=True, optimization="-O1", reuse=None):
        flags = (request_flag,) if select else ()
        if mapped:
            flags += (f"--{mapped}={sidecar}",)
        if cached:
            flags += (f"--cache-dir={cache}",)
        run(*command, optimization, "-o", exe, f"--stats={stats}", *flags)
        if reuse is not None:
            report = stats.read_text().splitlines()
            assert f"reused {reuse}" in report and f"generated {2 - reuse}" in report, report
        if sys.platform == "linux" and platform.machine() in ("arm64", "aarch64"):
            assert subprocess.run([exe]).returncode == 42
        return exe.read_bytes(), sidecar.read_bytes() if mapped else b""

    ordinary = build(select=False, reuse=0)
    ordinary_rows = loop_rows(sidecar, ordinary[0], manifest)
    early, later = (b"walk", 3, str(source)), (b"walk", 8, str(source))
    assert ordinary_rows[early][2] % 16 and ordinary_rows[later][2] % 16
    ordinary_entries = set(cache.glob("*.o"))

    requests.write_text(request(8))
    aligned = build(cached=False)
    rows = loop_rows(sidecar, aligned[0], manifest)
    assert rows[later][2] % 16 == 0 and rows[early][2] % 16
    assert aligned != ordinary
    shift = rows[later][2] - ordinary_rows[later][2]
    assert shift > 0
    assert all(rows[key] == tuple(address + shift for address in ordinary_rows[key]) for key in (early, later))
    # Choosing the later header only moves the function. In particular it keeps
    # the first loop's rotated entry jump and the later loop's ordinary code.
    old_base, old_text = text_section(ordinary[0], "vma")
    new_base, new_text = text_section(aligned[0], "vma")
    start, end = ordinary_rows[early][0], ordinary_rows[later][3]
    assert old_text[start - old_base:end - old_base] == new_text[start + shift - new_base:end + shift - new_base]
    assert build(reuse=1) == aligned
    aligned_entry, = set(cache.glob("*.o")) - ordinary_entries
    assert build(reuse=2) == aligned
    assert build(mapped=None, reuse=0)[0] == aligned[0]
    assert build(mapped=None, reuse=2)[0] == aligned[0]
    mapped = build(mapped="meta-map", cached=False)
    assert mapped[0] == aligned[0] and mapped[1] != aligned[1]
    assert build(mapped="meta-map", reuse=0) == mapped
    assert build(mapped="meta-map", reuse=2) == mapped

    # A malformed paired record with an otherwise valid checksum is a cache miss.
    record = bytearray(aligned_entry.read_bytes())
    trailer = len(record) - 16 - 3 * 32
    pair = int.from_bytes(record[trailer:trailer + 8], "little")
    pair += int.from_bytes(record[trailer + 8:trailer + 16], "little")
    assert int.from_bytes(record[pair:pair + 8], "little") > 0
    def check_bad_pair(damaged):
        damaged[-32:] = hashlib.sha256(damaged[:-32]).digest()
        aligned_entry.write_bytes(damaged)
        assert build(reuse=1) == aligned
        assert build(reuse=2) == aligned

    bad_size = record.copy()
    bad_size[pair:pair + 8] = len(record).to_bytes(8, "little")
    check_bad_pair(bad_size)
    alternative = pair + 16
    assert int.from_bytes(record[alternative + 20:alternative + 24], "little") == 1
    record[alternative + 20:alternative + 24] = bytes(4)
    check_bad_pair(record)

    # Change a different object to force re-selection on a hit for the paired
    # loop object. The relocated pointer is used as a value, never dereferenced.
    padding.write_text('module profile.a_padding; static char bytes[2] = {65, 66};\n'
                       'static char *volatile anchor = bytes - 1;\n'
                       'extern "C" int padding(void) { return anchor != nullptr ? 7 : 6; }\n')
    fallback = build(reuse=1)
    assert fallback == build(select=False, cached=False) and fallback != aligned
    assert fallback == build(reuse=2)
    assert build(mapped="meta-map", cached=False) == build(select=False, mapped="meta-map", cached=False)
    padding.write_text(plain_padding)
    assert build(reuse=2) == aligned

    requests.write_text(request(3, 8))
    first = build(reuse=1)
    first_rows = loop_rows(sidecar, first[0], manifest)
    assert first_rows[early][2] % 16 == 0 and first_rows[later][2] % 16
    requests.write_text(request(999))
    assert build(reuse=1) == ordinary and build(reuse=2) == ordinary
    requests.write_text(request(8))
    assert build(optimization="-O0", reuse=0) == build(select=False, optimization="-O0", reuse=2)

    original = request(8)
    requests.write_text(original + original.splitlines()[-1] + "\n")
    reject("keys must be sorted and unique", *command, "-O1", request_flag, "-o", exe)
    requests.write_text(original.replace(LINUX, MAC))
    reject("target does not match", *command, "-O1", request_flag, "-o", exe)
    requests.write_text(original)
    reject("requires hosted AArch64", *command, "--emit=obj", request_flag, "-o", exe)
    alias = root / "alias"
    os.link(requests, alias)
    reject("output path matches input", *command, request_flag, f"--stats={alias}", "-o", exe)
    assert requests.read_text() == original
    aligned_entry.unlink()
    os.link(requests, aligned_entry)
    reject("output path matches input", *command, "-O1", request_flag, f"--loop-map={sidecar}",
           f"--cache-dir={cache}", "-o", exe)
    assert requests.samefile(aligned_entry) and requests.read_text() == original


def main(compiler):
    with tempfile.TemporaryDirectory(prefix="ccx-profile-") as tmp:
        root = Path(tmp)
        check_source(compiler, root / "macho", MAC)
        files = check_source(compiler, root / "linux", LINUX)
        check_source(compiler, root / "pe", WINDOWS)
        check_inputs(compiler, root, files)
        check_group_offsets(compiler, root, files[0])
        check_loop_ranges(compiler, root)
        check_multiblock_loop(compiler, root)
        check_manifest_loops(compiler, root)
        check_manifest_alignment(compiler, root / "alignment")
        check_manifest_alignment(compiler, root / "parted-alignment", parted=True)


if __name__ == "__main__":
    main(sys.argv[1])
