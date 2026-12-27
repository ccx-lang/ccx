#!/usr/bin/env python3
"""Check target, artifact and diagnostic parity for constant array bounds."""

from pathlib import Path
import subprocess
import sys


TARGETS = (
    "riscv64-linux-lp64", "aarch64-linux-lp64", "x86-64-linux-lp64",
    "aarch64-macos-lp64", "x86-64-macos-lp64",
)
DIAGNOSTIC = "array subscript is out of bounds"
MODULE = "module tests.constant_array_bounds;"
POSITIVE = Path("tests/language/constant_array_bounds.ccx")

# Each @ marks the first character of the diagnostic location and is removed.
CASES = {
    "end_read": "int main(void) { int a[4] = {}; return a[@4]; }",
    "negative": "int main(void) { int a[4] = {}; return a[@-1]; }",
    "write": "int main(void) { int a[4] = {}; a[@10] = 1; return 0; }",
    "past_read": "int main(void) { int a[4] = {}; return *(a + @10); }",
    "end_deref": "int main(void) { int a[4] = {}; return *(a + @4); }",
    "end_subscript": "int main(void) { int a[4] = {}; return (a + 4)[@0]; }",
    "backwards_subscript": "int main(void) { int a[4] = {}; return (a + 4)[@-5]; }",
    "end_address_deref": "int main(void) { int a[4] = {}; return *&a[@4]; }",
    "past_address": "int main(void) { int a[4] = {}; return &a[@5] == a; }",
    "past_add": "int main(void) { int a[4] = {}; return a + @5 == a; }",
    "past_swapped_add": "int main(void) { int a[4] = {}; return @5 + a == a; }",
    "compound_offset": "int main(void) { int a[4] = {}; return a + @2 * 3 == a; }",
    "enum_offset": "enum { N = 5 }; int main(void) { int a[4] = {}; return a + @N == a; }",
    "enum_swapped_offset": "enum { N = 5 }; int main(void) { int a[4] = {}; return @N + a == a; }",
    "enum_swapped_subscript": "enum { N = 5 }; int main(void) { int a[4] = {}; return @N[a]; }",
    "imported_enum": "import tests.bounds_limits as limits;\n"
                     "int main(void) { int a[4] = {}; return a + @limits::LIMIT == a; }",
    "before_subtract": "int main(void) { int a[4] = {}; return a - @1 == a; }",
    "unsigned_high": "int main(void) { int a[4] = {}; return a[@9223372036854775808ULL]; }",
    "unsigned_subtract": "int main(void) { int a[4] = {}; return a - @18446744073709551615ULL == a; }",
    "single": "int main(void) { int a[1] = {}; return a[@1]; }",
    "constant_expression": "enum { N = 1 }; int main(void) { int a[4] = {};"
                           "return a[@N + (int)sizeof(int) - 1]; }",
    "inner_row": "int main(void) { int m[2][3] = {}; return m[0][@3]; }",
    "outer_row": "int main(void) { int m[2][3] = {}; int *r = m[@2]; return r[0]; }",
    "row_address": "int main(void) { int m[2][3] = {}; return &m[@2][0] == m[0]; }",
    "two_one_past_indexes": "int main(void) { int m[2][3] = {}; return &m[@2][3] == m[0]; }",
    "address_scope": "int main(void) { int a[4] = {}; (void)&a[0]; return a[@4]; }",
    "global": "int g[4]; int main(void) { return g[@4]; }",
    "block_static": "int main(void) { static int a[4]; return a[@4]; }",
    "struct_field": "struct S { int a[4]; }; int main(void) { struct S s = {}; return s.a[@4]; }",
    "union_field": "union U { int a[4]; }; int main(void) { union U u = {}; return u.a[@4]; }",
    "element_field": "struct S { int n; }; int main(void) { struct S s[4] = {}; return s[@4].n; }",
    "field_address": "struct S { int n; }; int main(void) { struct S s[4] = {}; return &s[@4].n == &s[0].n; }",
    "pointer_case": "int main(void) { int a[4] = {}; int (*p)[4] = &a; return (*p)[@9]; }",
    "string_case": 'int main(void) { return "abc"[@9]; }',
    "static_index": "int g[4]; static int *p = &g[@9]; int main(void) { return p == g; }",
    "static_negative": "int g[4]; static int *p = &g[@-1]; int main(void) { return p == g; }",
    "static_add": "int g[4]; static int *p = g + @9; int main(void) { return p == g; }",
    "static_final": "int g[4]; static int *p = g + 9 - @4; int main(void) { return p == g; }",
    "static_unsigned": "int g[4]; static int *p = &g[@9223372036854775808ULL];"
                       "int main(void) { return p == g; }",
    "static_carry": "int g[4]; static int *p = g + 9223372036854775807LL + 9223372036854775807LL + @2;"
                    "int main(void) { return p == g; }",
    "selected_arm": "int main(void) { int a[4] = {}; return 1 ? a[@4] : 0; }",
    "selected_constant_comparison": "int main(void) { int a[4] = {};"
                                    "if ((sizeof(long) == 8 ? 64 : 32) == 64) return a[@4]; return 0; }",
    "selected_logical_comparison": "int main(void) { int a[4] = {};"
                                   "if ((1 && 1) == true) return a[@4]; return 0; }",
    "selected_arithmetic": "int main(void) { int a[4] = {};"
                           "return (1 ? 3 : 2) - 2 ? a[@4] : 0; }",
    "selected_converted_value": "int main(void) { int a[4] = {};"
                                "return (long)(1 || 0) > 0 && a[@4]; }",
    "selected_case": "int main(void) { int a[4] = {};"
                     "switch (1 ? 2 : 1) { case 2: return a[@4]; default: return 0; } }",
    "selected_logical_case": "int main(void) { int a[4] = {};"
                             "switch (1 || 0) { case 1: return a[@4]; default: return 0; } }",
    "variable_condition": "int main(void) { int a[4] = {}; int z = 3;"
                          "if ((0 && z) == 1) return a[@4]; return 0; }",
    "reachable_label": "int main(void) { int a[4] = {}; goto used;"
                       " if (0) { used: return a[@4]; } return 0; }",
}


def compile_case(ccx, arguments, output, diagnostic):
    header = output.with_name(output.name + ".deps.h")
    output.unlink(missing_ok=True)
    header.unlink(missing_ok=True)
    result = subprocess.run([ccx, *arguments, "-o", output], capture_output=True, timeout=30)
    expected = 1 if diagnostic else 0
    if (result.returncode != expected or output.exists() != (diagnostic is None)
            or (diagnostic and (header.exists() or result.stderr != diagnostic.encode()))):
        sys.exit(f"{arguments}: expected {diagnostic or 'an output file'}, "
                 f"got status {result.returncode}, stderr {result.stderr!r}")


def run(ccx, directory):
    directory.mkdir()
    manifest = directory / "bounds.build"
    limits = directory / "limits.ccx"
    limits.write_text("module tests.bounds_limits;\nexport enum { LIMIT = 5 };\n")
    for target in TARGETS:
        for name, marked in (*CASES.items(), ("positive", None)):
            imported = name == "imported_enum"
            if marked:
                source = directory / f"{name}.ccx"
                before, _, after = marked.partition("@")
                source.write_text(f"{MODULE}\n{before}{after}\n")
                line = before.count("\n") + 2
                column = len(before.rsplit("\n", 1)[-1]) + 1
                diagnostic = f"{source}:{line}:{column}: {DIAGNOSTIC}\n"
                input_path = source
            else:
                diagnostic = None
                input_path = POSITIVE
            dependencies = f"module tests.bounds_limits {limits}\n" if imported else ""
            manifest.write_text(f"target targets/{target}.target\n{dependencies}"
                                f"module tests.constant_array_bounds {input_path}\n"
                                "entry tests.constant_array_bounds\n")
            cli = [f"--target={target}", input_path]
            build = ["build", manifest]
            if not imported:
                compile_case(ccx, [*cli, "--emit=ir"], directory / f"{target}.ir", diagnostic)
            compile_case(ccx, [*build, "--emit=host-c"], directory / f"{target}.c", diagnostic)
            for opt in ("O0", "O1"):
                executable = build if imported else [*cli, "--emit=exe"]
                compile_case(ccx, [*executable, f"-{opt}"],
                             directory / f"{target}-{opt}", diagnostic)
                compile_case(ccx, [*build, f"-{opt}", "--emit=obj"],
                             directory / f"{target}-{opt}.o", diagnostic)


if __name__ == "__main__":
    run(sys.argv[1], Path(sys.argv[2]).resolve())
