"""Verify that an AArch64 hot path falls through a guard with side-effecting traps."""

from pathlib import Path
import os
import shutil
import signal
import struct
import subprocess
import sys

from meta_map import read_map, text_section
from rare_inner_spills import branch_target


def mapped_code(compiler, target, root, fixture):
    source = Path("tests/language") / f"{fixture}.ccx"
    image, sidecar = (root / f"{fixture}.{suffix}" for suffix in ("o", "map"))
    subprocess.run([compiler, f"--target={target}", "-O1", "--emit=obj",
                    f"--meta-map={sidecar}", source, "-o", image], check=True)
    contents = image.read_bytes()
    _, text = text_section(contents, "text")
    rows = read_map(sidecar.read_text(), contents, target, "text", source)
    lines = source.read_text().splitlines()

    def instructions(name, snippet):
        symbol = f"ccx.module.tests.{fixture}.{name}".encode()
        return [(address, struct.unpack_from("<I", text, address)[0])
                for first, end, _, function, _, line, _ in rows
                if function == symbol and snippet in lines[line - 1]
                for address in range(first, end, 4)]

    return image, text, instructions


def check_layout(compiler, target, root):
    image, text, instructions = mapped_code(compiler, target, root, "trap_loop_layout")
    for name, effect in (("logged", "write(1"), ("stored", "sink = x")):
        (guard, word), = [(address, word) for address, word in instructions(name, "if (x > limit)")
                          if word & 0xFF000010 == 0x54000000]
        hot = instructions(name, "s0 +=")[0][0]
        cold, cold_word = instructions(name, effect)[0]
        assert guard + 4 == hot, f"{target} {name} guard does not fall through to its hot arm"
        assert branch_target(word, guard, 19) == cold
        (latch, back), = [(address, word) for address, word in instructions(name, "++k")
                          if hot < address < cold and word & 0xFC000000 == 0x14000000]
        assert branch_target(back, latch, 26) < guard < hot < latch < cold
        assert any(word == 0xD4200000 for _, word in instructions(name, "unreachable"))

        if name == "stored":
            # Both instructions in the store address pair belong to the cold arm.
            assert cold_word & 0x9F000000 == 0x90000000
            assert struct.unpack_from("<I", text, cold + 4)[0] & 0xFF000000 == 0x91000000
            objdump = os.environ.get("CCX_LLVM_OBJDUMP") or shutil.which("llvm-objdump")
            if objdump:
                disassembly = subprocess.check_output([objdump, "-r", image], text=True)
                relocations = {int(row.split()[0], 16): row for row in disassembly.splitlines()
                               if "trap_loop_layout.sink" in row}
                assert any(kind in relocations[cold] for kind in ("PAGE21", "ADR_PREL_PG_HI21"))
                assert any(kind in relocations[cold + 4] for kind in ("PAGEOFF12", "ADD_ABS_LO12_NC"))


def check_single_layout(compiler, target, root):
    _, text, instructions = mapped_code(compiler, target, root, "single_loop_trap_layout")
    cases = {
        "stored": (("if (x > reps", "s0 +=", "sink = x"),),
        "then_hot": (("if (x <= reps", "s0 +=", "sink = x"),),
        "two_guards": (("if (x > reps", "s0 +=", "sink = x"), ("if (s0 ==", "s1 +=", "sink = s0")),
        "logged": (("if (x > reps", "s0 +=", "write(1"),),
    }
    for name, guards in cases.items():
        hot_addresses = []
        cold_addresses = []
        for guard, hot, cold in guards:
            (address, word), = [item for item in instructions(name, guard) if item[1] & 0xFF000010 == 0x54000000]
            hot_address = instructions(name, hot)[0][0]
            cold_address = instructions(name, cold)[0][0]
            assert address + 4 == hot_address, f"{target} {name} {guard} does not fall through to its hot arm"
            assert branch_target(word, address, 19) == cold_address
            hot_addresses.append(hot_address)
            cold_addresses.append(cold_address)
        (latch, back), = [(address, word) for address, word in instructions(name, "++k")
                          if word & 0xFC000000 == 0x14000000]
        head = branch_target(back, latch, 26)
        assert head < min(hot_addresses) <= max(hot_addresses) < latch < min(cold_addresses)
        jumps = [at for at in range(head, latch + 4, 4) if struct.unpack_from("<I", text, at)[0] & 0xFC000000 == 0x14000000]
        assert jumps == [latch], (target, name, jumps)
        assert any(word == 0xD4200000 for _, word in instructions(name, "unreachable"))


def check_aligned_prefix(compiler, root):
    source = Path("tests/language/trap_prefix_alignment.ccx")
    manifest, image, sidecar = (root / f"trap-prefix.{suffix}" for suffix in ("build", "exe", "map"))
    manifest.write_text(f"target targets/aarch64-macos-lp64.target\n"
                        f"module tests.trap_prefix_alignment {source}\nentry tests.trap_prefix_alignment\n")
    subprocess.run([compiler, "build", manifest, "-O1", f"--meta-map={sidecar}", "-o", image], check=True)
    base, text = text_section(image.read_bytes(), "vma")
    lines = source.read_text().splitlines()
    instructions = []
    for row in sidecar.read_text().splitlines()[6:]:
        fields = row.split()
        if fields[0] == "object":
            offset = int(fields[1])
        elif bytes.fromhex(fields[3]) == b"prefix":
            first, end, _, _, _, _, line, _ = fields
            instructions += [(at, struct.unpack_from("<I", text, at - base)[0], lines[int(line) - 1])
                             for at in range(offset + int(first), offset + int(end), 4)]
    (latch, back), = [(at, word) for at, word, line in instructions
                      if "while (more" in line and word & 0xFC000000 == 0x14000000]
    head = branch_target(back, latch, 26)
    assert latch + 4 - head == 64 and head % 64 == 0, (head, latch)
    (guard, word), = [(at, word) for at, word, line in instructions
                      if "if (x > limit)" in line and word & 0xFF000010 == 0x54000000]
    hot = next(at for at, _, line in instructions if "h = h * 3 + x" in line)
    cold = next(at for at, _, line in instructions if "sink = x" in line)
    assert guard + 4 == hot and branch_target(word, guard, 19) == cold


def check_single_capacity(compiler, target, root):
    source, image = (root / f"trap-capacity.{suffix}" for suffix in ("ir", "bin"))
    call = "  icall void %callback(byval(4096, 8) %data)\n"
    store = "  store volatile i64 %p, %value, align 8\n"
    limit = 8 * 1024 * 1024
    program = f"""ir 1
target {target}

func @guarded(%n: i64, %limit: i64, %callback: ptr, %data: ptr, %sink: ptr) -> i64 {{
entry:
  br head(0)
head(%i: i64):
  %more = cmp lt.u i64 %i, %n
  cbr i32 %more, guard, exit
guard:
  %bad = cmp lt.u i64 %limit, %i
  cbr i32 %bad, trap, work
trap:
  store volatile i64 %sink, %i, align 8
  unreachable
work:
{call * 320}  %next = add.wrap.i64 %i, 1
  br head(%next)
exit:
  ret %i
}}
"""

    def emit(calls, stores, ordinary):
        # Prefer the adjacent trap to calibrate the ordinary branch layout.
        ir = program.replace("trap, work", "trap, work !hint.prob(9:1)") if ordinary else program
        for i in range(6):
            ir += (f"func @fill{i}(%callback: ptr, %data: ptr) -> void {{\nentry:\n"
                   + call * (calls // 6 + (i < calls % 6)) + "  ret\n}\n")
        ir += "func @tail(%p: ptr, %value: i64) -> void {\nentry:\n" + store * stores + "  ret\n}\n"
        source.write_text(ir)
        subprocess.run([compiler, "--input=ir", "-O1", "--emit=bin", source, "-o", image], check=True)
        return image.stat().st_size

    first_batch = 1500
    base_size = emit(first_batch, 1, ordinary=True)
    next_size = emit(first_batch + 6, 1, ordinary=True)
    call_width = (next_size - base_size) // 6
    calls = first_batch + (limit - base_size) // call_width
    remaining = limit - base_size - (calls - first_batch) * call_width
    assert remaining % 4 == 0
    stores = 1 + remaining // 4
    assert emit(calls, stores, ordinary=True) == limit
    ordinary = image.read_bytes()
    assert emit(calls, stores, ordinary=False) == limit
    assert image.read_bytes() == ordinary


def check_execution(optimised, unoptimised, runner):
    for args in ([], ["log"], ["store"], ["log", "trap"], ["store", "trap"]):
        references = []
        for image in (unoptimised, optimised):
            run = subprocess.run([*runner, image, *args], capture_output=True, timeout=15)
            references.append((run.returncode, run.stdout))
        assert references[0] == references[1], (args, references)
        status, stdout = references[1]
        if len(args) == 2:
            assert status in (-signal.SIGTRAP, 128 + signal.SIGTRAP), (args, status)
            assert stdout == (b"bad\n" if args[0] == "log" else b"")
        else:
            assert 0 <= status < 64 and not stdout
            if not args:
                assert status == 0


def check_single_execution(optimised, unoptimised, runner):
    def checksum(reps):
        s0 = s1 = 0
        for raw in (1, 2, 3, 4):
            x = raw + reps
            s0 += x * 3
            s1 += x ^ s0
        return (s0 ^ s1) & 63

    names = ("stored", "hot", "guards", "logged", "nested", "predecessor")
    trap = (-signal.SIGTRAP, 128 + signal.SIGTRAP)
    cases = [([name], (checksum(0 if name == "nested" else 1),), b"") for name in names]
    cases += [([name, "zero"], (0,), b"") for name in names]
    cases += [([name, "trap"], trap, b"bad\n" if name == "logged" else b"") for name in names]
    cases += [(["guards", "within"], trap, b""), (["predecessor", "early"], trap, b"")]
    for image in (unoptimised, optimised):
        for args, expected, diagnostic in cases:
            run = subprocess.run([*runner, image, *args], capture_output=True, timeout=15)
            # User-mode emulators can report the terminating signal on stderr.
            assert run.returncode in expected and run.stdout == diagnostic, (
                image, args, run.returncode, run.stdout, run.stderr
            )


if __name__ == "__main__":
    if sys.argv[1] == "--execute":
        check_execution(sys.argv[2], sys.argv[3], sys.argv[4:])
    elif sys.argv[1] == "--execute-single":
        check_single_execution(sys.argv[2], sys.argv[3], sys.argv[4:])
    else:
        check_layout(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
        check_single_layout(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
        check_single_capacity(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
        if sys.argv[2] == "aarch64-macos-lp64":
            check_aligned_prefix(sys.argv[1], Path(sys.argv[3]))
