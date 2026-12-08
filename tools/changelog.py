#!/usr/bin/env python3
"""Check change fragments, prepare the source for a release, and write its notes."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parent.parent
GITHUB_REPOSITORY = "chinayangxiaowei/ccx"
REPOSITORY = f"https://github.com/{GITHUB_REPOSITORY}"
PARTS = ("语言", "IR 与优化", "代码生成", "对象与链接", "运行时", "构建驱动", "测试框架", "自举", "开发流程", "文档")
TYPES = ("新增", "改进", "修复", "移除", "不兼容")
NUMBER = r"(?:0|[1-9][0-9]*)"
STABLE = rf"{NUMBER}\.{NUMBER}\.{NUMBER}"
VERSION = rf"{STABLE}(?:-rc\.{NUMBER})?"
SOURCE_VERSION = re.compile(rf'^static const char version\[\] = "({VERSION}|{STABLE}-dev)";$', re.M)
HEADING = re.compile(r"^## (.+)$", re.M)
FRAGMENT_NAME = re.compile(r"changes/[A-Za-z0-9][A-Za-z0-9_.-]*\.md")


class ChangeError(Exception):
    pass


def git(root, *args):
    result = subprocess.run(["git", *args], cwd=root, text=True, encoding="utf-8", capture_output=True)
    if result.returncode:
        raise ChangeError(result.stderr.strip() or f"git {args[0]} failed")
    return result.stdout


def require_untagged_version(root, version):
    tag = f"v{version}"
    ref = f"refs/tags/{tag}"
    message = f"release tag {tag} already exists; choose a new version"
    if ref in git(root, "for-each-ref", "--format=%(refname)", ref).splitlines():
        raise ChangeError(message)
    if "origin" not in git(root, "remote").splitlines():
        return
    # A release can be prepared from a clone whose local tags are stale.
    try:
        matches = git(root, "ls-remote", "--refs", "--tags", "origin", ref)
    except ChangeError as error:
        raise ChangeError(f"cannot check release tag {tag} on origin: {error}") from error
    if any(line.endswith(f"\t{ref}") for line in matches.splitlines()):
        raise ChangeError(message + " (origin)")


def version_source(root):
    source = root / "src/version.ccx"
    text = source.read_text(encoding="utf-8")
    matches = list(SOURCE_VERSION.finditer(text))
    if len(matches) != 1:
        raise ChangeError(f"{source}: expected exactly one valid version constant")
    return source, text, matches[0]


def parse_fragment(name, content):
    rows = []
    for line, text in enumerate(content.splitlines(), 1):
        match = re.fullmatch(r"- (.+?) \| (.+?) \| (\S.*)", text)
        if not match:
            raise ChangeError(f"{name}:{line}: expected '- 部分 | 类型 | 内容'")
        part, kind, change = match.groups()
        if part not in PARTS:
            raise ChangeError(f"{name}:{line}: unknown part {part}")
        if kind not in TYPES:
            raise ChangeError(f"{name}:{line}: unknown change type {kind}")
        rows.append((part, kind, change.rstrip()))
    if not rows:
        raise ChangeError(f"{name}: empty change fragment")
    return rows


def hidden(name):
    # Files such as .DS_Store or editor swap files are never fragments.
    return any(part.startswith(".") for part in name.split("/")[1:])


def fragments(root, tree=None):
    """Parse the fragments in the working tree, or in the Git tree TREE."""
    files = {}
    if tree is None:
        for path in sorted((root / "changes").glob("*")):
            name = path.relative_to(root).as_posix()
            if hidden(name):
                continue
            if not path.is_file() or path.is_symlink():
                raise ChangeError(f"{name}: expected a Markdown change fragment")
            files[name] = lambda path=path: path.read_text(encoding="utf-8")
    else:
        for entry in git(root, "ls-tree", "-r", "-z", tree, "--", "changes/").split("\0")[:-1]:
            info, name = entry.split("\t", 1)
            if hidden(name):
                continue
            if info.split()[0] not in ("100644", "100755"):
                raise ChangeError(f"{name}: expected a Markdown change fragment")
            files[name] = lambda name=name: git(root, "show", f"{tree}:{name}")
    result = {}
    for name, read in files.items():
        if not FRAGMENT_NAME.fullmatch(name):
            raise ChangeError(f"{name}: expected a Markdown change fragment")
        result[name] = parse_fragment(name, read())
    return result


def fork_point(root, base):
    # A branch that is behind BASE neither removed the fragments merged into BASE since nor added
    # those that BASE released since. In a PR workflow HEAD merges the PR into BASE, which is the
    # fork point itself.
    return git(root, "merge-base", "HEAD", base).strip()


def base_fragment_names(root, base):
    names = git(root, "ls-tree", "-r", "--name-only", base, "--", "changes/").splitlines()
    return {name for name in names if not hidden(name)}


def preserve_fragments(root, base, previous):
    changed = git(root, "diff", "--no-renames", "--name-only", base, "--", "changes/")
    altered = previous.intersection(changed.splitlines())
    if altered:
        raise ChangeError("preserve existing change fragments: " + ", ".join(sorted(altered)))


def check(root, base, tree=None):
    pending = fragments(root, tree)
    if base is not None:
        base = fork_point(root, base)
        previous = base_fragment_names(root, base)
        preserve_fragments(root, base, previous)
        if not pending.keys() - previous:
            raise ChangeError("add a new changes/*.md fragment for this PR")


def main_history(root):
    refs = git(root, "for-each-ref", "--format=%(refname)", "refs/remotes/origin/main", "refs/heads/main").splitlines()
    for ref in ("refs/remotes/origin/main", "refs/heads/main"):
        if ref in refs:
            return git(root, "merge-base", "HEAD", ref).strip()
    raise ChangeError("main history is unavailable; fetch origin/main")


def merged_pull_request(root, commit):
    """Ask GitHub for the pull request merged as COMMIT, whose title lacks the PR number."""
    query = f'.[] | select(.merge_commit_sha == "{commit}") | .number'
    try:
        result = subprocess.run(["gh", "api", f"repos/{GITHUB_REPOSITORY}/commits/{commit}/pulls", "--jq", query],
                                cwd=root, text=True, encoding="utf-8", capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ChangeError(f"cannot run GitHub CLI: {error}") from error
    numbers = result.stdout.split()
    if result.returncode or len(numbers) != 1 or not re.fullmatch(r"[1-9][0-9]*", numbers[0]):
        raise ChangeError(result.stderr.strip() or "GitHub lists no single pull request merged as this commit")
    return int(numbers[0])


def introductions(root, pending):
    # A first-parent diff records the PR integration, even if it was a merge with two parents.
    log = git(root, "log", "--first-parent", "--diff-merges=first-parent", "--diff-filter=A",
              "--no-renames", "--format=commit%x09%H%x09%ct%x09%s", "--name-only", main_history(root), "--",
              "changes/")
    result = {}
    for line in log.splitlines():
        if line.startswith("commit\t"):
            _, commit, stamp, title = line.split("\t", 3)
            merged = re.match(r"Merge pull request #([1-9][0-9]*) from ", title)
            squashed = re.search(r"\(#([1-9][0-9]*)\)$", title)
            pr = merged or squashed
            pr = int(pr[1]) if pr else None
        elif line in pending and line not in result:
            if pr is None:
                # Someone edited the title while merging. GitHub still records the merge.
                try:
                    pr = merged_pull_request(root, commit)
                except ChangeError as error:
                    raise ChangeError(f"{line}: the title of {commit[:12]} on main has no PR number, "
                                      f"and GitHub did not supply it: {error}") from error
            day = datetime.fromtimestamp(int(stamp), timezone.utc).date().isoformat()
            result[line] = (day, pr)
    missing = set(pending) - result.keys()
    if missing:
        raise ChangeError("fragments have not been merged into main: " + ", ".join(sorted(missing)))
    return result


def entries(root, pending):
    metadata = introductions(root, pending) if pending else {}
    groups = {part: [] for part in PARTS}
    for name in sorted(pending, key=metadata.__getitem__):
        day, pr = metadata[name]
        for part, kind, text in pending[name]:
            groups[part].append(f"- {kind}：{text}（[#{pr}]({REPOSITORY}/pull/{pr})，{day}）")
    return groups


def format_groups(groups):
    return "\n\n".join(f"### {part}\n\n" + "\n".join(rows)
                       for part, rows in groups.items() if rows)


def version_sections(changelog, version):
    headings = list(HEADING.finditer(changelog))
    return [(heading.start(), headings[i + 1].start() if i + 1 < len(headings) else len(changelog))
            for i, heading in enumerate(headings)
            if re.match(rf"^v{re.escape(version)}(?:$|[\s（(])", heading[1])]


def today():
    return datetime.now(timezone.utc).date().isoformat()


def release(root, version):
    require_untagged_version(root, version)
    source, text, current = version_source(root)
    if "-rc." in version:
        source.write_text(text[:current.start(1)] + version + text[current.end(1):], encoding="utf-8")
        return

    changelog = root / "CHANGELOG.md"
    notes = changelog.read_text(encoding="utf-8")
    pending = fragments(root)
    groups = entries(root, pending)
    matches = version_sections(notes, version)
    if len(matches) > 1:
        raise ChangeError(f"CHANGELOG.md has duplicate sections for v{version}")
    if matches:
        start, end = matches[0]
        section = notes[start:end].rstrip()
        subsections = re.split(r"(?m)^### (.+)\n", section)
        for part, body in zip(subsections[1::2], subsections[2::2]):
            if part not in PARTS:
                raise ChangeError(f"unexpected subsection {part} in v{version}")
            groups[part] = [*body.strip().splitlines(), *groups[part]]
        # The section takes the date of its latest preparation, after every entry was merged.
        summary = re.sub(r"\A## .*", lambda _: f"## v{version}（{today()}）", subsections[0].rstrip())
    else:
        first = HEADING.search(notes)
        start = end = first.start() if first else len(notes)
        summary = f"## v{version}（{today()}）"
    grouped = format_groups(groups)
    section = "\n\n".join(part for part in (summary, grouped) if part)
    updated = "\n\n".join(part for part in (notes[:start].rstrip(), section, notes[end:].strip()) if part)
    changelog.write_text(updated + "\n", encoding="utf-8")
    source.write_text(text[:current.start(1)] + version + text[current.end(1):], encoding="utf-8")
    for name in pending:
        (root / name).unlink()
    # A refresh also counts the entries that the section already holds.
    kinds = {row[2:].split("：", 1)[0] for rows in groups.values() for row in rows}.intersection(TYPES)
    if kinds:
        major = int(version.split(".")[0])
        if major > 0 and ("不兼容" in kinds or "移除" in kinds):
            increment = "MAJOR"
        else:
            increment = "MINOR" if kinds & {"新增", "不兼容", "移除"} else "PATCH"
        print(f"Suggested version increment: {increment}", file=sys.stderr)


def preview(root, heading="未发布"):
    grouped = format_groups(entries(root, fragments(root)))
    return f"## {heading}\n\n" + (grouped or "暂无变更片段。")


def verify_release(root, version, base=None):
    # A base identifies release PR validation. Tag workflows verify the tagged
    # source without a base, including when retrying an incomplete publication.
    if base is not None:
        require_untagged_version(root, version)
        base = fork_point(root, base)
    _, _, current = version_source(root)
    if current[1] != version:
        raise ChangeError(f"source version {current[1]} does not match {version}")
    notes = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    sections = version_sections(notes, version)
    if "-rc." in version:
        if sections:
            raise ChangeError(f"CHANGELOG.md must not have a section for v{version}")
        if base is not None:
            preserve_fragments(root, base, base_fragment_names(root, base))
        return preview(root, f"v{version}")
    if fragments(root):
        raise ChangeError("a final release must include all change fragments in CHANGELOG.md")
    if len(sections) != 1:
        raise ChangeError(f"CHANGELOG.md must have exactly one section for v{version}")
    begin, end = sections[0]
    if not re.match(rf"## v{re.escape(version)}（[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}）\n", notes[begin:end]):
        raise ChangeError(f"CHANGELOG.md has an invalid heading for v{version}")
    section = notes[begin:end].strip()
    if base is not None:
        previous = {name: parse_fragment(name, git(root, "show", f"{base}:{name}"))
                    for name in sorted(base_fragment_names(root, base))}
        groups = entries(root, previous)
        expected = Counter(row for rows in groups.values() for row in rows)
        if expected - Counter(section.splitlines()):
            raise ChangeError(f"CHANGELOG.md must preserve all merged fragments in v{version}")
    return section


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    compared = sub.add_parser("check").add_mutually_exclusive_group()
    compared.add_argument("--base")
    compared.add_argument("--tree", help="check the fragments of a Git tree instead of the working tree")
    sub.add_parser("preview")
    sub.add_parser("release").add_argument("version")
    verify = sub.add_parser("verify-release")
    verify.add_argument("version")
    verify.add_argument("--base")
    args = parser.parse_args()
    try:
        if hasattr(args, "version") and not re.fullmatch(VERSION, args.version):
            raise ChangeError("expected X.Y.Z or X.Y.Z-rc.N")
        if args.command == "check":
            check(ROOT, args.base, args.tree)
        elif args.command == "preview":
            print(preview(ROOT))
        elif args.command == "release":
            release(ROOT, args.version)
        else:
            print(verify_release(ROOT, args.version, args.base))
    except (ChangeError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
