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


def check_layout(compiler, target, root):
    source = Path("tests/language/trap_loop_layout.ccx")
    image, sidecar = (root / name for name in ("trap-loop.o", "trap-loop.map"))
    subprocess.run([compiler, f"--target={target}", "-O1", "--emit=obj",
                    f"--meta-map={sidecar}", source, "-o", image], check=True)
    contents = image.read_bytes()
    _, text = text_section(contents, "text")
    rows = read_map(sidecar.read_text(), contents, target, "text", source)
    lines = source.read_text().splitlines()

    def instructions(name, snippet):
        symbol = f"ccx.module.tests.trap_loop_layout.{name}".encode()
        return [(address, struct.unpack_from("<I", text, address)[0])
                for first, end, _, function, _, line, _ in rows
                if function == symbol and snippet in lines[line - 1]
                for address in range(first, end, 4)]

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


if __name__ == "__main__":
    if sys.argv[1] == "--execute":
        check_execution(sys.argv[2], sys.argv[3], sys.argv[4:])
    else:
        check_layout(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
