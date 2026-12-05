#!/usr/bin/env python3
"""Merge CCX execution profiles and report source coverage."""

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import os
import struct
import sys


HEADER_SIZE = 40
LEGACY_SITE = struct.Struct("<IIIII")
SITE = struct.Struct("<IIIIIIII")
LINE, BRANCH, TRUE, FALSE, FUNCTION = range(1, 6)
VERSIONS = {f"CCXMAP{version}\0".encode(): version for version in range(1, 5)}


@dataclass(frozen=True)
class Site:
    path: str
    line: int
    column: int
    first: int
    kind: int
    end_line: int = 0
    end_column: int = 0
    function: str = ""


def mapping(data):
    version = VERSIONS.get(data[:8])
    if len(data) < HEADER_SIZE or version is None:
        raise ValueError("invalid CCX coverage map header")
    last_kind = FUNCTION if version >= 4 else FALSE if version >= 2 else BRANCH
    layout = SITE if version >= 4 else LEGACY_SITE
    offset = HEADER_SIZE
    counters = 0
    sites = []
    while offset < len(data):
        if len(data) - offset < layout.size:
            raise ValueError("truncated coverage site")
        line, column, first, kind, length, *extra = layout.unpack_from(data, offset)
        end_line, end_column, name_length = extra if extra else (0, 0, 0)
        offset += layout.size
        name_offset = offset + length
        record_end = name_offset + name_length
        path = data[offset:name_offset]
        function = data[name_offset:record_end]
        if (not line or not column or not length or record_end > len(data) or
                b"\0" in path or b"\0" in function or first != counters or not LINE <= kind <= last_kind):
            raise ValueError("invalid coverage site")
        if extra and (not function or not end_line or not end_column or (end_line, end_column) <= (line, column)):
            raise ValueError("invalid source range for coverage site")
        sites.append(Site(os.fsdecode(path), line, column, first, kind, end_line, end_column, os.fsdecode(function)))
        offset = record_end
        counters += 2 if kind == BRANCH else 1
    return version, sites, counters


def merge(paths, digest, size, branch_sites=None):
    counts = [0] * size
    for path in paths:
        data = path.read_bytes()
        shared = branch_sites is not None and data[:8] == b"CCXLIV1\0"
        if (not shared and data[:8] != b"CCXPRO1\0") or len(data) != HEADER_SIZE + size * 8:
            raise ValueError(f"invalid or incomplete coverage profile {path}")
        if data[8:HEADER_SIZE] != digest:
            raise ValueError(f"coverage profile belongs to a different map {path}")
        values = [count for count, in struct.iter_unpack("<Q", memoryview(data)[HEADER_SIZE:])]
        for site in branch_sites or ():
            first = site.first
            total, true = values[first:first + 2]
            if true > total:
                if not shared:
                    raise ValueError(f"branch count exceeds evaluations at {site.path}:{site.line}:{site.column} in {path}")
                # Concurrent writers can lose separate increments in a shared mapping.
                values[first] = true
        for index, count in enumerate(values):
            counts[index] += count
    return counts


def totals(covered, total):
    return {"covered": covered, "total": total, "percent": 100 * covered / total if total else 100.0}


def metrics(files, ranges):
    values = {
        "lines": [count for file in files for count in file["lines"].values()],
        "branches": [branch[edge] for file in files for branch in file["branches"]
                     for edge in ("true", "false") if branch[edge] is not None],
    }
    if ranges:
        for kind in ("functions", "regions"):
            values[kind] = [item["count"] for file in files for item in file[kind]]
    return {kind: totals(sum(count > 0 for count in counts), len(counts)) for kind, counts in values.items()}


def report(sites, counts, version):
    files = {}
    ranges = version >= 4
    for site in sites:
        if site.path not in files:
            files[site.path] = {"lines": {}, "branches": []}
            if ranges:
                files[site.path].update(functions=[], regions=[])
        file = files[site.path]
        line, first, kind = site.line, site.first, site.kind
        location = {"line": line, "column": site.column}
        if ranges:
            location.update(end_line=site.end_line, end_column=site.end_column, function=site.function)
        if kind in (LINE, FUNCTION):
            file["lines"][line] = file["lines"].get(line, 0) + counts[first]
            if ranges:
                file["functions" if kind == FUNCTION else "regions"].append({**location, "count": counts[first]})
        elif kind == BRANCH and version >= 3:
            total, true = counts[first:first + 2]
            file["branches"].append({**location, "true": true, "false": total - true})
        else:
            file["branches"].append({
                **location,
                "true": None if kind == FALSE else counts[first],
                "false": None if kind == TRUE else counts[first + (kind == BRANCH)],
            })
    return {"version": 3 if ranges else 2, "summary": metrics(files.values(), ranges), "files": files}


def text_summary(result):
    ranges = result["version"] >= 3
    names = list(result["summary"])
    output = ["File  " + "  ".join(names)]
    rows = [(path, metrics([file], ranges)) for path, file in sorted(result["files"].items())]
    for path, summary in [*rows, ("Total", result["summary"])]:
        fields = [f'{summary[name]["covered"]}/{summary[name]["total"]} ({summary[name]["percent"]:.2f}%)'
                  for name in names]
        output.append(f"{path}  " + "  ".join(fields))
    return "\n".join(output)


def annotated_source(result):
    output = []
    for path, file in sorted(result["files"].items()):
        output.append(path)
        branches = {}
        for site in file["branches"]:
            branches.setdefault(site["line"], []).append(site)
        with Path(path).open(errors="replace", newline="\n") as source_file:
            for line, source in enumerate(source_file, 1):
                count = file["lines"].get(line, "")
                source = source.removesuffix("\n").removesuffix("\r")
                output.append(f"{line:5} {count:>8} | {source}")
                for branch in sorted(branches.get(line, []), key=lambda site: site["column"]):
                    true, false = (branch[edge] if branch[edge] is not None else "folded" for edge in ("true", "false"))
                    output.append(f'                branch {branch["column"]}: true {true}, false {false}')
    return "\n".join(output)


def lcov(result):
    output = []
    for path, file in sorted(result["files"].items()):
        if "\n" in path or "\r" in path:
            raise ValueError("lcov requires single-line source paths")
        output.append(f"SF:{os.path.abspath(path)}")
        functions = sorted(file.get("functions", []), key=lambda item: (item["line"], item["column"], item["function"]))
        for item in functions:
            name = item["function"]
            if "\n" in name or "\r" in name:
                raise ValueError("lcov requires single-line function names")
            output.append(f'FN:{item["line"]},{item["end_line"]},{name}')
        for item in functions:
            output.append(f'FNDA:{item["count"]},{item["function"]}')
        if functions:
            output.extend((f"FNF:{len(functions)}", f'FNH:{sum(item["count"] > 0 for item in functions)}'))
        branch_counts, blocks = [], {}
        lines = dict(file["lines"])
        for site in file["branches"]:
            line = site["line"]
            block = blocks.get(line, 0)
            blocks[line] = block + 1
            evaluations = (site["true"] or 0) + (site["false"] or 0)
            if line not in file["lines"]:
                lines[line] = max(lines.get(line, 0), evaluations)
            for edge, key in enumerate(("true", "false")):
                count = site[key]
                if count is not None:
                    value = count if evaluations else "-"
                    output.append(f"BRDA:{line},{block},{edge},{value}")
                    branch_counts.append(count)
        output.extend((f"BRF:{len(branch_counts)}", f"BRH:{sum(count > 0 for count in branch_counts)}"))
        output.extend(f"DA:{line},{count}" for line, count in sorted(lines.items()))
        output.extend((f"LF:{len(lines)}", f"LH:{sum(count > 0 for count in lines.values())}", "end_of_record"))
    return "\n".join(output)


def percentage(value):
    value = float(value)
    if not 0 <= value <= 100:
        raise argparse.ArgumentTypeError("expected a percentage between 0 and 100")
    return value


def coverage_minimums(target, line_override, branch_override):
    minimums = {}
    if target:
        baseline = Path(__file__).with_name("coverage_baselines.json")
        recorded = json.loads(baseline.read_text())["targets"].get(target)
        if recorded is not None:
            minimums = recorded["minimum"]
    return {name: value if value is not None else percentage(str(minimums.get(name, 0)))
            for name, value in (("lines", line_override), ("branches", branch_override))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("map", type=Path)
    parser.add_argument("profiles", nargs="+", type=Path)
    parser.add_argument("--format", choices=("json", "text", "annotated", "lcov"), default="json")
    parser.add_argument("--baseline-target", help="use the repository thresholds for this compiler target")
    parser.add_argument("--min-lines", type=percentage)
    parser.add_argument("--min-branches", type=percentage)
    args = parser.parse_args()
    try:
        data = args.map.read_bytes()
        version, sites, size = mapping(data)
        branch_sites = [site for site in sites if site.kind == BRANCH] if version >= 3 else None
        result = report(sites, merge(args.profiles, hashlib.sha256(data).digest(), size, branch_sites), version)
        formatter = {"json": lambda value: json.dumps(value, indent=2, sort_keys=True), "text": text_summary,
                     "annotated": annotated_source, "lcov": lcov}
        output = formatter[args.format](result)
        minimums = coverage_minimums(args.baseline_target, args.min_lines, args.min_branches)
    except (OSError, ValueError, KeyError, argparse.ArgumentTypeError) as error:
        parser.error(str(error))
    print(output)
    failed = False
    for name, minimum in minimums.items():
        percent = result["summary"][name]["percent"]
        if percent < minimum:
            print(f"native coverage {name} {percent:.2f}% below {minimum:.2f}%", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
