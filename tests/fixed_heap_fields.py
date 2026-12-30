#!/usr/bin/env python3
"""Check automatic heap-field allocation, diagnostics, and module caching."""

import argparse
from pathlib import Path
import re
import resource
import signal
import subprocess
import tempfile


def run(command, status=0):
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    accepted = (status,) if isinstance(status, int) else status
    if result.returncode not in accepted:
        raise SystemExit(
            f"{command}: expected status {accepted}, got {result.returncode}\n"
            f"{result.stdout}{result.stderr}"
        )
    return result.stderr


def write_manifest(path, target, program, extra_modules=()):
    clear = "runtime/heap_clear_darwin.ccx" if "-macos-" in target else "runtime/heap_clear.ccx"
    modules = [
        f"target targets/{target}.target",
        "module runtime.managed_heap runtime/managed_heap.ccx",
        f"module runtime.heap_clear {clear}",
        "module runtime.heap_abi runtime/heap_abi.ccx",
        "module tests.fixed_heap_allocator tests/language/fixed_heap_allocator.ccx",
        "link tests.fixed_heap_allocator",
    ]
    modules.extend(f"module {module} {source}" for module, source in extra_modules)
    modules.extend([
        f"module tests.fixed_heap_fields {program}",
        "link runtime.heap_abi",
        "entry tests.fixed_heap_fields",
    ])
    path.write_text("\n".join(modules) + "\n")


def check_diagnostics(ccx, target, directory):
    source = directory / "declaration.ccx"
    output = directory / "diagnostic.ir"
    incomplete = "fixed heap field requires a complete element type; use [] for a reference: "
    rejected = [
        ("struct Item { heap Item loop[2]; };", incomplete + "loop"),
        ("struct A; struct B { heap A parent[2]; }; struct A { heap B children[2]; };",
         incomplete + "parent"),
        ("struct A; struct C { heap A parent[2]; }; struct B { heap C children[2]; };"
         " struct A { heap B children[2]; };", incomplete + "parent"),
        ("struct A; struct B { heap A parent[2]; }; struct A { struct B nested; };",
         incomplete + "parent"),
        ("struct Value { heap int data[0]; };",
         "fixed heap field requires a positive integer bound: data"),
        ("struct Value { heap int data[-1]; };",
         "fixed heap field requires a positive integer bound: data"),
        ("extern int n; struct Value { heap int data[n]; };",
         "expected integer constant expression: n"),
        ("struct Value { heap int data[9223372036854775808ULL]; };",
         "fixed heap field allocation size is out of range: data"),
        ("struct Value { weak heap int data[2]; };",
         "weak heap field cannot allocate storage: data"),
        ("union Value { heap int data[2]; };", "union cannot contain a managed field: data"),
        ("struct M { heap int get[2](void); int v; };",
         "write [] before the function name for a heap return"),
        ("struct M { heap int get[](void); int v; };",
         "write [] before the function name for a heap return"),
        ("struct Value { heap int data[2][3]; };",
         "heap field cannot have more than one array dimension: data"),
        ("struct Value { heap int data[2]; };"
         " export int main(void) { struct Value value = {{}}; return !value.data; }",
         "omit the fixed heap field to allocate it or use nullptr to leave it empty: data"),
        ("struct Value { heap int data[2]; };"
         " export void write(heap const Value value) { value.data[0] = 1; }",
         "assignment requires a modifiable lvalue"),
        ("struct Value { heap int data[2]; }; export int main(void) {"
         " struct Value value; value.data = int[4]; return value.data[4]; }",
         "heap subscript is out of bounds"),
    ]
    command = [ccx, f"--target={target}", "--emit=ir", source, "-o", output]
    for declaration, expected in rejected:
        source.write_text(f"module tests.fixed_heap_diagnostic;\n{declaration}\n")
        diagnostic = run(command, 1)
        if expected not in diagnostic or output.exists():
            raise SystemExit(f"{declaration}: expected {expected!r}, got {diagnostic!r}")
    source.write_text(
        "module tests.fixed_heap_diagnostic;\n"
        "struct A; struct B { heap A group[]; heap A single; };\n"
        "struct A { heap B group[]; heap A single; };\n"
        "struct Value { heap int data[1 + 2]; };\n"
        "static int read(heap Value value) { return value.data[0]; }\n"
        "export int read_const(heap const Value value) { return read(value); }\n"
    )
    run(command)


def check_cache(ccx, target, directory, runner):
    owner = directory / "provider.ccx"
    worker = directory / "worker.ccx"
    use = directory / "importer.ccx"
    manifest = directory / "cache.build"
    worker.write_text(
        "module tests.fixed_heap_worker;\n"
        "import tests.fixed_heap_provider as provider;\n"
        "export int child_size(void) {\n"
        "    struct provider::Owner peer;\n"
        "    return span_size(peer.children[0].data);\n"
        "}\n"
    )
    use.write_text(
        "module tests.fixed_heap_fields;\n"
        "import tests.fixed_heap_provider as provider;\n"
        "import tests.fixed_heap_worker as worker;\n"
        "export int main(void) {\n"
        "    int count;\n"
        "    {\n"
        "        struct provider::Owner object;\n"
        "        object.children[0].data[0] = 19;\n"
        "        if (object.children[0].data[0] != 19) return 1;\n"
        "        count = span_size(object.children);\n"
        "    }\n"
        "    return count * 10 + worker::child_size();\n"
        "}\n"
    )
    write_manifest(manifest, target, use, [
        ("tests.fixed_heap_provider", owner),
        ("tests.fixed_heap_worker", worker),
    ])
    for count, child_count in ((2, 2), (3, 2), (3, 3)):
        owner.write_text(
            "module tests.fixed_heap_provider;\n"
            f"struct Child {{ heap int data[{child_count}]; }};\n"
            f"export struct Owner {{ heap Child children[{count}]; }};\n"
        )
        images = []
        for warm in (False, True):
            image = directory / "cached"
            stats = directory / "cache.stats"
            run([ccx, "build", manifest, "-O1", f"--cache-dir={directory / 'cache'}",
                 f"--stats={stats}", "-o", image])
            run([*runner, image], count * 10 + child_count)
            stats_rows = stats.read_text().splitlines()
            for module in ("tests.fixed_heap_fields", "tests.fixed_heap_worker"):
                reused = f"module {module} reused" in stats_rows
                if reused != warm:
                    raise SystemExit(
                        f"Unexpected reuse of {module} for lengths {count}, {child_count}, warm={warm}"
                    )
            images.append(image.read_bytes())
        if images[0] != images[1]:
            raise SystemExit(f"Cold and warm images differ for lengths {count}, {child_count}")


def check_size(ccx, target, directory):
    source = directory / "nested.ccx"
    output = directory / "nested.ir"
    for depth in (2, 6):
        records = ["module tests.fixed_heap_depth;", "struct N0 { heap int data[2]; };"]
        for i in range(1, depth):
            records.append(f"struct N{i} {{ heap N{i-1} left[2]; heap N{i-1} right[2]; }};")
        records.append(f"export int main(void) {{ struct N{depth-1} root; return span_size(root.left); }}")
        source.write_text("\n".join(records) + "\n")
        run([ccx, f"--target={target}", "--emit=ir", source, "-o", output])
        helpers = re.findall(r"func @ccx\.heap\.init\.\d+\.\d+[^\n]*\{\n([^}]*)\}", output.read_text())
        allocations = sum(body.count("heap.allocate") for body in helpers)
        if len(helpers) != depth or allocations != 2 * depth - 1:
            raise SystemExit(f"{depth} layers produced {len(helpers)} helpers and {allocations} allocations")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ccx")
    parser.add_argument("target")
    parser.add_argument("--clang", default="")
    parser.add_argument("--arch")
    args = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    runner = ["/usr/bin/arch", f"-{args.arch}"] if args.arch else []
    with tempfile.TemporaryDirectory(prefix="ccx-fixed-heap-fields-") as tmp:
        directory = Path(tmp)
        check_diagnostics(args.ccx, args.target, directory)
        check_size(args.ccx, args.target, directory)
        manifest = directory / "fields.build"
        write_manifest(manifest, args.target, "tests/language/fixed_heap_fields.ccx")
        for level in ("-O0", "-O1"):
            binary = directory / f"fields{level}"
            run([args.ccx, "build", manifest, level, "-o", binary])
            run([*runner, binary])
            for arguments in (("variable",), ("explicit", "null"), ("failed", "child", "allocation")):
                run([*runner, binary, *arguments], (-signal.SIGILL, -signal.SIGTRAP))
        if args.clang:
            source = directory / "fields.c"
            binary = directory / "fields-host"
            run([args.ccx, "build", manifest, "--emit=host-c", "-o", source])
            architecture = ["-arch", args.arch] if args.arch else []
            run([args.clang, *architecture, "-std=c11", "-O2", "-Wall", "-Wextra", "-Wpedantic",
                 "-Werror", source, "-o", binary])
            run([*runner, binary])
        check_cache(args.ccx, args.target, directory, runner)


if __name__ == "__main__":
    main()
