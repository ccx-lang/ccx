#!/usr/bin/env python3
"""Merge CCX execution profiles and report source line and branch coverage."""

import argparse
import hashlib
import json
from pathlib import Path
import os
import struct


HEADER_SIZE = 40
SITE = struct.Struct("<IIIII")
LINE, BRANCH, TRUE, FALSE = range(1, 5)


def mapping(data):
    if len(data) < HEADER_SIZE or data[:8] not in (b"CCXMAP1\0", b"CCXMAP2\0", b"CCXMAP3\0"):
        raise ValueError("invalid CCX coverage map header")
    kinds = (LINE, BRANCH, TRUE, FALSE) if data[:8] != b"CCXMAP1\0" else (LINE, BRANCH)
    offset = HEADER_SIZE
    counters = 0
    sites = []
    while offset < len(data):
        if len(data) - offset < SITE.size:
            raise ValueError("truncated coverage site")
        line, column, first, kind, length = SITE.unpack_from(data, offset)
        offset += SITE.size
        path = data[offset:offset + length]
        if not (line and column and length and len(path) == length and b"\0" not in path
                and first == counters and kind in kinds):
            raise ValueError("invalid coverage site")
        sites.append((os.fsdecode(path), line, column, first, kind))
        offset += length
        counters += 2 if kind == BRANCH else 1
    return sites, counters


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
        for source, line, column, first, _ in branch_sites or ():
            total, true = values[first:first + 2]
            if true > total:
                if not shared:
                    raise ValueError(f"branch count exceeds evaluations at {source}:{line}:{column} in {path}")
                # Concurrent writers can lose separate increments in a shared mapping.
                values[first] = true
        for index, count in enumerate(values):
            counts[index] += count
    return counts


def totals(covered, total):
    return {"covered": covered, "total": total, "percent": 100 * covered / total if total else 100.0}


def report(sites, counts, expressions=False):
    files = {}
    for path, line, column, first, kind in sites:
        file = files.setdefault(path, {"lines": {}, "branches": []})
        if kind == LINE:
            file["lines"][line] = file["lines"].get(line, 0) + counts[first]
        elif kind == BRANCH and expressions:
            total, true = counts[first:first + 2]
            file["branches"].append({"line": line, "column": column, "true": true, "false": total - true})
        else:
            file["branches"].append({
                "line": line, "column": column,
                "true": None if kind == FALSE else counts[first],
                "false": None if kind == TRUE else counts[first + (kind == BRANCH)],
            })
    line_counts = [count for file in files.values() for count in file["lines"].values()]
    branch_counts = [branch[edge] for file in files.values() for branch in file["branches"]
                     for edge in ("true", "false") if branch[edge] is not None]
    return {
        "version": 2,
        "summary": {"lines": totals(sum(count > 0 for count in line_counts), len(line_counts)),
                    "branches": totals(sum(count > 0 for count in branch_counts), len(branch_counts))},
        "files": files,
    }


def percentage(value):
    value = float(value)
    if not 0 <= value <= 100:
        raise argparse.ArgumentTypeError("expected a percentage between 0 and 100")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("map", type=Path)
    parser.add_argument("profiles", nargs="+", type=Path)
    parser.add_argument("--min-lines", type=percentage, default=0)
    parser.add_argument("--min-branches", type=percentage, default=0)
    args = parser.parse_args()
    try:
        data = args.map.read_bytes()
        sites, size = mapping(data)
        expressions = data[:8] == b"CCXMAP3\0"
        branch_sites = [site for site in sites if site[4] == BRANCH] if expressions else None
        result = report(sites, merge(args.profiles, hashlib.sha256(data).digest(), size, branch_sites), expressions)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2, sort_keys=True))
    summary = result["summary"]
    return int(summary["lines"]["percent"] < args.min_lines or
               summary["branches"]["percent"] < args.min_branches)


if __name__ == "__main__":
    raise SystemExit(main())
