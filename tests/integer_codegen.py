#!/usr/bin/env python3
"""Check the instruction and stack-access counts of selected integer loops."""

from collections import Counter
from pathlib import Path
import re
import subprocess
import sys
import tempfile


# The inclusive loop region begins at the backward branch's destination.
COUNTS = {
    "aarch64-linux-lp64": {
        "fib": (41, 6), "sieve": (5, 0), "matmul": (13, 0), "collatz": (26, 0), "sort": (6, 0),
        "hashmap": (10, 0), "mandelbrot": (27, 0), "particles": (15, 0), "vm": (251, 5),
    },
    "aarch64-macos-lp64": {
        "fib": (25, 4), "sieve": (5, 0), "matmul": (13, 0), "collatz": (26, 0), "sort": (6, 0),
        "hashmap": (10, 0), "mandelbrot": (24, 0), "particles": (11, 0), "vm": (237, 3),
    },
    "riscv64-linux-lp64": {
        "fib": (40, 26), "sieve": (27, 17), "matmul": (45, 34), "collatz": (59, 33), "sort": (24, 18),
        "hashmap": (36, 22), "mandelbrot": (70, 43), "particles": (31, 16), "vm": (476, 261),
    },
    "x86-64-linux-lp64": {
        "fib": (40, 6), "sieve": (32, 13), "matmul": (49, 27), "collatz": (73, 36), "sort": (25, 14),
        "hashmap": (39, 18), "mandelbrot": (88, 44), "particles": (26, 12), "vm": (547, 205),
    },
}

SYMBOL = re.compile(r"^[0-9a-f]+ <([^>]+)>:$")
INSTRUCTION = re.compile(r"^\s*([0-9a-f]+):\s+(\S+)\s*(.*)$")
BRANCH_TARGET = re.compile(r"(?:^|,\s*)0x([0-9a-f]+) <")
ARM_SP = re.compile(r"\[(sp|x29)\b")
X86_SP = re.compile(r"\([^)]*%(rsp|rbp)\b")
NEGATIVE_ONE = re.compile(r"(?<!\S)\$?-(?:0x)?1(?=,|\s|$)")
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


def backward_edges(body):
    indices = {address: index for index, (address, _, _) in enumerate(body)}
    for index, (address, opcode, operands) in enumerate(body):
        if opcode in {"bl", "jal", "jalr"} or not opcode.startswith(("b", "cb", "tb", "j")):
            continue
        match = BRANCH_TARGET.search(operands)
        if not match:
            continue
        destination = int(match[1], 16)
        if destination >= address or destination not in indices:
            continue
        yield indices[destination], index


def innermost_loop(body, matches, name):
    regions = [body[start:end + 1] for start, end in backward_edges(body)]
    regions = [region for region in regions if matches(region)]
    if not regions:
        raise ValueError(f"could not find a back edge for {name}")
    shortest = min(map(len, regions))
    inner = [region for region in regions if len(region) == shortest]
    if len(inner) != 1:
        raise ValueError(f"expected a unique innermost loop for {name}")
    return inner[0]


def product_loop(body):
    # The matrix-fill and checksum loops use 64-bit multiplication.
    def product(region):
        return any(op in {"imull", "mulw"} or (op in {"mul", "madd"} and args.startswith("w"))
                   for _, op, args in region)

    return innermost_loop(body, product, "matmul")


def marking_loop(body):
    # The first byte store fills the array, and the second marks a composite.
    stores = [address for address, opcode, operands in body
              if opcode in {"strb", "sb"} or (opcode == "movb" and X86_STORE.search(operands))]
    if len(stores) != 2:
        raise ValueError("expected two byte stores in sieve")
    return innermost_loop(body, lambda region: region[0][0] <= stores[1] <= region[-1][0], "sieve")


def recursive_body(body):
    if any(backward_edges(body)) or sum(op in {"bl", "call", "callq", "jal", "jalr"} for _, op, _ in body) != 2:
        raise ValueError("expected two recursive calls in fib")
    return body


def parity_loop(body):
    return innermost_loop(body, lambda region: any(op.startswith(("lsr", "srl", "shr"))
                                                  for _, op, _ in region), "collatz")


def partition_loop(body):
    # The right pivot scan combines an unsigned key comparison with index decrement.
    def right_scan(region):
        opcodes = {op for _, op, _ in region}
        decrement = opcodes & {"sub", "subq"} or any(
            op in {"addi", "addq"} and NEGATIVE_ONE.search(operands) for _, op, operands in region
        )
        return bool(opcodes & {"b.lo", "b.hs", "cset", "setb", "sltu"}) and bool(decrement)

    return innermost_loop(body, right_scan, "quicksort")


def probing_loop(body):
    # A collision advances and masks the slot. The i64 table scale can be in the load.
    def masks_slot(region):
        opcodes = {op for _, op, _ in region}
        scales_slot = opcodes & {"mul", "imulq"} or any(
            op == "ldr" and re.search(r"lsl #(?:0x)?3\]", operands) for _, op, operands in region
        )
        return bool(opcodes & {"and", "andq"}) and bool(scales_slot)

    # Select the first probing loop, for insertion. The later lookup loop may
    # have the same shape and instruction count after integer parameter cleanup.
    for start, end in backward_edges(body):
        region = body[start:end + 1]
        if masks_slot(region):
            return region
    raise ValueError("could not find the insertion probe loop in hashmap")


def escape_loop(body):
    # An iteration rescales both squares and the cross product in Q24.
    def rescales(region):
        return sum(op.startswith(("asr", "sra", "sar")) for _, op, _ in region) >= 3

    return innermost_loop(body, rescales, "mandelbrot")


def particle_loop(body):
    # The update loop makes one method call. Initialization makes four RNG calls.
    def one_call(region):
        return sum(op in {"bl", "call", "callq", "jal", "jalr"} for _, op, _ in region) == 1

    return innermost_loop(body, one_call, "particles")


def dispatch_region(body):
    # Each switch case returns to the shared instruction fetch. Count the dispatch
    # and all handlers, including the halt path, after that fetch.
    headers = Counter(start for start, _ in backward_edges(body)).most_common(2)
    if not headers or headers[0][1] < 2 or (len(headers) > 1 and headers[0][1] == headers[1][1]):
        raise ValueError("expected a shared vm dispatch loop")
    return body[headers[0][0]:]


WORKLOADS = {
    "fib": ("fib", recursive_body),
    "sieve": ("sieve", marking_loop),
    "matmul": ("matmul", product_loop),
    "collatz": ("collatz", parity_loop),
    "sort": ("quicksort", partition_loop),
    "hashmap": ("hashmap", probing_loop),
    "mandelbrot": ("mandelbrot", escape_loop),
    "particles": ("particles", particle_loop),
    "vm": ("vm", dispatch_region),
}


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

    for name, (symbol, select) in WORKLOADS.items():
        loop = select(function_instructions(disassembly, symbol))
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
