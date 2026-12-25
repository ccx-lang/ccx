#!/usr/bin/env python3
"""Check the relative links of the repository's Markdown documents.

Every relative link and image, reference definition and HTML href or src must name a file or
directory of the repository, matching case exactly. A fragment must name a heading or an HTML id of
the linked Markdown document, spelled the way GitHub derives heading anchors. Links to line numbers
are refused: they go stale as soon as the code above them moves. Text in fenced code blocks and code
spans is not read. Indented code blocks are read like other text, because they cannot be told apart
from continued list items without a full Markdown parser.

Without --tree the tool reads the working tree, leaving out files that Git ignores; with --tree it
reads a Git tree, such as the staged tree of a commit."""

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys
import unicodedata
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parent.parent
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
CLOSING = re.compile(r"(?:^|[ \t]+)#+$")
SETEXT = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
NOT_PARAGRAPH = re.compile(r"^ {0,3}(?:[-*+>|]|\d+[.)]|#|$)")
CODE_SPAN = re.compile(r"(`+)(.+?)(?<!`)\1(?!`)")
REFERENCE = re.compile(r"^ {0,3}\[([^\]^][^\]]*)\]:[ \t]*(<[^>]*>|\S+)")
HTML_ATTRIBUTE = re.compile(r"""\b(?:href|src)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
HTML_ANCHOR = re.compile(r"""<a\s[^>]*\b(?:id|name)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
LINE_NUMBER = re.compile(r"^L\d+(?:C\d+)?(?:-L\d+(?:C\d+)?)?$")


@dataclass(frozen=True)
class Problem:
    path: str
    line: int
    message: str
    target: str

    def __str__(self):
        return f"{self.path}:{self.line}: {self.message}: {self.target}"


class Tree:
    """The file paths of a repository snapshot and a reader for its Markdown documents."""

    def __init__(self, files, read):
        self.files = frozenset(files)
        self.directories = frozenset(posixpath.dirname(path) for path in self.files) - {""}
        self.directories |= {parent for directory in self.directories for parent in parents(directory)}
        self.read = read

    def documents(self):
        return sorted(path for path in self.files if path.endswith(".md"))


def parents(path):
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        yield path


def git(root, *arguments, env=None):
    return subprocess.run(["git", *arguments], cwd=root, env=env, check=True, capture_output=True).stdout


def working_tree(root):
    """The files of ROOT as they would be committed: tracked and untracked files that Git does not
    ignore and that still exist. Outside a Git work tree, every file below ROOT."""
    root = Path(root)
    # Name the given directory, not a repository that the environment of a hook points to.
    environment = {name: value for name, value in os.environ.items()
                   if name not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    try:
        listed = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", env=environment)
        files = {name for name in listed.decode().split("\0") if name and (root / name).is_file()}
    except (OSError, subprocess.CalledProcessError):
        files = set()
        for directory, subdirectories, names in os.walk(root):
            subdirectories[:] = [name for name in subdirectories if name != ".git"]
            base = Path(directory).relative_to(root).as_posix()
            files.update(name if base == "." else f"{base}/{name}" for name in names)
    return Tree(files, lambda path: (root / path).read_text(encoding="utf-8"))


def git_tree(root, tree):
    """The files of the Git tree TREE in the repository at ROOT."""
    files = [name for name in git(root, "ls-tree", "-r", "-z", "--name-only", tree).decode().split("\0") if name]
    documents = [path for path in files if path.endswith(".md")]
    texts = {}
    if documents:
        output = subprocess.run(["git", "cat-file", "--batch"], cwd=root, check=True, capture_output=True,
                                input="".join(f"{tree}:{path}\n" for path in documents).encode()).stdout
        offset = 0
        for path in documents:
            header_end = output.index(b"\n", offset)
            size = int(output[offset:header_end].split()[2])
            texts[path] = output[header_end + 1:header_end + 1 + size].decode("utf-8")
            offset = header_end + 1 + size + 1
    return Tree(files, texts.__getitem__)


def without_code_spans(text):
    return CODE_SPAN.sub(lambda match: " " * len(match.group(0)), text)


def heading_text(text):
    """The text that GitHub renders for a heading's inline Markdown."""
    parts = []
    position = 0
    for match in CODE_SPAN.finditer(text):
        parts.append(rendered(text[position:match.start()]))
        parts.append(match.group(2).strip() if match.group(2).strip() else match.group(2))
        position = match.end()
    parts.append(rendered(text[position:]))
    return "".join(parts)


def rendered(text):
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("*", "")
    # Underscores that open or close emphasis disappear; those inside a word stay.
    return re.sub(r"(?<![^\W_])_+|_+(?![^\W_])", "", text)


def slug(text):
    kept = []
    for character in heading_text(text).lower():
        category = unicodedata.category(character)
        if character in "-_" or category[0] in "LMN" or category == "Pc":
            kept.append(character)
        elif character == " ":
            kept.append("-")
    return "".join(kept)


def outside_fences(text):
    """Yield the line number and text of each line outside fenced code blocks."""
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        match = FENCE.match(line)
        if fence:
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) \
                    and not line[match.end():].strip():
                fence = None
            continue
        if match:
            fence = match.group(1)
            continue
        yield number, line


def anchors(text):
    """The fragments that link to places in a Markdown document."""
    found = set()
    counts = {}
    paragraph = []

    def add(heading):
        base = slug(heading)
        name = base
        while name in counts:
            counts[base] += 1
            name = f"{base}-{counts[base]}"
        counts[name] = 0
        found.add(name)

    for _, line in outside_fences(text):
        match = ATX.match(line)
        if match:
            add(CLOSING.sub("", match.group(2) or ""))
            paragraph = []
        elif paragraph and SETEXT.match(line):
            add("\n".join(paragraph))
            paragraph = []
        elif NOT_PARAGRAPH.match(line):
            paragraph = []
        else:
            paragraph.append(line.strip())
        for match in HTML_ANCHOR.finditer(without_code_spans(line)):
            found.add(match.group(1) if match.group(1) is not None else match.group(2))
    return found


def destination(text, start):
    """The link destination that starts at START, just after "](", or None."""
    while start < len(text) and text[start] in " \t":
        start += 1
    if text.startswith("<", start):
        end = text.find(">", start)
        return text[start + 1:end] if end >= 0 else None
    depth = 0
    end = start
    while end < len(text):
        character = text[end]
        if character == "\\":
            end += 2
            continue
        if character in " \t":
            break
        if character == "(":
            depth += 1
        elif character == ")":
            if not depth:
                break
            depth -= 1
        end += 1
    return text[start:end]


def links(text):
    """Yield the line number and target of each link in a Markdown document."""
    for number, line in outside_fences(text):
        reference = REFERENCE.match(line)
        if reference:
            target = reference.group(2)
            yield number, target[1:-1] if target.startswith("<") else target
            continue
        line = without_code_spans(line)
        for match in re.finditer(r"\]\(", line):
            target = destination(line, match.end())
            if target is not None:
                yield number, target
        for match in HTML_ATTRIBUTE.finditer(line):
            yield number, match.group(1) if match.group(1) is not None else match.group(2)


def check(tree):
    """Return the problems of every relative link in the documents of TREE."""
    cached = {}

    def anchors_of(path):
        if path not in cached:
            cached[path] = anchors(tree.read(path))
        return cached[path]

    problems = []
    for document in tree.documents():
        for number, target in links(tree.read(document)):
            message = problem(tree, document, target, anchors_of)
            if message:
                problems.append(Problem(document, number, message, target))
    return problems


def problem(tree, document, target, anchors_of):
    if not target or SCHEME.match(target) or target.startswith("//"):
        return None
    if target.startswith("/"):
        return "absolute path; link relative to the document"
    path, _, fragment = target.partition("#")
    path, fragment = unquote(path), unquote(fragment)
    if path:
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(document), path))
        if resolved == ".." or resolved.startswith("../"):
            return "link leaves the repository"
        if resolved not in tree.files and resolved not in tree.directories:
            return "missing file"
    else:
        resolved = document
    if not fragment:
        return None
    if LINE_NUMBER.match(fragment):
        return "line-number link; link the file or a heading instead"
    if resolved not in tree.files or not resolved.endswith(".md"):
        return "anchor in a file that is not Markdown"
    if fragment not in anchors_of(resolved):
        return "missing anchor"
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("root", nargs="?", default=str(ROOT), help="repository directory (default: this repository)")
    parser.add_argument("--tree", help="check this Git tree of the repository instead of its working tree")
    args = parser.parse_args(argv)
    tree = git_tree(args.root, args.tree) if args.tree else working_tree(args.root)
    problems = check(tree)
    for found in problems:
        print(found, file=sys.stderr)
    if problems:
        print(f"doc_links: {len(problems)} broken link{'s' if len(problems) > 1 else ''}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
