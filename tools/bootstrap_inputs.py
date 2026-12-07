"""Inputs and checkout state that the bootstrap verification tools record."""

import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def source_inputs(manifest, target):
    """Yield the manifest, its sources, the target description and the files the target reads.

    Paths are relative to the repository root, the working directory of both tools.
    """
    yield manifest
    for line in manifest.read_text().splitlines():
        fields = line.split()
        if fields and fields[0] == "module":
            yield Path(fields[2])
        elif fields and fields[0] == "import-library":
            yield Path(line.split(maxsplit=1)[1].strip())
    yield target
    for rule in target.read_text().splitlines():
        tokens = rule.split()
        if tokens and tokens[0] == "rules.from":
            yield target.with_name(tokens[1].rstrip(";") + ".target")
        elif tokens and tokens[0] == "imports.from":
            yield target.with_name(tokens[1].rstrip(";"))
    # ELF targets read their relocation rules from TARGET.reloc next to the description.
    relocations = target.with_name(target.name + ".reloc")
    if relocations.exists():
        yield relocations


def git_state():
    """Describe the checked-out commit and any local changes, or None outside git."""
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
                                         stderr=subprocess.DEVNULL).strip()
        changes = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all"],
                                          cwd=ROOT, text=True, stderr=subprocess.DEVNULL).splitlines()
    except (OSError, subprocess.CalledProcessError):
        return None
    return commit, changes
