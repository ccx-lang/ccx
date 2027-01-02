#!/usr/bin/env python3
"""Committed performance records.

Each commit that changes src/, targets/ or runtime/ adds one record under performance/records/,
measured against its parent. The measured tree omits the top-level performance/ directory and
Markdown files at any depth. The commands check
staged changes (pre-commit), pushed branches (pre-push) and pull requests (CI).
"""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from performance_build import FROZEN_REVISION, MODULE_DIRECTIVES
from performance_verdict import EXIT_CODES, GAINS, PASSING, SIZE_BRANCHES, allowed_verdicts

RECORD_DIR = "performance/records"
SCHEMA = 1
CODE_PATHS = ("src/", "targets/", "runtime/")
# The workloads and the tools that measure, judge and enforce them. The test modules that the
# benchmark manifests name are workloads too (workload_modules).
GATE_PATHS = ("benchmarks/", "tools/performance_", "tools/benchmark_pair.py", "tools/benchmark_loops.py",
              "tools/benchmark_bootstrap.py", "tools/hooks/")
REQUIRED = ("schema", "verdict", "exit_code", "branch", "time", "base", "candidate", "frozen", "host", "tool",
            "settings", "cases", "control", "history", "compile", "size", "digests", "layouts", "attempts")
OBJECT_ID = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
ABSOLUTE = re.compile(r"^/|^[A-Za-z]:\\|/Users/|/home/")
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
SEPARATE = "workload or gate changes need a separate branch from code changes"
HISTORY_REQUIRED = "record lacks the historical comparison; run make performance without --skip-history"
# The title of a perf commit, which claims a gain whatever its branch.
PERF_TITLE = re.compile(r"perf(\([^)]*\))?!?:")
UNRELATED = "shares no history with origin/main; run git fetch --unshallow origin, or git fetch origin main"


def git(*args, repo=None, env=None, input=None, text=True):
    return subprocess.run(["git", *args], cwd=repo, env=env, input=input, check=True, capture_output=True,
                          text=text).stdout.strip()


def measured_tree(treeish, repo=None):
    """The tree of TREEISH without its top-level performance/ directory or Markdown files."""
    entries = git("ls-tree", "-r", "-z", "--full-tree", treeish, repo=repo, text=False).split(b"\0")[:-1]
    kept = []
    for entry in entries:
        mode, _, path = entry.partition(b"\t")
        if path.startswith(b"performance/") or (path.endswith(b".md") and not mode.startswith(b"160000 ")):
            continue
        kept.append(entry + b"\0")
    if len(kept) == len(entries):
        return git("rev-parse", f"{treeish}^{{tree}}", repo=repo)
    with tempfile.TemporaryDirectory() as temporary:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temporary) / "index")}
        git("update-index", "-z", "--index-info", repo=repo, env=env, input=b"".join(kept), text=False)
        return git("write-tree", repo=repo, env=env)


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
    if "patch_sha256" in record["frozen"]:
        digest = record["frozen"]["patch_sha256"]
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            errors.append("frozen.patch_sha256 is not a SHA-256 digest")
    if not isinstance(record["history"].get("skipped"), bool):
        errors.append("history.skipped is not a boolean")
    if not isinstance(record["cases"], list):
        errors.append("cases is not a list")
    if not isinstance(record["attempts"], list):
        errors.append("attempts is not a list")
    else:
        for index, attempt in enumerate(record["attempts"]):
            path = attempt.get("record") if isinstance(attempt, dict) else None
            if path is not None and (not isinstance(path, str) or not path.startswith(RECORD_DIR + "/") or
                                     ".." in path.split("/")):
                errors.append(f"attempts[{index}].record is not under {RECORD_DIR}/")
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


def workload_modules(treeish, repo=None):
    """The test modules that the benchmark manifests of TREEISH name."""
    names = git("ls-tree", "-r", "--name-only", treeish, "--", "benchmarks/", repo=repo).splitlines()
    modules = set()
    for name in names:
        if name.endswith(".build"):
            for line in git("show", f"{treeish}:{name}", repo=repo).splitlines():
                fields = line.rstrip().split(maxsplit=2)
                if len(fields) == 3 and fields[0] in MODULE_DIRECTIVES and fields[2].startswith("tests/"):
                    modules.add(fields[2])
    return modules


def gate_paths(paths, treeishes, repo=None):
    """Whether any of PATHS is a workload or gate path in one of TREEISHES (None: the empty tree)."""
    modules = set().union(*(workload_modules(treeish, repo) for treeish in treeishes if treeish))
    return any(path.startswith(GATE_PATHS) or path in modules for path in paths)


def history_best(main, cases, repo=None):
    """For each case, the newest commit on MAIN's first-parent history that recorded a confirmed gain.

    A record that cannot be read is skipped with a warning, so one bad record that reached MAIN does
    not stop every later run."""
    log = git("log", "--first-parent", "--diff-merges=first-parent", "--diff-filter=A", "--format=%x00%H",
              "--name-only", main, "--", RECORD_DIR + "/", repo=repo)
    best = {}
    for chunk in log.split("\0"):
        lines = [line for line in chunk.splitlines() if line]
        if not lines:
            continue
        commit, names = lines[0], lines[1:]
        for name in names:
            try:
                record = json.loads(git("show", f"{commit}:{name}", repo=repo))
            except ValueError:
                record = None
            if not isinstance(record, dict) or not isinstance(record.get("cases", []), list) or \
                    not all(isinstance(case, dict) for case in record.get("cases", [])):
                print(f"performance records: skipping {name} of {commit[:12]}: not a record", file=sys.stderr)
                continue
            if record.get("verdict") != "faster":
                continue
            for case in record.get("cases", []):
                if case.get("status") == "faster" and case.get("name") in cases:
                    best.setdefault(case["name"], commit)
    return {case: best.get(case, FROZEN_REVISION) for case in cases}


def exists(treeish, path, repo=None):
    try:
        git("cat-file", "-e", f"{treeish}:{path}", repo=repo)
        return True
    except subprocess.CalledProcessError:
        return False


def changes(parent, new, repo=None):
    """(status, path) of every file that differs between PARENT (None: the empty tree) and NEW."""
    output = git("diff", "--name-status", "--no-renames", "-z", parent or EMPTY_TREE, new, repo=repo, text=False)
    fields = iter(os.fsdecode(output).split("\0")[:-1])
    return list(zip(fields, fields))


def check_change(parent, new, branch, *, staged, require_history, repo=None, amended=None):
    """Problems of the change from PARENT to NEW, including history when required."""
    errors, record = _check_change(parent, new, branch, staged=staged, repo=repo, amended=amended)
    if require_history and _changes_products(record) and record["history"]["skipped"]:
        label = "staged change" if staged else new[:12]
        errors.append(f"{label}: {HISTORY_REQUIRED}")
    return errors


def _changes_products(record):
    if record is None:
        return False
    settings = record["settings"]
    return not isinstance(settings, dict) or settings.get("identical_images") is not True


def _check_change(parent, new, branch, *, staged, repo=None, amended=None):
    """Return problems and the selected record of NEW (a commit, or the staged tree).

    AMENDED is PARENT's own parent: a staged change may be an amend of PARENT, so a record measured
    against AMENDED is accepted as well. The pushed commit is checked against its real parent."""
    label = "staged change" if staged else new[:12]
    status = changes(parent, new, repo)
    paths = [path for _, path in status if not path.endswith(".md")]
    errors, added = [], []
    for kind, path in status:
        if not path.startswith(RECORD_DIR + "/"):
            continue
        if kind != "A":
            errors.append(f"{label}: records are append-only; {path} was changed or removed")
            continue
        try:
            record = json.loads(git("show", f"{new}:{path}", repo=repo))
        except ValueError:
            errors.append(f"{label}: {path} is not JSON")
            continue
        problems = validate_record(record)
        errors += [f"{label}: {path}: {problem}" for problem in problems]
        if not problems:
            added.append(record)
    code = any(path.startswith(CODE_PATHS) for path in paths)
    if code and gate_paths(paths, (parent, new), repo):
        errors.append(f"{label}: {SEPARATE}")
    allowed = allowed_verdicts(branch)
    if staged and branch.startswith(SIZE_BRANCHES):
        # A size-opt/ branch keeps local backups, so its commits pass with any passing verdict.
        allowed = PASSING
    if not code or allowed is None:
        return errors, None
    base_trees = {measured_tree(parent, repo=repo) if parent else EMPTY_TREE}
    if amended:
        base_trees.add(measured_tree(amended, repo=repo))
    candidate_tree = measured_tree(new, repo=repo)
    matching = [record for record in added
                if record["candidate"]["tree"] == candidate_tree and record["base"]["tree"] in base_trees]
    if not matching:
        errors.append(f"{label}: no performance record for this change; run make performance and commit the "
                      f"record with it")
        return errors, None
    record = max(matching, key=lambda item: item["time"])
    for attempt in record["attempts"]:
        path = attempt.get("record") if isinstance(attempt, dict) else None
        if path and not exists(new, path, repo):
            errors.append(f"{label}: the record of an earlier attempt ({attempt.get('verdict')}) is missing: {path}; "
                          f"commit the records of every attempt")
    if record["verdict"] not in allowed:
        where = branch or "a detached HEAD"
        errors.append(f"{label}: verdict {record['verdict']} may not be committed on {where}; "
                      f"allowed: {', '.join(sorted(allowed)) or 'none'}")
    elif (not staged and record["verdict"] not in GAINS
          and PERF_TITLE.match(git("log", "-1", "--format=%s", new, repo=repo))):
        # A staged change has no message yet, so the pre-push hook and CI check the commit type.
        errors.append(f"{label}: verdict {record['verdict']} may not be committed as a perf change; "
                      f"allowed: {', '.join(sorted(GAINS))}")
    return errors, record


def check_range(base, head, branch, repo=None):
    """Problems of the commits of BRANCH from BASE to HEAD."""
    if branch.startswith(SIZE_BRANCHES):
        return [f"{branch}: {SIZE_BRANCHES} branches are local backups and are never pushed"]
    if allowed_verdicts(branch) is None:
        return []
    try:
        base = git("rev-parse", "--verify", f"{base}^{{commit}}", repo=repo)
        head = git("rev-parse", "--verify", f"{head}^{{commit}}", repo=repo)
    except subprocess.CalledProcessError:
        return [f"cannot resolve {base} or {head}; run git fetch origin main"]
    if git("rev-list", "--merges", f"{base}..{head}", repo=repo):
        return [f"{branch}: the branch has merge commits; rebase onto origin/main"]
    commits = git("rev-list", "--reverse", f"{base}..{head}", repo=repo).split()
    errors = []
    last_product_change = None
    for commit in commits:
        parents = git("rev-list", "--parents", "-n", "1", commit, repo=repo).split()[1:]
        problems, record = _check_change(parents[0] if parents else None, commit, branch, staged=False, repo=repo)
        errors += problems
        if _changes_products(record):
            last_product_change = commit, record
    if last_product_change is not None:
        commit, record = last_product_change
        if record["history"]["skipped"]:
            errors.append(f"{commit[:12]}: {HISTORY_REQUIRED}")
    try:
        fork = git("merge-base", base, head, repo=repo)
    except subprocess.CalledProcessError:
        return errors + [f"{branch}: {base[:12]} {UNRELATED}"]
    paths = [path for _, path in changes(fork, head, repo) if not path.endswith(".md")]
    if (any(path.startswith(CODE_PATHS) for path in paths) and gate_paths(paths, (fork, head), repo)
            and not any(error.endswith(SEPARATE) for error in errors)):
        errors.append(f"{branch}: {SEPARATE}")
    return errors


def check_push(lines, repo=None):
    """Problems of the branches in pre-push input LINES (local_ref local_sha remote_ref remote_sha)."""
    errors = []
    for line in lines:
        fields = line.split()
        if len(fields) != 4:
            continue
        _, local_sha, remote_ref, _ = fields
        if not remote_ref.startswith("refs/heads/") or set(local_sha) == {"0"}:
            continue
        branch = remote_ref[len("refs/heads/"):]
        if branch.startswith(SIZE_BRANCHES) or allowed_verdicts(branch) is None:
            errors += check_range(local_sha, local_sha, branch, repo=repo)
            continue
        try:
            main = git("rev-parse", "--verify", "origin/main^{commit}", repo=repo)
        except subprocess.CalledProcessError:
            errors.append("origin/main is missing; run git fetch origin main")
            continue
        try:
            fork = git("merge-base", local_sha, main, repo=repo)
        except subprocess.CalledProcessError:
            errors.append(f"{branch} {UNRELATED}")
            continue
        errors += check_range(fork, local_sha, branch, repo=repo)
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    tree = commands.add_parser("measured-tree", help="print the measured tree of TREEISH")
    tree.add_argument("treeish")
    commands.add_parser("check-staged", help="check the staged change (pre-commit)")
    push = commands.add_parser("check-push", help="check the pushed branches read from standard input (pre-push)")
    push.add_argument("remote")
    push.add_argument("url")
    span = commands.add_parser("check-range", help="check the commits of a pull request")
    span.add_argument("--base", required=True)
    span.add_argument("--head", required=True)
    span.add_argument("--branch", required=True)
    args = parser.parse_args(argv)
    if args.command == "measured-tree":
        print(measured_tree(args.treeish))
        return 0
    if args.command == "check-staged":
        try:
            parent = git("rev-parse", "--verify", "-q", "HEAD^{commit}")
        except subprocess.CalledProcessError:
            parent = None
        try:
            amended = git("rev-parse", "--verify", "-q", "HEAD^^{commit}") if parent else None
        except subprocess.CalledProcessError:
            amended = None
        try:
            branch = git("symbolic-ref", "-q", "--short", "HEAD")
        except subprocess.CalledProcessError:
            branch = ""
        errors = check_change(parent, git("write-tree"), branch, staged=True, require_history=False, amended=amended)
    elif args.command == "check-push":
        errors = check_push(sys.stdin.read().splitlines())
    else:
        errors = check_range(args.base, args.head, args.branch)
    for error in errors:
        print(f"performance records: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
