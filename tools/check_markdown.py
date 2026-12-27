#!/usr/bin/env python3
"""Run the development checks that read repository Markdown."""

import argparse
from fnmatch import fnmatchcase
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
# Path patterns select checks for a Markdown-only commit. An empty tuple runs on every commit.
CHECKS = (
    ("document links", ("tools/doc_links.py",), ()),
    ("change fragments", ("tools/changelog.py", "check"), ("changes/*",)),
    ("collaboration events", ("tests/tools/collaboration_events_test.py", "-f"), ("docs/collaboration/*.md",)),
    ("release packages", ("tests/tools/package_release_test.py", "-f"), ("README.md", "CHANGELOG.md")),
)


def git(*args, input=None):
    return subprocess.run(["git", *args], cwd=ROOT, input=input, check=True, stdout=subprocess.PIPE).stdout


def staged_changes(tree):
    head = subprocess.run(["git", "rev-parse", "-q", "--verify", "HEAD^{tree}"], cwd=ROOT,
                          stdout=subprocess.PIPE)
    if head.returncode == 0:
        paths = git("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z",
                    os.fsdecode(head.stdout.strip()), tree, "--")
    else:
        paths = git("ls-tree", "-r", "--name-only", "-z", tree)
    return os.fsdecode(paths).split("\0")[:-1]


def export_tree(tree, directory):
    """Materialize staged blobs without checkout filters or archive attributes."""
    root = Path(directory).resolve()
    entries = []
    for entry in git("ls-tree", "-r", "-z", "--full-tree", tree).split(b"\0")[:-1]:
        metadata, path = entry.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        entries.append((root / os.fsdecode(path), mode, kind, oid))
    objects = b"".join(oid + b"\n" for _, _, kind, oid in entries if kind == b"blob")
    blobs = BytesIO(git("cat-file", "--batch", input=objects))
    links = []
    for target, mode, kind, oid in entries:
        target.parent.mkdir(parents=True, exist_ok=True)
        if kind == b"commit":
            target.mkdir()
            continue
        header = blobs.readline().split()
        if header[:2] != [oid, b"blob"]:
            raise RuntimeError(f"cannot export staged path {target.relative_to(root)}")
        content = blobs.read(int(header[2]))
        blobs.read(1)
        if mode == b"120000":
            target.symlink_to(os.fsdecode(content))
            links.append(target)
        else:
            target.write_bytes(content)
            if mode == b"100755":
                target.chmod(0o755)
    for link in links:
        try:
            link.resolve().relative_to(root)
        except ValueError as error:
            raise RuntimeError(f"staged link leaves the repository: {link.relative_to(root)}") from error


def check(root, env=None, changed=None, base=None):
    for name, command, paths in CHECKS:
        if changed is not None and paths and not any(fnmatchcase(path, pattern)
                                                    for path in changed for pattern in paths):
            continue
        args = [sys.executable, "-B", *command]
        if base is not None and command[0] == "tools/changelog.py":
            args.extend(("--base", base))
        print(f"Checking {name}", flush=True)
        if subprocess.run(args, cwd=root, env=env).returncode:
            print(f"Markdown checks: {name} failed", file=sys.stderr)
            return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--staged", metavar="TREE", help="check this staged Git tree against HEAD")
    mode.add_argument("--base", help="also validate the PR's change fragments against this base")
    args = parser.parse_args()
    if args.staged is None:
        return check(ROOT, base=args.base)
    try:
        changed = staged_changes(args.staged)
        # A change to the readers can make unchanged Markdown fail on the staged tree.
        if any(not path.endswith(".md") for path in changed):
            changed = None
        local = set(os.fsdecode(git("rev-parse", "--local-env-vars")).splitlines())
        env = {name: value for name, value in os.environ.items() if name not in local}
        with tempfile.TemporaryDirectory() as directory:
            export_tree(args.staged, directory)
            env["GIT_CEILING_DIRECTORIES"] = str(Path(directory).resolve().parent)
            return check(directory, env=env, changed=changed)
    except (OSError, subprocess.CalledProcessError, RuntimeError) as error:
        print(f"Markdown checks: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
