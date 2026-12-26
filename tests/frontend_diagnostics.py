#!/usr/bin/env python3
"""Check the full diagnostic bytes and locations for module source errors."""

from pathlib import Path
import subprocess
import sys
import tempfile


MODULE = "module diagnostics;\n"
CASES = (
    ("fullwidth_semicolon", MODULE + "int main(void) { return 0； }\n",
     "2:26: unexpected character: U+FF1B"),
    ("curly_quotes", MODULE + "int main(void) { const char *s = “x”; return 0; }\n",
     "2:34: unexpected character: U+201C"),
    ("unicode_name", MODULE + "int main(void) { int 数量 = 1; return 0; }\n",
     "2:22: unexpected character: U+6570"),
    ("nonbreaking_space", MODULE + "int main(void) {\u00A0return 0; }\n",
     "2:17: unexpected character: U+00A0"),
    ("bom", "\uFEFF" + MODULE + "int main(void) { return 0; }\n",
     "1:1: unexpected character: U+FEFF"),
    ("at_sign", MODULE + "int main(void) { int a = 3 @ 4; return a; }\n",
     "2:28: unexpected character: @"),
    ("expression_eof", MODULE + "int main(void) { return\n",
     "3:1: unexpected end of file"),
    ("not_a_function", MODULE + "int main(void) { int count = 3; return count(1); }\n",
     "2:45: called expression is not a function"),
    ("identifier_eof", "module\n", "2:1: unexpected end of file"),
    ("module_directive_eof", MODULE + "#", "2:2: unexpected end of file"),
    ("function_attribute_eof", MODULE + "#attr[", "2:7: unexpected end of file"),
    ("not_a_function_pointer", MODULE + "int main(void) { int *pointer = nullptr; return pointer(1); }\n",
     "2:56: called pointer does not point to a function"),
    ("multibyte_character_literal", MODULE + "int main(void) { return 'é'; }\n",
     "2:25: multi-byte character constants are not supported"),
)

VALID = r"""module diagnostics;
/* “注释”；  */
int main(void)
{
    const char *text = "“字符串”； ";
    // The same punctuation is valid inside literals.
    return text[0] ? '@' : '\xE2';
}
"""


def compile_module(compiler, source, output):
    return subprocess.run([compiler, "--target=aarch64-macos-lp64", "--emit=ir", source, "-o", output],
                          capture_output=True, timeout=15)


def main(compiler):
    failed = False
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        for label, source, diagnostic in CASES:
            path = root / f"{label}.ccx"
            output = path.with_suffix(".ir")
            path.write_bytes(source.encode("utf-8"))
            result = compile_module(compiler, path, output)
            expected = f"{path}:{diagnostic}\n".encode()
            if result.returncode != 1 or result.stderr != expected or output.exists():
                print(f"{label}: expected {expected!r}, got exit {result.returncode} and {result.stderr!r}",
                      file=sys.stderr)
                failed = True

        path = root / "comments_and_literals.ccx"
        output = path.with_suffix(".ir")
        path.write_bytes(VALID.encode("utf-8"))
        result = compile_module(compiler, path, output)
        if result.returncode or not output.is_file() or not output.stat().st_size:
            print(f"comments_and_literals: expected IR, got exit {result.returncode} and {result.stderr!r}",
                  file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]).resolve()))
