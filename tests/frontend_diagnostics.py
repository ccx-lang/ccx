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
    ("raw_escape", MODULE.encode() + b"int '\x1B' = 1;\n",
     r"2:5: expected identifier: '\x1B'"),
    ("invalid_utf8_detail", MODULE.encode() + b"int '\xE2' = 1;\n",
     r"2:5: expected identifier: '\xE2'"),
    ("assertion_newline", MODULE + r'static_assert(0, "first\nsecond");' + "\n",
     r"2:1: static assertion failed: first\nsecond"),
    ("c1_control", MODULE + 'static_assert(0, "\u0085");\n',
     r"2:1: static assertion failed: \u0085"),
    ("bidi_control", MODULE + 'static_assert(0, "\u202E");\n',
     r"2:1: static assertion failed: \u202E"),
    ("del", MODULE + 'static_assert(0, "\x7F");\n',
     r"2:1: static assertion failed: \x7F"),
    ("literal_backslash", MODULE + r'static_assert(0, "中文\tname\\n\r");' + "\n",
     r"2:1: static assertion failed: 中文\tname\n\x0D"),
    ("malformed_detail", MODULE + r'static_assert(0, "\xED\xA0\x80\xF0\x9F");' + "\n",
     r"2:1: static assertion failed: \xED\xA0\x80\xF0\x9F"),
    ("long_detail", MODULE + 'static_assert(0, "' + r"中文🙂\t\x1B" * 512 + '");\n',
     "2:1: static assertion failed: " + r"中文🙂\t\x1B" * 512),
    ("pointer_to_int", MODULE + 'int main(void) { char *p = "x"; int n = p; return n; }\n',
     "2:37: incompatible C types: expected int, found char *"),
    ("wrong_struct_argument", MODULE + "struct A { int value; };\nstruct B { int value; };\n"
     "int f(struct A *a);\nint main(void) { struct B b; return f(&b); }\n",
     "5:37: incompatible C types: expected struct A *, found struct B *"),
    ("void_initializer", MODULE + "void f(void);\nint main(void) { int n = f(); return n; }\n",
     "3:22: incompatible C types: expected int, found void"),
    ("pointer_integer_equality", MODULE + "int main(void) { int *p = nullptr; return p == 1; }\n",
     "2:45: incompatible C types: int * and int"),
    ("incompatible_pointer_equality", MODULE + "int main(void) { int a = 0; char c = 0; return &a == &c; }\n",
     "2:51: incompatible pointer operands: int * and char *"),
    ("incompatible_conditional", MODULE + 'int main(void) { int a = 1; char *s = "x"; return a ? s : a; }\n',
     "2:53: unsupported conditional operands: char * and int"),
    ("typedef_assignment", MODULE + "typedef char *Text;\ntypedef Text Alias;\n"
     'int main(void) { int n = 0; Alias p = "x"; n = p; return n; }\n',
     "4:46: incompatible C types: expected int, found char *"),
    ("incompatible_return", MODULE + 'int main(void) { char *p = "x"; return p; }\n',
     "2:33: incompatible C types: expected int, found char *"),
    ("unsupported_comparison", MODULE + "int main(void) { return nullptr < nullptr; }\n",
     "2:33: unsupported comparison operand types: < between nullptr and nullptr"),
    ("pointer_subtraction", MODULE + "int main(void) { int a = 0; char c = 0; return &a - &c; }\n",
     "2:51: pointer subtraction requires compatible element types: int * and char *"),
    ("static_type_mismatch", MODULE + "int invalid = (int *)nullptr == (int)(bool)nullptr;\n"
     "int main(void) { return invalid; }\n", "2:30: incompatible C types"),
    ("static_invalid_relational", MODULE + "int invalid = nullptr < nullptr;\n"
     "int main(void) { return invalid; }\n", "2:23: unsupported comparison operand types: <"),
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
            path.write_bytes(source.encode("utf-8") if isinstance(source, str) else source)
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
