#!/usr/bin/env python3
"""Fill and verify a release draft before making it public."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlencode

from changelog import STABLE, VERSION
from package_release import PackageError, checksum_manifest, digest


def gh(*args):
    return subprocess.check_output(["gh", *map(str, args)], text=True)


def releases(repo):
    pages = json.loads(gh("api", "--paginate", "--slurp", f"repos/{repo}/releases?per_page=100"))
    return [release for page in pages for release in page]


def release_for_tag(repo, tag):
    matches = [release for release in releases(repo) if release["tag_name"] == tag]
    if len(matches) > 1:
        raise PackageError(f"more than one Release for {tag}")
    return matches[0] if matches else None


def make_latest(repo, tag):
    if not re.fullmatch(f"v{STABLE}", tag):
        return False
    version = tuple(map(int, tag[1:].split(".")))
    # The release job serializes this read and the following publication across tags.
    published = (tuple(map(int, release["tag_name"][1:].split("."))) for release in releases(repo)
                 if not release["draft"] and not release["prerelease"] and
                 re.fullmatch(f"v{STABLE}", release["tag_name"]))
    return all(version > other for other in published)


def release_assets(repo, release_id):
    pages = json.loads(gh("api", "--paginate", "--slurp",
                          f"repos/{repo}/releases/{release_id}/assets?per_page=100"))
    return {asset["name"]: asset for page in pages for asset in page}


def create_draft(repo, tag, body, prerelease):
    # The Releases list can miss a new draft for a moment, so callers keep the returned Release.
    gh("api", f"repos/{repo}/git/ref/tags/{tag}")
    return json.loads(gh("api", "--method", "POST", f"repos/{repo}/releases", "-f", f"tag_name={tag}",
                         "-f", f"name=CCX {tag[1:]}", "-f", f"body={body}", "-F", "draft=true",
                         "-F", f"prerelease={str(prerelease).lower()}"))


def upload_asset(release, path):
    url = release["upload_url"].split("{", 1)[0]
    gh("api", "--method", "POST", "--header", "Content-Type: application/octet-stream",
       f"{url}?{urlencode({'name': path.name})}", "--input", path)


def assets_match(repo, release_id, expected):
    assets = release_assets(repo, release_id)
    return assets.keys() == expected.keys() and all(
        assets[name]["state"] == "uploaded" and assets[name].get("digest") == f"sha256:{checksum}"
        for name, checksum in expected.items()
    )


def publish(repo, tag, directory, notes):
    matched = release_for_tag(repo, tag)
    if matched and not matched["draft"]:
        print(f"{tag} is already public")
        return
    expected = checksum_manifest(directory)
    expected["SHA256SUMS"] = digest(directory / "SHA256SUMS")
    for name, checksum in expected.items():
        if digest(directory / name) != checksum:
            raise PackageError(f"{name}: local SHA-256 mismatch")

    prerelease = "-rc." in tag
    body = notes.read_text(encoding="utf-8").strip()
    if matched is None:
        matched = create_draft(repo, tag, body, prerelease)
    release_id = matched["id"]
    existing = release_assets(repo, release_id)
    if existing.keys() - expected.keys():
        raise PackageError(f"{tag}: draft contains unexpected assets")
    for name, checksum in expected.items():
        asset = existing.get(name)
        if asset and asset["state"] == "uploaded" and asset.get("digest") == f"sha256:{checksum}":
            continue
        if asset:
            current = json.loads(gh("api", f"repos/{repo}/releases/{release_id}"))
            if not current["draft"]:
                raise PackageError(f"{tag}: Release is already public")
            gh("api", "--method", "DELETE", f"repos/{repo}/releases/assets/{asset['id']}")
        upload_asset(matched, directory / name)

    # A finished upload can take a moment to appear in the asset list.
    delays = [2, 4, 8, 16]
    while not assets_match(repo, release_id, expected):
        if not delays:
            raise PackageError(f"{tag}: draft assets do not match SHA256SUMS")
        time.sleep(delays.pop(0))
    current = json.loads(gh("api", f"repos/{repo}/releases/{release_id}"))
    if not current["draft"]:
        print(f"{tag} is already public")
        return
    gh("api", "--method", "PATCH", f"repos/{repo}/releases/{release_id}", "-F", "draft=false",
       "-F", f"prerelease={str(prerelease).lower()}", "-f", f"make_latest={str(make_latest(repo, tag)).lower()}",
       "-f", f"name=CCX {tag[1:]}", "-f", f"body={body}")
    print(f"Published {tag}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo")
    parser.add_argument("tag")
    operation = parser.add_subparsers(dest="operation", required=True)
    operation.add_parser("status")
    publishing = operation.add_parser("publish")
    publishing.add_argument("archive_dir", type=Path)
    publishing.add_argument("notes", type=Path)
    args = parser.parse_args()
    try:
        if not re.fullmatch(f"v{VERSION}", args.tag):
            raise PackageError("expected a vX.Y.Z or vX.Y.Z-rc.N tag")
        if args.operation == "status":
            release = release_for_tag(args.repo, args.tag)
            print("public" if release and not release["draft"] else "pending")
        else:
            publish(args.repo, args.tag, args.archive_dir, args.notes)
    except (PackageError, OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
