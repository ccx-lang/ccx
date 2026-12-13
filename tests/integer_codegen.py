#!/usr/bin/env python3
"""Check the instruction and stack-access counts of selected integer loops."""

from pathlib import Path
import re
import subprocess
import sys
import tempfile


# The inclusive loop region begins at the backward branch's destination.
COUNTS = {
    "aarch64-linux-lp64": {"matmul": (48, 34), "sieve": (43, 29)},
    "aarch64-macos-lp64": {"matmul": (13, 0), "sieve": (11, 0)},
    "riscv64-linux-lp64": {"matmul": (45, 34), "sieve": (41, 29)},
    "x86-64-linux-lp64": {"matmul": (55, 34), "sieve": (48, 29)},
}

SYMBOL = re.compile(r"^[0-9a-f]+ <([^>]+)>:$")
INSTRUCTION = re.compile(r"^\s*([0-9a-f]+):\s+(\S+)\s*(.*)$")
BRANCH_TARGET = re.compile(r"(?:^|,\s*)0x([0-9a-f]+) <")
ARM_SP = re.compile(r"\[(sp|x29)\b")
X86_SP = re.compile(r"\([^)]*%(rsp|rbp)\b")
X86_STORE = re.compile(r",\s*(?:-?0x[0-9a-f]+)?\(")


def function_instructions(disassembly, name):
    body = []
    inside = False
    for line in disassembly.splitlines():
        symbol = SYMBOL.fullmatch(line)
        if symbol:
            if inside:
                break
            inside = symbol[1].lstrip("_") == f"ccx.module.benchmarks.integer.{name}"
            continue
        if inside and (instruction := INSTRUCTION.fullmatch(line)):
            body.append((int(instruction[1], 16), instruction[2], instruction[3]))
    if not body:
        raise ValueError(f"{name} symbol missing from object disassembly")
    return body


def innermost_loop(body, matches, name):
    indices = {address: index for index, (address, _, _) in enumerate(body)}
    regions = []
    for index, (address, opcode, operands) in enumerate(body):
        if opcode in {"bl", "jal", "jalr"} or not opcode.startswith(("b", "cb", "tb", "j")):
            continue
        match = BRANCH_TARGET.search(operands)
        if not match:
            continue
        destination = int(match[1], 16)
        if destination >= address or destination not in indices:
            continue
        region = body[indices[destination]:index + 1]
        if any(matches(*row) for row in region):
            regions.append(region)
    if not regions:
        raise ValueError(f"could not find a back edge for {name}")
    shortest = min(map(len, regions))
    inner = [region for region in regions if len(region) == shortest]
    if len(inner) != 1:
        raise ValueError(f"expected a unique innermost loop for {name}")
    return inner[0]


def product_loop(body):
    # The matrix-fill and checksum loops use 64-bit multiplication.
    def product(_address, opcode, operands):
        return opcode in {"imull", "mulw"} or (opcode in {"mul", "madd"} and operands.startswith("w"))

    return innermost_loop(body, product, "matmul")


def marking_loop(body):
    # The first byte store fills the array, and the second marks a composite.
    stores = [address for address, opcode, operands in body
              if opcode in {"strb", "sb"} or (opcode == "movb" and X86_STORE.search(operands))]
    if len(stores) != 2:
        raise ValueError("expected two byte stores in sieve")
    return innermost_loop(body, lambda address, _opcode, _operands: address == stores[1], "sieve")


def uses_stack(target, opcode, operands):
    if target.startswith("aarch64-"):
        return opcode.startswith(("ld", "st")) and bool(ARM_SP.search(operands))
    if target.startswith("riscv64-"):
        return "(sp)" in operands
    return opcode.startswith(("push", "pop")) or (
        not opcode.startswith(("lea", "nop")) and bool(X86_SP.search(operands)))


def main(compiler, target, objdump):
    attributes = ["--mattr=+m"] if target == "riscv64-linux-lp64" else []
    with tempfile.TemporaryDirectory() as temporary:
        image = Path(temporary) / "integer.o"
        subprocess.run([compiler, "--target=" + target, "--emit=obj", "-O1",
                        "benchmarks/integer.ccx", "-o", image], check=True)
        disassembly = subprocess.check_output(
            [objdump, "-d", "--no-show-raw-insn", *attributes, image], text=True)

    for name, select in (("matmul", product_loop), ("sieve", marking_loop)):
        loop = select(function_instructions(disassembly, name))
        actual = len(loop), sum(uses_stack(target, opcode, operands) for _, opcode, operands in loop)
        expected = COUNTS[target][name]
        if actual != expected:
            raise ValueError(f"{name} loop has (instructions, stack accesses) {actual}, expected {expected}")


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[2] not in COUNTS:
        sys.exit(f"usage: {sys.argv[0]} CCX TARGET LLVM_OBJDUMP")
    try:
        main(*sys.argv[1:])
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        sys.exit(f"{sys.argv[2]}: {error}")
