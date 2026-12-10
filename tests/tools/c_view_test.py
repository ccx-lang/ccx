#!/usr/bin/env python3
"""Check the C view that lets Clang compile a plain module as a reference."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from c_view import c_view


class CViewTest(unittest.TestCase):
    def test_blanks_module_line(self):
        self.assertEqual(c_view("module tests.view;\nint main(void) { return 42; }\n"),
                         "\nint main(void) { return 42; }\n")

    def test_requires_module_line(self):
        for text in ("int main(void) { return 0; }\n", "module tests.view; int x;\n", "// module a;\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                c_view(text)

    def test_rejects_module_syntax(self):
        for line in ("import target.layout as layout;", "export int x;",
                     "impl Box { int get(void) { return 0; } }", "#config[target.os == \"linux\"]",
                     "#test", "#mutate[compare]", "#attr[noreturn]", "int x = layout::CHAR_BIT;"):
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, "^line 3: "):
                c_view(f"module tests.view;\n\n{line}\n")

    def test_maps_c_linkage(self):
        module = ('module tests.view;\nextern "C" int f(int);\nextern "C" int value;\n'
                  'extern "C" int g(void) { return f(value = 1); }\nextern "C" long marker = 7;\n'
                  'extern "C" int *first = &value, *last = &value;\n')
        self.assertEqual(c_view(module), "\nextern     int f(int);\nextern     int value;\n"
                                         "extern     int g(void) { return f(value = 1); }\n"
                                         "extern     long marker = 7;\n"
                                         "extern     int *first = &value, *last = &value;\n")

    def test_preserves_comments_literals_and_columns(self):
        body = ('/* extern "C" int ignored;\nimport target.layout as layout;\n*/\n'
                'static const char text[] = "x::y \\"quoted\\""; // x::y\n'
                'extern /* C binding */ "C" const char *f(void) { return text; }\n')
        view = c_view("module tests.view;\n" + body)
        self.assertEqual(view, "\n" + body.replace('*/ "C" const', '*/     const'))
        self.assertEqual(view.splitlines()[-1].index("return"), body.splitlines()[-1].index("return"))

    def test_command_writes_view(self):
        with tempfile.TemporaryDirectory() as directory:
            module, view = Path(directory) / "view.ccx", Path(directory) / "view.c"
            module.write_text("module tests.view;\nint main(void) { return 0; }\n")
            subprocess.run([sys.executable, ROOT / "tools/c_view.py", module, view], check=True)
            self.assertEqual(view.read_text(), "\nint main(void) { return 0; }\n")
            module.write_text("int main(void) { return 0; }\n")
            result = subprocess.run([sys.executable, ROOT / "tools/c_view.py", module, view],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("the first line must be the module declaration", result.stderr)


if __name__ == "__main__":
    unittest.main()
