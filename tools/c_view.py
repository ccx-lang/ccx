#!/usr/bin/env python3
"""Write the C view of a plain module so Clang can compile the same source as a reference.

The view blanks the module declaration and the "C" linkage specifier so source coordinates still
match. C treats an extern declaration with an initializer as a definition.
"""

import argparse
from pathlib import Path
import re

DECLARATION = re.compile(r"module [A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*;", re.ASCII)
MODULE_ONLY = re.compile(r'^[ \t]*(?:import|export|impl)\b|^[ \t]*#(?:config|test|mutate|attr)\b|::', re.M)
COMMENT_OR_LITERAL = re.compile(r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""", re.S)
C_LINKAGE = re.compile(r'\bextern\b\s*("C")')


def mask_comment_or_literal(match):
    text = match.group()
    return text if text == '"C"' else re.sub(r"[^\n]", " ", text)


def c_view(text):
    first, newline, rest = text.partition("\n")
    if not DECLARATION.fullmatch(first):
        raise ValueError("the first line must be the module declaration")
    code = COMMENT_OR_LITERAL.sub(mask_comment_or_literal, rest)
    found = MODULE_ONLY.search(code)
    if found:
        line = rest.count("\n", 0, found.start()) + 2
        raise ValueError(f"line {line}: module syntax has no C view: {found.group(0).strip()}")
    view = list(rest)
    for linkage in C_LINKAGE.finditer(code):
        start, end = linkage.span(1)
        view[start:end] = " " * (end - start)
    return newline + "".join(view)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        view = c_view(args.module.read_text())
    except ValueError as error:
        parser.exit(1, f"{args.module}: {error}\n")
    args.output.write_text(view)


if __name__ == "__main__":
    main()
