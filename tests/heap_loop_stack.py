"""Check the stack accesses in the managed matrix multiply's inner loop."""

from pathlib import Path
import struct
import sys

from meta_map import read_map, text_section


def check_stack(object_path, sidecar, target, source):
    image = object_path.read_bytes()
    _, text = text_section(image, "text")
    rows = read_map(sidecar.read_text(), image, target, "text", source)
    spans = [(start, end) for start, end, _, name, *_ in rows
             if name == b"ccx.module.tests.heap_loop_hoist.matmul_heap"]
    assert spans, (target, "missing matmul_heap")
    first, end = min(start for start, _ in spans), max(end for _, end in spans)
    words = [word for (word,) in struct.iter_unpack("<I", text[first:end])]
    loops = []
    for index, word in enumerate(words):
        if word & 0xFE000000 != 0x16000000:  # B with a negative imm26
            continue
        head = index + (word & 0x03FFFFFF) - 0x04000000
        if head < 0:
            continue
        loop = words[head:index + 1]
        if any(word & 0xFC000000 == 0x94000000 or word & 0xFFFFFC1F == 0xD63F0000 for word in loop):
            continue
        product = any(word & 0xFFE00000 == 0x1B000000 for word in loop)  # 32-bit MUL or MADD
        store = any(word & 0xFFC00000 in (0xB8000000, 0xB9000000) and ((word >> 5) & 31) < 29
                    for word in loop)
        if product and store:
            loops.append(loop)
    assert loops, (target, "missing call-free multiply loop")
    shortest = min(map(len, loops))
    inner, = [loop for loop in loops if len(loop) == shortest]
    # AArch64 load/store encodings put the base register in bits 9:5.
    stack = sum(word & 0x0A000000 == 0x08000000 and ((word >> 5) & 31) in (29, 31) for word in inner)
    assert stack <= 1, f"{target} matmul_heap inner loop has {stack} stack accesses, expected at most 1"


if __name__ == "__main__":
    image, sidecar, target, source = sys.argv[1:]
    check_stack(Path(image), Path(sidecar), target, Path(source))
