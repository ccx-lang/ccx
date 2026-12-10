#!/usr/bin/env python3
"""Package the exact verified Stage 3 compilers and smoke-test the resulting archives."""

import argparse
import gzip
import hashlib
import io
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
import tempfile

from changelog import ChangeError, ROOT, version_source


ARTIFACTS = {
    "aarch64-linux-lp64": "linux-aarch64-linux-lp64",
    "x86-64-linux-lp64": "linux-x86-64-linux-lp64",
    "riscv64-linux-lp64": "linux-riscv64-linux-lp64",
    "aarch64-macos-lp64": "macos-aarch64-macos-lp64",
    "x86-64-macos-lp64": "macos-x86-64-macos-lp64-rosetta",
}
DOCS = ("README.md", "LICENSE", "CHANGELOG.md", "assets/ccx.svg")
SHA256 = r"[0-9a-f]{64}"
COMMIT = r"[0-9a-f]{40}"


class PackageError(Exception):
    pass


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def archive_name(target):
    return f"ccx-{target}.tar.gz"


def logged_metadata(log, version, commit, target, binary):
    if f"commit {commit}" not in log.splitlines() or f"target {target}" not in log.splitlines():
        raise PackageError(f"{target}: bootstrap log does not identify the requested clean checkout and target")
    if "Stage 2 and Stage 3 are byte-identical" not in log.splitlines():
        raise PackageError(f"{target}: bootstrap did not record Stage 2 and Stage 3 equality")
    stages = re.findall(rf"^stage ([123]) ({SHA256})$", log, re.M)
    seeds = re.findall(rf"^seed ({SHA256}) .+$", log, re.M)
    options = re.findall(r"^options (.+)$", log, re.M)
    invocations = re.findall(r"^invocation (.+)$", log, re.M)
    if [key for key, _ in stages] != ["1", "2", "3"] or not (len(seeds) == len(options) == len(invocations) == 1):
        raise PackageError(f"{target}: incomplete bootstrap metadata")
    if stages[1][1] != stages[2][1] or stages[2][1] != digest(binary):
        raise PackageError(f"{target}: uploaded compiler does not match the verified Stage 3 digest")
    manifest = "bootstrap-macos.ccx" if "-macos-" in target else "bootstrap.ccx"
    commands = []
    for line in log.splitlines():
        if line.startswith("$ ") and f" build {manifest} " in line:
            args = shlex.split(line[2:])
            if args and Path(args[-1]).name == f"ccx-stage{len(commands) + 1}":
                commands.append(line[2:])
    if len(commands) != 3:
        raise PackageError(f"{target}: missing bootstrap build commands")
    return "\n".join((
        f"version {version}", f"commit {commit}", f"target {target}", f"manifest {manifest}", f"options {options[0]}",
        f"bootstrap {invocations[0]}", f"seed sha256:{seeds[0]}",
        *(f"stage {index} sha256:{value}" for index, value in stages),
        f"bin/ccx sha256:{stages[-1][1]}",
        *(f"stage {i} command {command}" for i, command in enumerate(commands, 1)),
        "",
    )).encode("utf-8")


def package_members(root):
    targets = sorted(path for path in (root / "targets").iterdir()
                     if path.is_file() and path.name.endswith((".target", ".target.reloc", ".imports")))
    if not targets:
        raise PackageError("target descriptions are missing")
    files = {f"lib/ccx/targets/{path.name}": path for path in targets}
    files.update({f"share/doc/ccx/{name}": root / name for name in DOCS})
    return files


def write_archive(path, top, files):
    directories = {parent.as_posix() for name in files for parent in Path(top, name).parents if parent.name}
    entries = {directory: None for directory in directories}
    entries.update({f"{top}/{name}": data for name, data in files.items()})
    with path.open("wb") as raw, gzip.GzipFile(fileobj=raw, filename="", mode="wb", mtime=0) as zipped:
        with tarfile.open(fileobj=zipped, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            for name, data in sorted(entries.items()):
                info = tarfile.TarInfo(name)
                if data is None:
                    info.type = tarfile.DIRTYPE
                    info.mode = 0o755
                    archive.addfile(info)
                else:
                    info.mode = 0o755 if name == f"{top}/bin/ccx" else 0o644
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))


def pack(root, inputs, output, commit):
    _, _, current = version_source(root)
    version = current[1]
    if not re.fullmatch(COMMIT, commit):
        raise PackageError("expected a full source commit SHA")
    shared = {name: path.read_bytes() for name, path in package_members(root).items()}
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".pack-", dir=output) as temporary:
        scratch = Path(temporary)
        for target, artifact in ARTIFACTS.items():
            incoming = inputs / f"stage3-{artifact}-{commit}"
            binary = incoming / "ccx-stage3"
            info = logged_metadata((incoming / "bootstrap.log").read_text(encoding="utf-8"),
                                   version, commit, target, binary)
            write_archive(scratch / archive_name(target), f"ccx-{version}-{target}",
                          {**shared, "bin/ccx": binary.read_bytes(), "BUILDINFO": info})
        sums = "".join(f"{digest(scratch / name)}  {name}\n"
                       for name in sorted(archive_name(target) for target in ARTIFACTS))
        (scratch / "SHA256SUMS").write_text(sums, encoding="ascii")
        for path in sorted(scratch.glob("*.tar.gz")):
            path.replace(output / path.name)
        (scratch / "SHA256SUMS").replace(output / "SHA256SUMS")


def checksum_manifest(directory):
    expected_names = {archive_name(target) for target in ARTIFACTS}
    checksums = {}
    for line in (directory / "SHA256SUMS").read_text(encoding="ascii").splitlines():
        fields = re.fullmatch(rf"({SHA256})  (ccx-[a-z0-9-]+\.tar\.gz)", line)
        if not fields or fields[2] not in expected_names or fields[2] in checksums:
            raise PackageError(f"unexpected SHA256SUMS entry: {line}")
        checksums[fields[2]] = fields[1]
    if checksums.keys() != expected_names:
        raise PackageError("SHA256SUMS does not list all five packages")
    return checksums


def checked_package(directory, target, sums):
    path = directory / archive_name(target)
    if digest(path) != sums[path.name]:
        raise PackageError(f"{path.name}: SHA-256 mismatch")
    return path


def smoke(root, directory, target, runner):
    _, _, current = version_source(root)
    version = current[1]
    archive_path = checked_package(directory, target, checksum_manifest(directory))
    top = f"ccx-{version}-{target}"
    names = {f"{top}/{name}" for name in (*package_members(root), "bin/ccx", "BUILDINFO")}
    dirs = {parent.as_posix() for name in names for parent in Path(name).parents if parent.name}
    with tempfile.TemporaryDirectory(prefix="ccx-package-") as temporary:
        scratch = Path(temporary)
        with tarfile.open(archive_path) as archive:
            members = archive.getmembers()
            if len(members) != len(names | dirs) or {member.name for member in members} != names | dirs:
                raise PackageError(f"{archive_path.name}: unexpected archive contents")
            for member in members:
                expected_mode = 0o755 if member.name in dirs or member.name == f"{top}/bin/ccx" else 0o644
                expected_type = tarfile.DIRTYPE if member.name in dirs else tarfile.REGTYPE
                if member.type != expected_type or member.mode != expected_mode or member.uid or member.gid:
                    raise PackageError(f"{archive_path.name}: invalid metadata for {member.name}")
                path = scratch / member.name
                if member.isdir():
                    path.mkdir(parents=True, exist_ok=True)
                else:
                    path.write_bytes(archive.extractfile(member).read())
                    path.chmod(expected_mode)
        compiler = scratch / top / "bin/ccx"
        actual = subprocess.check_output([*runner, compiler, "--version"], cwd=scratch, text=True)
        if actual != f"ccx {version}\n":
            raise PackageError(f"{target}: unexpected version output {actual!r}")
        (scratch / "example.ccx").write_text("module example;\nint main(void) { return 0; }\n", encoding="ascii")
        subprocess.run([*runner, compiler, f"--target={target}", "--emit=exe", "example.ccx", "-o", "example"],
                       check=True, cwd=scratch)
        subprocess.run([*runner, scratch / "example"], check=True, cwd=scratch)
    print(f"{archive_path.name}: {version} compiled and ran the example", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    packaging = sub.add_parser("pack")
    packaging.add_argument("artifacts", type=Path)
    packaging.add_argument("output", type=Path)
    packaging.add_argument("--commit", required=True)
    validation = sub.add_parser("smoke")
    validation.add_argument("packages", type=Path)
    validation.add_argument("target", choices=ARTIFACTS)
    validation.add_argument("--runner", action="append", default=[])
    args = parser.parse_args()
    try:
        if args.command == "pack":
            pack(ROOT, args.artifacts, args.output, args.commit)
        else:
            smoke(ROOT, args.packages, args.target, args.runner)
    except (ChangeError, PackageError, OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
