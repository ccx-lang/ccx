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
        ("struct Value { heap int data[][2]; };",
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


DEFAULT_BOUND_TYPES = (
    "module tests.fixed_heap_fields;\n"
    "struct Node { int tag; heap int data[4]; };\n"
    "struct Outer { int tag; struct Node child; };\n"
    "struct Two { heap int a[2]; heap int b[8]; };\n"
    "struct Side { int tag; int value; };\n"
)


def check_default_bounds(ccx, target, directory):
    cases = (
        ("local", "struct Node a; a.data[4] = 1;", 1),
        ("heap", "heap Node a; a.data[4] = 1;", 1),
        ("nested", "struct Outer a; a.child.data[4] = 1;", 1),
        ("nested-heap", "heap Outer a = {}; a.child.data[4] = 1;", 1),
        ("empty", "struct Node a = {}; a.data[4] = 1;", 1),
        ("partial", "struct Node a = {7}; a.data[4] = 1;", 1),
        ("named-partial", "struct Node a = {.tag = 7}; a.data[4] = 1;", 1),
        ("shorter", "struct Node a; a.data = int[2]; a.data[3] = 1;", 1),
        ("default-second-field", "struct Two x = {int[9]}; x.b[8] = 1;", 1),
        ("named-default-first-field", "struct Two x = {.b = int[9]}; x.a[2] = 1;", 1),
        ("global-write", "static struct Side side; struct Node a; side.value = 1; a.data[4] = 1;", 1),
        ("pointer-write", "int side, *p = &side; struct Node a; *p = 1; a.data[4] = 1;", 0),
        ("write-offset", "struct Two w; w.a = int[1]; w.b[3] = 1;", 0),
        ("block-start", "struct Node a; for (int i = 0; i < 2; ++i) {"
         " if (i) a.data[4] = 1; a.data = int[8]; }", 0),
        ("written-local", "heap int p[] = int[8]; heap Node a = {0, p}; heap Node b; a.data[4] = 1;", 0),
        ("initialized-object", "heap int p[] = int[8]; struct Node a = {0, p}; struct Node b; a.data[4] = 1;", 0),
        ("initialized-offset", "struct Outer a = {7}; a.child.data[4] = 1;", 1),
    )
    output = directory / "default-bounds.ir"
    for name, body, status in cases:
        source = directory / f"bounds-{name}.ccx"
        source.write_text(DEFAULT_BOUND_TYPES + f"export int main(void) {{ {body} return 0; }}\n")
        for level in ("-O0", "-O1"):
            output.unlink(missing_ok=True)
            diagnostic = run([ccx, f"--target={target}", level, "--emit=ir", source, "-o", output], status)
            if status and ("heap subscript is out of bounds" not in diagnostic or output.exists()):
                raise SystemExit(f"{level} {body}: expected a heap bounds diagnostic, got {diagnostic!r}")


def check_coverage_bounds(ccx, target, directory):
    source = directory / "covered-bounds.ccx"
    manifest = directory / "covered-bounds.build"
    mapping = directory / "bounds.map"
    output = directory / "covered-bounds"
    write_manifest(manifest, target, source)
    for replace, status in (("", 1), ("a.data = int[8]; ", 0)):
        body = f"struct Node a; {replace}a.data[4] = 1; return a.data[4] != 1;"
        source.write_text(DEFAULT_BOUND_TYPES + f"export int main(void) {{ {body} }}\n")
        for level in ("-O0", "-O1"):
            for flags in ([], [f"--coverage-map={mapping}"]):
                diagnostic = run([ccx, "build", manifest, level, *flags, "-o", output], status)
                if status and ("heap subscript is out of bounds" not in diagnostic or output.exists()):
                    raise SystemExit(f"{level} {flags} {body}: expected a heap bounds diagnostic, got {diagnostic!r}")
                if not status and flags and not mapping.is_file():
                    raise SystemExit(f"{level} did not produce the requested bounds coverage map")
                output.unlink(missing_ok=True)
                mapping.unlink(missing_ok=True)


def check_cache(ccx, target, directory, runner, with_alias):
    directory.mkdir()
    owner = directory / "provider.ccx"
    worker = directory / "worker.ccx"
    use = directory / "importer.ccx"
    manifest = directory / "cache.build"
    provider = "tests.fixed_heap_provider"
    worker_module = "tests.fixed_heap_worker"
    importer = "tests.fixed_heap_fields"
    modules = [(provider, owner)]
    worker_count = "0"
    if with_alias:
        modules.append((worker_module, worker))
        worker_count = "worker::child_size()"
        # Owner and Child plus these six records give the worker eight ordinals.
        # A leaked counter makes the next module's ordinals cross from 9 to 10.
        worker_records = "".join(f"struct Extra{i} {{ heap int data[1]; }};\n" for i in range(6))
        worker_objects = "".join(f"    {{ struct Extra{i} extra; }}\n" for i in range(6))
        worker.write_text(
            f"module {worker_module};\n"
            f"import {provider} as provider;\n"
            f"{worker_records}"
            "export int child_size(void) {\n"
            "    struct provider::Owner peer;\n"
            f"{worker_objects}"
            "    return span_size(peer.children[0].data);\n"
            "}\n"
        )
    cache_option = f"--cache-dir={directory / 'cache'}"
    incremental = directory / "incremental"
    fresh = directory / "fresh"
    stats = directory / "cache.stats"
    command = [ccx, "build", manifest, "-O1"]
    cases = [
        ("seed", 2, 2, 0, False, False),
        ("importer only", 2, 2, 1, True, False),
        ("provider only", 3, 2, 1, False, False),
        ("provider and importer", 3, 3, 2, False, False),
        ("warm, reversed manifest entries", 3, 3, 2, True, True),
    ]
    for label, count, child_count, bias, provider_reused, importer_reused in cases:
        child = f"struct Child {{ int q; heap int data[{child_count}]; }};"
        alias = ""
        if with_alias:
            child = f"typedef struct {{ int q; heap int data[{child_count}]; }} Child;"
            alias = "export typedef struct Owner OwnerAlias;\n"
        owner.write_text(
            f"module {provider};\n{child}\n"
            f"export struct Owner {{ heap Child children[{count}]; }};\n"
            + alias
        )
        worker_import = f"import {worker_module} as worker;\n" if with_alias else ""
        owner_type = "provider::OwnerAlias" if with_alias else "struct provider::Owner"
        use.write_text(
            f"module {importer};\n"
            f"import {provider} as provider;\n"
            f"{worker_import}"
            "struct Local { heap int own[1]; };\n"
            "export int main(void) {\n"
            "    struct Local local;\n"
            "    if (span_size(local.own) != 1) return 2;\n"
            f"    {{ heap {owner_type} group[1]; if (span_size(group) != 1) return 3; }}\n"
            f"    {owner_type} object;\n"
            "    object.children[0].data[0] = 19;\n"
            "    if (object.children[0].data[0] != 19) return 1;\n"
            "    return span_size(object.children) * 10 + span_size(object.children[0].data)\n"
            f"        + {worker_count} + {bias};\n"
            "}\n"
        )
        ordered_modules = modules if label == "seed" else reversed(modules)
        write_manifest(manifest, target, use, ordered_modules)
        run([*command, cache_option, f"--stats={stats}", "-o", incremental])
        stats_rows = stats.read_text().splitlines()
        expected = [(provider, "declarations reused" if provider_reused else "declarations"),
                    (importer, "reused" if importer_reused else "generated")]
        if with_alias:
            expected.append((worker_module, "reused" if provider_reused else "generated"))
        for module, state in expected:
            if f"module {module} {state}" not in stats_rows:
                raise SystemExit(f"{label}: expected {module} to be {state}\n{stats.read_text()}")
        result = count * 10 + child_count * (2 if with_alias else 1) + bias
        run([*runner, incremental], result)
        write_manifest(manifest, target, use, modules)
        run([*command, "-o", fresh])
        if incremental.read_bytes() != fresh.read_bytes():
            raise SystemExit(f"{label}: incremental and fresh images differ, typedef={with_alias}")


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
        helpers = re.findall(r"func @ccx\.heap\.init\.[0-9a-f]+\.\d+[^\n]*\{\n([^}]*)\}", output.read_text())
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
        check_default_bounds(args.ccx, args.target, directory)
        check_coverage_bounds(args.ccx, args.target, directory)
        check_size(args.ccx, args.target, directory)
        manifest = directory / "fields.build"
        write_manifest(manifest, args.target, "tests/language/fixed_heap_fields.ccx")
        for level in ("-O0", "-O1"):
            binary = directory / f"fields{level}"
            run([args.ccx, "build", manifest, level, "-o", binary])
            run([*runner, binary])
            traps = (("variable",), ("explicit", "null"), ("failed", "child", "allocation"),
                     ("direct", "explicit", "null", "field"), ("past", "a", "loop", "join", "boundary"))
            for arguments in traps:
                run([*runner, binary, *arguments], (-signal.SIGILL, -signal.SIGTRAP))
        if args.clang:
            source = directory / "fields.c"
            binary = directory / "fields-host"
            run([args.ccx, "build", manifest, "--emit=host-c", "-o", source])
            architecture = ["-arch", args.arch] if args.arch else []
            run([args.clang, *architecture, "-std=c11", "-O2", "-Wall", "-Wextra", "-Wpedantic",
                 "-Werror", source, "-o", binary])
            run([*runner, binary])
        check_cache(args.ccx, args.target, directory / "named-cache", runner, with_alias=False)
        check_cache(args.ccx, args.target, directory / "typedef-cache", runner, with_alias=True)


if __name__ == "__main__":
    main()
