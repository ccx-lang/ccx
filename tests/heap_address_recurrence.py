"""Check the target's raw address lowering and preserved checks after heap hoisting."""

from pathlib import Path
import re
import struct
import sys

from meta_map import read_map, text_section
from rare_inner_spills import branch_target


RAW_FUNCTIONS = ("raw_alone", "raw_after_heap", "raw_after_heap_no_read")

def function(ir, name):
    body, = re.findall(rf"^local func @[^\n]*\.{name}\([^\n]+\{{\n(.*?)^\}}$", ir, re.MULTILINE | re.DOTALL)
    return body


def has_pointer_recurrence(body):
    for header in re.finditer(r"^([\w.]+)\(([^\n)]*)\)[^\n]*:\n", body, re.MULTILINE):
        label, parameters = header.groups()
        for index, param in enumerate(parameters.split(", ")):
            if not param.endswith(": ptr"):
                continue
            pointer = re.escape(param.removesuffix(": ptr"))
            for block in re.findall(r"^[\w.]+[^\n]*:\n((?:  .*\n)+)", body, re.MULTILINE):
                if not re.search(rf"^  %[\w.]+ = load i32 {pointer}, align 4$", block, re.MULTILINE):
                    continue
                step = re.search(rf"^  (%[\w.]+) = ptradd {pointer}, 4$", block, re.MULTILINE)
                edge = re.search(rf"^  br {re.escape(label)}\(([^\n]+)\)$", block, re.MULTILINE)
                if step and edge and edge[1].split(", ")[index] == step[1]:
                    return True
    return False


def check(ir, without_indexed=False):
    expect_recurrence = without_indexed or not ir.splitlines()[1].startswith("target aarch64-")
    for name in RAW_FUNCTIONS:
        assert has_pointer_recurrence(function(ir, name)) == expect_recurrence, (
            f"{name} should " + ("advance its raw pointer" if expect_recurrence else "keep its scaled index")
        )
    for name in ("call_first", "call_after"):
        body = function(ir, name)
        assert body.count(" = heap.at ") == 1 and "@__ccx_heap_alive(" not in body, (
            f"{name} should retain its per-access check"
        )


def check_indexed(image_path, sidecar, target, source):
    image = image_path.read_bytes()
    _, text = text_section(image, "text")
    lines = source.read_text().splitlines()
    loads = dict.fromkeys(RAW_FUNCTIONS, 0)
    for first, end, _, symbol, _, line, _ in read_map(sidecar.read_text(), image, target, "text", source):
        name = symbol.decode().rsplit(".", 1)[-1]
        if name not in loads or "p[i]" not in lines[line - 1]:
            continue
        # LDRSW (register offset), with the 32-bit element scale.
        loads[name] += sum(word & 0xFFE0FC00 == 0xB8A07800
                           for (word,) in struct.iter_unpack("<I", text[first:end]))
    assert all(count == 1 for count in loads.values()), (target, loads)


def check_trap_accesses(image_path, sidecar, target, source):
    image = image_path.read_bytes()
    _, text = text_section(image, "text")
    lines = source.read_text().splitlines()
    rows = read_map(sidecar.read_text(), image, target, "text", source)

    def instructions(name, snippet):
        symbol = f"ccx.module.benchmarks.trap_paths.{name}".encode()
        return [(address, struct.unpack_from("<I", text, address)[0])
                for first, end, _, function, _, line, _ in rows
                if function == symbol and snippet in lines[line - 1]
                for address in range(first, end, 4)]

    logged_budget = 14 if target == "aarch64-macos-lp64" else 16
    for name, expected, budget in (("logged", 2, logged_budget), ("stored", 1, 0)):
        guard, = (address for address, word in instructions(name, "if (x > reps")
                  if word & 0xFF000010 == 0x54000000)
        latch, head = min((address, branch_target(word, address, 26))
                          for address, word in instructions(name, "k < n")
                          if word & 0xFC000000 == 0x14000000 and branch_target(word, address, 26) < guard < address)
        words = [word for word, in struct.iter_unpack("<I", text[head:latch + 4])]
        indexed = sum(word & 0xFFE0FC00 == 0xB8A07800 for word in words)
        stack = sum(word & 0x0A000000 == 0x08000000 and ((word >> 5) & 31) in (29, 31) for word in words)
        assert indexed == expected, f"{target} {name} has {indexed} indexed loads, expected {expected}"
        assert stack <= budget, f"{target} {name} has {stack} stack accesses, expected at most {budget}"


if __name__ == "__main__":
    if sys.argv[1] in ("--indexed", "--trap-accesses"):
        _, check_kind, image, sidecar, target, source = sys.argv
        check_native = check_indexed if check_kind == "--indexed" else check_trap_accesses
        check_native(Path(image), Path(sidecar), target, Path(source))
    else:
        check(Path(sys.argv[1]).read_text(), sys.argv[2:] == ["--without-indexed"])
