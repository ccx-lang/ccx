"""Count stack accesses along the usual path of the gated nested loop."""

from pathlib import Path
import os
import re
import signal
import struct
import subprocess
import sys

from meta_map import read_map, text_section


def branch_target(word, address, bits):
    immediate = word & 0x03FFFFFF if bits == 26 else (word >> 5) & 0x7FFFF
    sign = 1 << (bits - 1)
    return address + 4 * ((immediate ^ sign) - sign)


def is_register_zero_branch(word):
    return word & 0x7E000000 == 0x34000000


def is_conditional_branch(word):
    return word & 0xFF000010 == 0x54000000 or is_register_zero_branch(word)


def check_path(image_path, sidecar, target, source):
    image = image_path.read_bytes()
    _, text = text_section(image, "text")
    rows = read_map(sidecar.read_text(), image, target, "text", source)
    symbol = b"ccx.module.tests.rare_inner_spills.rare_inner"
    source_lines = source.read_text().splitlines()
    middle_line, = (i for i, line in enumerate(source_lines, 1) if "k < n" in line)
    gate_line, = (i for i, line in enumerate(source_lines, 1) if "k & 63" in line)
    words_by_line = {}
    for first, end, _, name, _, line, _ in rows:
        if name == symbol:
            words_by_line.setdefault(line, []).extend(
                (addr, struct.unpack_from("<I", text, addr)[0]) for addr in range(first, end, 4)
            )
    (gate, condition), = ((addr, word) for addr, word in words_by_line[gate_line]
                          if word & 0xFF00001E == 0x54000000 or is_register_zero_branch(word))
    latch, head = min(
        (addr, branch_target(word, addr, 26))
        for addr, word in words_by_line[middle_line]
        if word & 0xFC000000 == 0x14000000 and branch_target(word, addr, 26) < gate < addr
    )
    # The usual path is nonzero. B.NE and CBNZ branch to it, while B.EQ and
    # CBZ fall through to it. B.HS exits once k reaches n.
    nonzero = condition & (1 << 24) if is_register_zero_branch(condition) else condition & 1
    common = branch_target(condition, gate, 19) if nonzero else gate + 4
    (exit_test, exit_word), = ((addr, word) for addr, word in words_by_line[middle_line]
                               if head <= addr < gate and word & 0xFF00001F == 0x54000002)
    exit_target = branch_target(exit_word, exit_test, 19)
    inner_line, = (i for i, line in enumerate(source_lines, 1) if "j < m" in line)
    inner = {addr for addr, _ in words_by_line[inner_line]}
    address = head
    visited = set()
    stack = 0
    while address != latch:
        assert head <= address < latch and address not in visited and address not in inner, address
        visited.add(address)
        word, = struct.unpack_from("<I", text, address)
        stack += word & 0x0A000000 == 0x08000000 and ((word >> 5) & 31) in (29, 31)
        if address == gate:
            address = common
        elif word & 0xFC000000 == 0x14000000:
            address = branch_target(word, address, 26)
        else:
            if is_conditional_branch(word):
                assert address == exit_test, hex(address)
            address += 4
    assert gate in visited and exit_test in visited and exit_target not in visited
    assert stack == 0, f"{target} rare_inner middle-loop path has {stack} direct stack accesses, expected zero"


def check_without_feedback(compiler, target, root):
    source = Path("tests/language/rare_inner_spills.ccx")
    short = root / "rare-inner-short.ccx"
    allocation = "heap U32 c[n * m];"
    text = source.read_text()
    assert text.count(allocation) == 1
    # The zero-iteration call still returns normally. On the first cold
    # excursion the inner loop traps on element 1 of the shortened array.
    short.write_text(text.replace(allocation, "heap U32 c[1];"))
    image, sidecar = root / "rare-no-profile.o", root / "rare-no-profile.map"
    for fixture in (source, short):
        subprocess.run([compiler, f"--target={target}", "-O1", "--emit=obj", f"--meta-map={sidecar}",
                        fixture, "-o", image], check=True)
        check_path(image, sidecar, target, fixture)


def check_feedback(compiler, target, root):
    source = Path("tests/language/rare_inner_spills.ccx")
    profile = root / "rare-inner.profile"
    image, sidecar, ir = (root / name for name in ("rare-inner.o", "rare-inner.map", "rare-inner.ir"))
    symbol = b"ccx.module.tests.rare_inner_spills.rare_inner"
    # Three outer iterations. Coverage confirmed 3 * 4096 executions of the
    # accumulators and 3 * (4096 / 64) * 8 executions of the update.
    counts = ((24, 12288), (34, 1536))
    profile.write_text(
        f'ccx-profile 1\ntarget {target}\nsha256 x"{"00" * 32}"\n'
        + "".join(f'sample x"{os.fsencode(source).hex()}" x"{symbol.hex()}" {key} {count}\n'
                  for key, count in counts)
    )
    command = (compiler, f"--target={target}", "-O1", f"--profile={profile}", source)
    subprocess.run([*command, "--emit=ir", "--ir-meta=all", "-o", ir], check=True)
    program = ir.read_text()
    blocks = {int(count): (label, body) for label, count, body in re.findall(
        r"^([\w.]+)[^\n]* !prof\.count\(uint\((\d+)\)\):\n((?:  .*\n)+)", program, re.MULTILINE
    )}
    assert blocks.keys() == {12288, 1536}, blocks.keys()
    middle_label, middle_body = blocks[12288]
    assert re.search(r" = and\.i64 [^\n]*, 63 ", middle_body), middle_body
    inner_label, inner_body = blocks[1536]
    assert " = cmp lt.u i64 " in inner_body, inner_body
    assert re.search(rf" = cmp lt\.u i64 [^\n]*, 8 [^\n]*\n  cbr [^\n]*, {inner_label}, ", program)
    subprocess.run([*command, "--emit=obj", f"--meta-map={sidecar}", "-o", image], check=True)
    check_path(image, sidecar, target, source)

    # The middle loop header receives an internal backedge as well as an
    # external entry. Override the profile on that region's only entry edge.
    middle_head = re.search(
        rf"^([\w.]+)\([^\n]*:\n  [^\n]* = cmp lt\.u i64 [^\n]*, 4096 [^\n]*\n"
        rf"  cbr [^\n]*, {middle_label}, ", program, re.MULTILINE
    )[1]
    hinted, matches = re.subn(
        rf"^(  cbr [^\n]*, {middle_head}\([^\n]*\), [^\n]*)$", r"\1 !hint.prob(0:1)",
        program, flags=re.MULTILINE
    )
    assert matches == 1, matches
    results = []
    for contents in (hinted, re.sub(r" !prof\.count\(uint\(\d+\)\)", "", hinted)):
        ir.write_text(contents)
        subprocess.run([compiler, f"--target={target}", "--input=ir", "-O1", "--emit=obj", ir, "-o", image],
                       check=True)
        results.append(image.read_bytes())
    assert results[0] == results[1], "feedback overrode an explicit cold loop entry"


def check_target_limits(compiler, target, root):
    program = Path("tests/ir/rare_inner_rotation.ir").read_text()
    rules = Path("targets/aarch64-linux-lp64.target").read_text()

    def replace(text, old, new):
        assert text.count(old) == 1, old
        return text.replace(old, new)

    if target == "aarch64-linux-lp64":
        # Give the general condition branch a 12-byte forward range. An
        # unfused exit still works with its original empty edge.
        rules = replace(rules, "insn cbz 0xb4000000 (u 5 0, s 21 2) { 0 5 0 0; 5 19 1 2; }",
                        "insn cbz 0xb4000000 (u 5 0, u 4 2) { 0 5 0 0; 5 2 1 2; }")
        program = replace(program, "target aarch64-macos-lp64", "target aarch64-linux-lp64")
        program = replace(program, "  %repeat = cmp lt.u i64 %j, 8\n  cbr i32 %repeat, body, join",
                          "  %last = and.i64 %j, 8\n  %stop = trunc i32 %last\n  cbr i32 %stop, join, body")
    else:
        # Pair saves can still preserve high registers. The scalar rules
        # only accept low registers and cannot lower the proposed spills.
        store = "insn str 0xf9000000 (u 5 0, u 5 0, u 15 3) { 0 5 0 0; 5 5 1 0; 10 12 2 3; }"
        limited = "insn limited.str 0xf9000000 (u 4 0, u 5 0, u 15 3) { 0 4 0 0; 5 5 1 0; 10 12 2 3; }"
        rules = replace(rules, store, store + "\n" + limited)
        for name in ("store", "mem.store.i64"):
            rules = replace(rules, f"rule {name} str (", f"rule {name} limited.str (")
        for name in ("aarch64-macos-lp64.target", "libsystem.imports"):
            (root / name).write_bytes((Path("targets") / name).read_bytes())

    (root / "aarch64-linux-lp64.target").write_text(rules)
    source = root / "rare-target-limits.ir"
    source.write_text(program)
    subprocess.run([compiler, f"--target-file={root / (target + '.target')}", "--input=ir", "-O1", "--emit=exe",
                    source, "-o", root / "rare-target-limits"], check=True)


if __name__ == "__main__":
    if sys.argv[1] == "--execute-trap":
        for image in sys.argv[2:4]:
            run = subprocess.run([*sys.argv[4:], image], capture_output=True, timeout=15)
            assert run.returncode in (-signal.SIGTRAP, 128 + signal.SIGTRAP) and not run.stdout, (
                image, run.returncode, run.stdout, run.stderr
            )
    else:
        compiler, target, root = sys.argv[1:]
        check_without_feedback(compiler, target, Path(root))
        check_feedback(compiler, target, Path(root))
        check_target_limits(compiler, target, Path(root))
