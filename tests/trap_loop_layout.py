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

NATIVE_TEXT_LIMIT = 8 * 1024 * 1024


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
            head = branch_target(back, latch, 26)
            hot_loop = [word for (word,) in struct.iter_unpack("<I", text[head:latch])]
            for address, word in zip(range(head, latch, 4), hot_loop):
                assert word & 0xFC000000 != 0x14000000, (target, hex(address))
                if word & 0xFF000010 == 0x54000000:
                    assert not head <= branch_target(word, address, 19) <= latch, (target, hex(address))
            stack = sum(word & 0x0A000000 == 0x08000000 and ((word >> 5) & 31) in (29, 31)
                        for word in hot_loop)
            redundant = sum(store & 0xFFC003E0 == 0xF90003E0 and store ^ load == 0x00400000
                            for store, load in zip(hot_loop, hot_loop[1:]))
            assert redundant == 0, f"{target} stored reloads {redundant} values immediately after spilling them"
            budget = 4 if target == "aarch64-macos-lp64" else 6
            assert stack <= budget, f"{target} stored hot loop has {stack} stack accesses, expected at most {budget}"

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


def native_text_filler(calls, stores):
    call = "  icall void %callback(byval(4096, 8) %data)\n"
    store = "  store volatile i64 %p, %value, align 8\n"
    functions = ""
    for i in range(6):
        functions += (f"func @fill{i}(%callback: ptr, %data: ptr) -> void {{\nentry:\n"
                      + call * (calls // 6 + (i < calls % 6)) + "  ret\n}\n")
    return functions + "func @tail(%p: ptr, %value: i64) -> void {\nentry:\n" + store * stores + "  ret\n}\n"


def capacity_shape(emit, first_batch):
    base_size = emit(first_batch, 1)
    next_size = emit(first_batch + 6, 1)
    call_width = (next_size - base_size) // 6
    calls = first_batch + (NATIVE_TEXT_LIMIT - base_size) // call_width
    remaining = NATIVE_TEXT_LIMIT - base_size - (calls - first_batch) * call_width
    assert remaining % 4 == 0
    return calls, 1 + remaining // 4


def check_single_capacity(compiler, target, root):
    source, image = (root / f"trap-capacity.{suffix}" for suffix in ("ir", "bin"))
    call = "  icall void %callback(byval(4096, 8) %data)\n"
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
        source.write_text(ir + native_text_filler(calls, stores))
        subprocess.run([compiler, "--input=ir", "-O1", "--emit=bin", source, "-o", image], check=True)
        return image.stat().st_size

    calls, stores = capacity_shape(lambda calls, stores: emit(calls, stores, ordinary=True), 1500)
    assert emit(calls, stores, ordinary=True) == NATIVE_TEXT_LIMIT
    ordinary = image.read_bytes()
    assert emit(calls, stores, ordinary=False) == NATIVE_TEXT_LIMIT
    assert image.read_bytes() == ordinary


def check_split_capacity(compiler, root):
    source, image = (root / f"split-capacity.{suffix}" for suffix in ("ir", "o"))
    program = Path("tests/ir/rare_inner_rotation.ir").read_text()
    header, delimiter, body = program.partition("\nfunc ")
    record, subject_marker, rest = body.partition("\nfunc @subject(")
    subject, main_marker, main = rest.partition("\nfunc @main(")
    assert delimiter and subject_marker and main_marker

    def emit(calls, stores):
        filler = native_text_filler(calls, stores) if calls else ""
        # Place the candidate last so the trial itself crosses the buffer bound.
        source.write_text(header + "\n" + filler + delimiter + record + main_marker + main + subject_marker + subject)
        subprocess.run([compiler, "--input=ir", "-O1", "--emit=obj", source, "-o", image], check=True)
        return len(text_section(image.read_bytes(), "text")[1])

    size = emit(0, 0)
    assert size <= 524, f"split rotation fixture has {size} text bytes, expected at most 524"
    calls, stores = capacity_shape(emit, 1820)
    assert emit(calls, stores) == NATIVE_TEXT_LIMIT


def check_execution(optimised, unoptimised, runner):
    def checksum(reps, logged):
        s0 = s1 = s2 = s3 = s4 = s5 = 0
        for r in range(reps):
            for k in range(4096):
                x = ((k * 31) & 1023) + r
                if logged:
                    y = ((k * 11 + 3) & 1023) ^ r
                    s0 += x * y
                    s1 += x ^ s0
                    s2 += y + s1
                    s3 += s2 * x
                    s4 += s3 ^ y
                    s5 += s4 + s0
                else:
                    s0 += x * 3
                    s1 += x ^ s0
                    s2 += s1 * x
                    s3 += s2 ^ s0
        value = (s0 ^ s1 ^ s2 ^ s3 ^ s4 ^ s5) & ((1 << 64) - 1)
        return value.to_bytes(8, "little")

    trap = (-signal.SIGTRAP, 128 + signal.SIGTRAP)
    cases = [([], (0,), bytes(8))]
    for name in ("log", "store"):
        cases += [([name], (0,), checksum(1, name == "log")),
                  ([name, "repeat"], (0,), checksum(3, name == "log")),
                  ([name, "trap"], trap, b"bad\n" if name == "log" else b"")]
    for image in (unoptimised, optimised):
        for args, expected, diagnostic in cases:
            run = subprocess.run([*runner, image, *args], capture_output=True, timeout=15)
            assert run.returncode in expected and run.stdout == diagnostic, (
                image, args, run.returncode, run.stdout, run.stderr
            )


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
            check_split_capacity(sys.argv[1], Path(sys.argv[3]))
