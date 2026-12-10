#!/usr/bin/env python3
"""Check archive reproducibility, provenance metadata, and draft verification."""

import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import package_release as package
import publish_release


COMMIT = "a" * 40
UPLOADS = "https://uploads.github.com/repos/owner/repo/releases"


def draft_release(release_id=1):
    return {"id": release_id, "draft": True, "upload_url": f"{UPLOADS}/{release_id}/assets{{?name,label}}"}


def uploaded_name(args):
    if args[:5] != ("api", "--method", "POST", "--header", "Content-Type: application/octet-stream"):
        return None
    url, flag, path = args[5:]
    if flag != "--input" or not url.endswith(f"/assets?name={path.name}"):
        raise AssertionError(f"unexpected upload {args}")
    return path.name


class PackageTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.source = package.ROOT
        self.inputs = root / "stages"
        self.output = root / "packages"
        for target, artifact in package.ARTIFACTS.items():
            staging = self.inputs / f"stage3-{artifact}-{COMMIT}"
            staging.mkdir(parents=True)
            binary = staging / "ccx-stage3"
            binary.write_bytes(f"test binary for {target}".encode())
            checksum = package.digest(binary)
            manifest = "bootstrap-macos.ccx" if "-macos-" in target else "bootstrap.ccx"
            lines = [f"commit {COMMIT}", f"target {target}", "options -O0 (default)",
                     f"invocation python3 tools/{manifest.removesuffix('.ccx')}.py seed output",
                     f"seed {'b' * 64} build/seed"]
            for i in range(1, 4):
                lines.append(f"$ compiler build {manifest} --target-file=targets/{target}.target -o build/ccx-stage{i}")
                lines.append(f"stage {i} {checksum}")
            lines.append("Stage 2 and Stage 3 are byte-identical")
            (staging / "bootstrap.log").write_text("\n".join(lines) + "\n")

    def pack(self):
        package.pack(self.source, self.inputs, self.output, COMMIT)

    def test_exact_bytes_and_manifest(self):
        self.pack()
        checksums = package.checksum_manifest(self.output)
        for target, artifact in package.ARTIFACTS.items():
            binary = self.inputs / f"stage3-{artifact}-{COMMIT}" / "ccx-stage3"
            archive = package.checked_package(self.output, target, checksums)
            with tarfile.open(archive) as tar:
                files = {member.name.split("/", 1)[-1]: member for member in tar.getmembers() if member.isfile()}
                self.assertEqual(set(files), {*package.package_members(self.source), "bin/ccx", "BUILDINFO"})
                self.assertEqual(tar.extractfile(files["bin/ccx"]).read(), binary.read_bytes())
                readme = tar.extractfile(files["share/doc/ccx/README.md"]).read().decode("utf-8")
                self.assertIn('src="assets/ccx.svg"', readme)
                logo = tar.extractfile(files["share/doc/ccx/assets/ccx.svg"]).read()
                self.assertEqual(logo, (self.source / "assets/ccx.svg").read_bytes())
                info = tar.extractfile(files["BUILDINFO"]).read().decode()
                for line in (f"commit {COMMIT}", f"target {target}", f"bin/ccx sha256:{package.digest(binary)}",
                             "stage 3 command compiler build", "bootstrap python3 tools/"):
                    self.assertIn(line, info)
                self.assertEqual(files["bin/ccx"].mode, 0o755)
                self.assertEqual(files["BUILDINFO"].mode, 0o644)
                self.assertTrue(all(entry.uid == entry.gid == entry.mtime == 0 for entry in tar.getmembers()))
        self.pack()
        self.assertEqual(checksums, package.checksum_manifest(self.output))

    def test_refuses_changed_compiler(self):
        artifact = package.ARTIFACTS["x86-64-macos-lp64"]
        (self.inputs / f"stage3-{artifact}-{COMMIT}" / "ccx-stage3").write_text("changed")
        with self.assertRaisesRegex(package.PackageError, "Stage 3 digest"):
            self.pack()
        self.assertFalse((self.output / "SHA256SUMS").exists())

    def test_draft_with_incomplete_upload_is_never_published(self):
        self.pack()
        notes = self.output / "notes"
        notes.write_text("Release notes\n")
        draft = draft_release()
        with patch.object(publish_release, "release_for_tag", return_value=draft), \
             patch.object(publish_release, "release_assets", return_value={}) as listed, \
             patch.object(publish_release.time, "sleep") as sleep, \
             patch.object(publish_release, "gh") as commands:
            with self.assertRaisesRegex(package.PackageError, "draft assets do not match"):
                publish_release.publish("owner/repo", "v0.1.0", self.output, notes)
            uploads = [uploaded_name(command.args) for command in commands.call_args_list]
            self.assertEqual(sorted(uploads), sorted([*package.checksum_manifest(self.output), "SHA256SUMS"]))
            self.assertTrue(all(command.args[5].startswith(f"{UPLOADS}/1/assets?") for command in commands.call_args_list))
            self.assertEqual([call.args for call in sleep.call_args_list], [(2,), (4,), (8,), (16,)])
            self.assertEqual(listed.call_count, 6)

    def test_publishing_backfill_preserves_latest(self):
        self.pack()
        notes = self.output / "notes"
        notes.write_text("Release notes\n")
        checksums = package.checksum_manifest(self.output)
        checksums["SHA256SUMS"] = package.digest(self.output / "SHA256SUMS")
        assets = {name: {"digest": f"sha256:{sha}", "state": "uploaded"} for name, sha in checksums.items()}
        draft = draft_release()
        published = [
            {"tag_name": "v0.2.0", "draft": False, "prerelease": False},
            {"tag_name": "v2.0.0", "draft": True, "prerelease": False},
            {"tag_name": "v3.0.0-rc.1", "draft": False, "prerelease": True},
        ]
        with patch.object(publish_release, "release_for_tag", return_value=draft), \
             patch.object(publish_release, "release_assets", return_value=assets), \
             patch.object(publish_release, "releases", return_value=published), \
             patch.object(publish_release, "gh", return_value=json.dumps(draft)) as commands:
            publish_release.publish("owner/repo", "v0.1.1", self.output, notes)
            self.assertIn("make_latest=false", commands.call_args.args)
            publish_release.publish("owner/repo", "v0.10.0", self.output, notes)
            self.assertIn("make_latest=true", commands.call_args.args)

    def test_draft_assets_checked_before_publication(self):
        self.pack()
        notes = self.output / "notes"
        notes.write_text("Release notes\n")
        checksums = package.checksum_manifest(self.output)
        checksums["SHA256SUMS"] = package.digest(self.output / "SHA256SUMS")
        assets = {"SHA256SUMS": {"id": 4, "digest": "sha256:bad", "state": "uploaded"}}
        draft = draft_release()

        def gh(*args):
            if name := uploaded_name(args):
                assets[name] = {"id": 5, "digest": f"sha256:{checksums[name]}", "state": "uploaded"}
            elif args[:3] == ("api", "--method", "DELETE"):
                assets.pop("SHA256SUMS")
            elif args[:3] == ("api", "--method", "PATCH"):
                self.assertEqual(assets.keys(), checksums.keys())
                self.assertIn("make_latest=false", args)
                draft["draft"] = False
            else:
                return json.dumps(draft)
            return ""

        with patch.object(publish_release, "release_for_tag", return_value=draft), \
             patch.object(publish_release, "release_assets", side_effect=lambda *_: dict(assets)), \
             patch.object(publish_release, "gh", side_effect=gh) as commands:
            publish_release.publish("owner/repo", "v0.1.0-rc.1", self.output, notes)
            self.assertFalse(draft["draft"])
            commands.reset_mock()
            publish_release.publish("owner/repo", "v0.1.0-rc.1", self.output, notes)
            commands.assert_not_called()

    def test_new_draft_is_used_without_listing_it(self):
        self.pack()
        notes = self.output / "notes"
        notes.write_text("Release notes\n")
        checksums = package.checksum_manifest(self.output)
        checksums["SHA256SUMS"] = package.digest(self.output / "SHA256SUMS")
        draft = draft_release(7)
        assets = {}
        listings = []

        def gh(*args):
            if args == ("api", "repos/owner/repo/git/ref/tags/v0.1.0-rc.2"):
                return "{}"
            if args[:4] == ("api", "--method", "POST", "repos/owner/repo/releases"):
                fields = args[4:]
                for field in ("tag_name=v0.1.0-rc.2", "name=CCX 0.1.0-rc.2", "body=Release notes",
                              "draft=true", "prerelease=true"):
                    self.assertIn(field, fields)
                return json.dumps(draft)
            if name := uploaded_name(args):
                self.assertTrue(args[5].startswith(f"{UPLOADS}/7/assets?"))
                assets[name] = {"id": 5, "digest": f"sha256:{checksums[name]}", "state": "uploaded"}
            elif args[:4] == ("api", "--method", "PATCH", "repos/owner/repo/releases/7"):
                draft["draft"] = False
            else:
                self.assertEqual(args, ("api", "repos/owner/repo/releases/7"))
                return json.dumps(draft)
            return ""

        def release_assets(repo, release_id):
            self.assertEqual(release_id, 7)
            listings.append(dict(assets))
            # The first listing after the uploads still lags behind them.
            return {} if len(listings) == 2 else dict(assets)

        with patch.object(publish_release, "release_for_tag", return_value=None) as lookup, \
             patch.object(publish_release, "release_assets", side_effect=release_assets), \
             patch.object(publish_release.time, "sleep") as sleep, \
             patch.object(publish_release, "gh", side_effect=gh):
            publish_release.publish("owner/repo", "v0.1.0-rc.2", self.output, notes)
        lookup.assert_called_once()
        sleep.assert_called_once_with(2)
        self.assertFalse(draft["draft"])
        self.assertEqual(assets.keys(), checksums.keys())

    def test_missing_tag_creates_no_draft(self):
        self.pack()
        notes = self.output / "notes"
        notes.write_text("Release notes\n")
        missing = subprocess.CalledProcessError(1, ["gh"])
        with patch.object(publish_release, "release_for_tag", return_value=None), \
             patch.object(publish_release, "gh", side_effect=missing) as commands:
            with self.assertRaises(subprocess.CalledProcessError):
                publish_release.publish("owner/repo", "v0.1.0", self.output, notes)
        commands.assert_called_once_with("api", "repos/owner/repo/git/ref/tags/v0.1.0")


if __name__ == "__main__":
    unittest.main()
