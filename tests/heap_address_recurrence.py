"""Check loop-carried raw addresses and equivalent checked accesses after heap hoisting."""

from pathlib import Path
import re
import sys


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


def check(ir):
    for name in ("raw_alone", "raw_after_heap", "raw_after_heap_no_read"):
        assert has_pointer_recurrence(function(ir, name)), f"{name} does not advance its raw pointer on the backedge"
    for name in ("call_first", "call_after"):
        body = function(ir, name)
        assert body.count(" = heap.at ") == 1 and "@__ccx_heap_alive(" not in body, (
            f"{name} should retain its per-access check"
        )


if __name__ == "__main__":
    check(Path(sys.argv[1]).read_text())
