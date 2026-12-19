#!/usr/bin/env python3
"""Committed performance records.

Each commit that changes src/, targets/ or runtime/ adds one record under performance/records/,
measured against its parent. The measured tree of a commit is its tree without the top-level
performance/ directory, so adding the record does not change what was measured.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from performance_build import FROZEN_REVISION
from performance_verdict import EXIT_CODES

RECORD_DIR = "performance/records"
SCHEMA = 1
CODE_PATHS = ("src/", "targets/", "runtime/")
GATE_PATHS = ("benchmarks/", "tools/performance_")
REQUIRED = ("schema", "verdict", "exit_code", "branch", "time", "base", "candidate", "frozen", "host", "tool",
            "settings", "cases", "control", "history", "compile", "size", "digests")
OBJECT_ID = re.compile(r"[0-9a-f]{40}")
ABSOLUTE = re.compile(r"^/|^[A-Za-z]:\\|/Users/|/home/")


def git(*args, repo=None, env=None, input=None):
    return subprocess.run(["git", *args], cwd=repo, env=env, input=input, check=True, capture_output=True,
                          text=True).stdout.strip()


def measured_tree(treeish, repo=None):
    """The tree of TREEISH without its top-level performance/ directory."""
    entries = git("ls-tree", treeish, repo=repo).splitlines()
    kept = [entry for entry in entries if entry.split("\t", 1)[1] != "performance" or " tree " not in entry]
    if len(kept) == len(entries):
        return git("rev-parse", f"{treeish}^{{tree}}", repo=repo)
    return git("mktree", repo=repo, input="".join(entry + "\n" for entry in kept))


def content_tree(repo=None):
    """The tree of the working tree as `git add -A` would stage it."""
    with tempfile.TemporaryDirectory() as temporary:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temporary) / "index")}
        git("add", "-A", ".", repo=repo, env=env)
        return git("write-tree", repo=repo, env=env)


def record_name(time, tree):
    return f"{time:%Y%m%dT%H%M%SZ}-{tree[:12]}.json"


def absolute_paths(value, path=""):
    if isinstance(value, str):
        return [path] if ABSOLUTE.search(value) else []
    if isinstance(value, dict):
        return [found for key, item in value.items() for found in absolute_paths(item, f"{path}.{key}" if path else key)]
    if isinstance(value, list):
        return [found for index, item in enumerate(value) for found in absolute_paths(item, f"{path}[{index}]")]
    return []


def validate_record(record):
    """Problems that keep RECORD from being committed; empty when it is valid."""
    if not isinstance(record, dict):
        return ["record is not an object"]
    errors = [f"missing {key}" for key in REQUIRED if key not in record]
    if errors:
        return errors
    if record["schema"] != SCHEMA:
        errors.append(f"unknown schema {record['schema']!r}")
    if record["verdict"] not in EXIT_CODES:
        errors.append(f"unknown verdict {record['verdict']!r}")
    elif record["exit_code"] != EXIT_CODES[record["verdict"]]:
        errors.append(f"exit code {record['exit_code']!r} does not match {record['verdict']}")
    for key, value in (("base.commit", record["base"].get("commit")), ("base.tree", record["base"].get("tree")),
                       ("candidate.tree", record["candidate"].get("tree")),
                       ("frozen.commit", record["frozen"].get("commit"))):
        if not isinstance(value, str) or not OBJECT_ID.fullmatch(value):
            errors.append(f"{key} is not an object id")
    if not isinstance(record["history"].get("skipped"), bool):
        errors.append("history.skipped is not a boolean")
    if not isinstance(record["cases"], list):
        errors.append("cases is not a list")
    errors += [f"absolute path at {path}" for path in absolute_paths(record)]
    return errors


def write_record(record, root):
    """Write RECORD under ROOT/performance/records and return its path."""
    from datetime import datetime
    time = datetime.strptime(record["time"], "%Y-%m-%dT%H:%M:%SZ")
    path = Path(root) / RECORD_DIR / record_name(time, record["candidate"]["tree"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    return path


def history_best(main, cases, repo=None):
    """For each case, the newest commit on MAIN's first-parent history that recorded a confirmed gain."""
    log = git("log", "--first-parent", "--diff-merges=first-parent", "--diff-filter=A", "--format=%x00%H",
              "--name-only", main, "--", RECORD_DIR + "/", repo=repo)
    best = {}
    for chunk in log.split("\0"):
        lines = [line for line in chunk.splitlines() if line]
        if not lines:
            continue
        commit, names = lines[0], lines[1:]
        for name in names:
            record = json.loads(git("show", f"{commit}:{name}", repo=repo))
            if record.get("verdict") != "faster":
                continue
            for case in record.get("cases", []):
                if case.get("status") == "faster" and case.get("name") in cases:
                    best.setdefault(case["name"], commit)
    return {case: best.get(case, FROZEN_REVISION) for case in cases}

