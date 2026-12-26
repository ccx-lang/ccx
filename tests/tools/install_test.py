#!/usr/bin/env python3
"""Exercise installer downloads, installation, and recovery without network access."""

import fcntl
import os
from pathlib import Path
import platform
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import package_release as package


def example_name(version):
    # Releases before 0.2.0 compile a single source file only as C.
    return "example.c" if version.startswith("0.1.") else "example.ccx"


class InstallTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.prefix = self.root / "local ccx"
        self.current = self.prefix / "bin/ccx"
        self.stubs = self.root / "stubs"
        self.stubs.mkdir()
        # A killed installer leaves its downloads in TMPDIR, so keep them in the test directory.
        self.temporary = self.root / "tmp"
        self.temporary.mkdir()
        system = "macos" if platform.system() == "Darwin" else "linux"
        machine = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86-64",
                   "riscv64": "riscv64"}[platform.machine()]
        if system == "macos" and machine == "x86-64":
            translated = subprocess.run(["/usr/sbin/sysctl", "-in", "sysctl.proc_translated"],
                                        capture_output=True, text=True, timeout=15).stdout.strip()
            if translated == "1":
                machine = "aarch64"
        self.target = f"{machine}-{system}-lp64"

    def stub(self, name, text):
        path = self.stubs / name
        path.write_text("#!/bin/sh\n" + text + "\n")
        path.chmod(0o755)

    def package(self, version, works=True, active=True, status=0, installed_status=0):
        """Write a release whose compiler optionally builds a failing example, exits with STATUS after
        compiling, or exits with INSTALLED_STATUS after printing its version from the installed path."""
        downloads = self.root / f"v{version}"
        downloads.mkdir(exist_ok=True)
        archive = downloads / package.archive_name(self.target)
        bin_code = f"""#!/bin/sh
if [ "$1" = --version ]; then
    case "$0" in */.install-stage.*/*) echo 'ccx {version}'; exit ;; esac
    [ "{int(active)}" = 1 ] || exit 8
    echo 'ccx {version}'
    exit {installed_status}
fi
test "$1" = --target={self.target} || exit 2
test "$3" = {example_name(version)} && test -f "$3" && test "$4" = -o || exit 3
case "$3" in *.ccx) [ "$(sed -n 1p "$3")" = 'module example;' ] || exit 3 ;; esac
# The temporary directory may forbid execution, so the installer builds its example under the prefix.
case "$0" in
    */.install-stage.*/*) case "$PWD" in */lib/ccx/.install-stage.*/example) ;; *) exit 4 ;; esac ;;
esac
printf '#!/bin/sh\\nexit {0 if works else 8}\\n' > "$5"
chmod +x "$5"
exit {status}
"""
        files = {"BUILDINFO": f"version {version}\n".encode(), "bin/ccx": bin_code.encode(),
                 f"lib/ccx/targets/{self.target}.target": b"Package target\n"}
        package.write_archive(archive, f"ccx-{version}-{self.target}", files)
        (downloads / "SHA256SUMS").write_text(f"{package.digest(archive)}  {archive.name}\n")
        return downloads

    def install(self, downloads, *options, error=None, status=0):
        env = {**os.environ, "CCX_PREFIX": str(self.prefix), "CCX_VERSION": "latest", "TMPDIR": str(self.temporary),
               "PATH": str(self.stubs) + os.pathsep + os.environ["PATH"]}
        if downloads is None:
            env.pop("CCX_DOWNLOAD_URL", None)
        else:
            env["CCX_DOWNLOAD_URL"] = downloads.as_uri()
        result = subprocess.run(["sh", package.ROOT / "install.sh", *options], env=env, cwd=self.root,
                                capture_output=True, text=True)
        if error:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(error, result.stderr)
        else:
            self.assertEqual(result.returncode, status, result.stderr)
        return result

    def active(self, version, directory=None):
        if directory is None:
            directory = self.prefix / f"lib/ccx/{version}"
        self.assertEqual(Path(os.readlink(self.current)), directory / "bin/ccx")
        self.assertEqual(subprocess.check_output([self.current, "--version"], text=True, cwd=self.root),
                         f"ccx {version}\n")
        work = self.root / "example"
        work.mkdir(exist_ok=True)
        name = example_name(version)
        (work / name).write_text(("module example;\n" if name.endswith(".ccx") else "") +
                                 "int main(void) { return 0; }\n")
        subprocess.run([self.current, f"--target={self.target}", "--emit=exe", name, "-o", "program"],
                       check=True, cwd=work)
        subprocess.run([work / "program"], check=True, cwd=work)

    def test_default_download_urls(self):
        version = "0.2.0"
        downloads = shlex.quote(str(self.package(version)))
        urls = self.root / "urls"
        self.stub("curl", f'''printf '%s\\n' "$2" >> {shlex.quote(str(urls))}
cp {downloads}/"${{2##*/}}" "$4"''')
        releases = "https://github.com/ccx-lang/ccx/releases"
        for options, base in (((), f"{releases}/latest/download"),
                              (("--version", f"v{version}"), f"{releases}/download/v{version}")):
            with self.subTest(options=options):
                urls.write_text("")
                self.install(None, *options)
                self.assertEqual(urls.read_text().splitlines(),
                                 [f"{base}/SHA256SUMS", f"{base}/{package.archive_name(self.target)}"])
                self.active(version)

    def test_install_reinstall_and_keep_previous(self):
        for version in ("0.1.0", "0.2.0", "0.3.0", "0.3.0"):
            self.install(self.package(version))
            self.active(version)
        paths = self.prefix / "lib/ccx"
        self.assertEqual(sorted(path.name for path in paths.iterdir() if path.is_dir()), ["0.2.0", "0.3.0"])
        binary = paths / "0.3.0/bin/ccx"
        binary.write_text("damaged")
        self.install(self.package("0.3.0"))
        repaired = Path(os.readlink(self.current)).parents[1]
        self.assertRegex(repaired.name, r"^0\.3\.0\.repair\.[A-Za-z0-9]{8}$")
        self.active("0.3.0", repaired)
        self.assertEqual(binary.read_text(), "damaged")
        self.assertTrue((paths / "0.2.0/bin/ccx").exists())
        self.install(self.package("0.3.0"))
        self.active("0.3.0", repaired)

    def test_interrupted_same_version_repair_keeps_compiler_and_retries(self):
        downloads = self.package("0.1.0")
        self.install(downloads)
        versions = self.prefix / "lib/ccx"
        # An older installer could leave this directory after it was killed.
        (versions / ".install-lock").mkdir()
        with (versions / "0.1.0/BUILDINFO").open("a") as info:
            info.write("local damage\n")
        mv = shlex.quote(shutil.which("mv"))
        self.stub("mv", f'case "${{2:-}}" in */next) kill -KILL "$PPID"; exit ;; esac\nexec {mv} "$@"')
        self.install(downloads, status=-signal.SIGKILL)
        self.active("0.1.0")
        (self.stubs / "mv").unlink()
        self.install(downloads)
        selected = Path(os.readlink(self.current)).parents[1]
        self.assertNotEqual(selected, versions / "0.1.0")
        self.active("0.1.0", selected)
        self.assertEqual(list(versions.glob(".install-stage.*")), [])
        self.assertEqual(list(self.current.parent.glob(".install-links.*")), [])

    def test_live_lock_excludes_installation(self):
        downloads = self.package("0.1.0")
        self.install(downloads)
        # Both flock(1) and the perl fallback on macOS take a flock(2) lock on this file.
        with (self.prefix / "lib/ccx/.install.lock").open("a") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.install(self.package("0.2.0"), error="another installation")
            self.active("0.1.0")
        self.install(self.package("0.2.0"))
        self.active("0.2.0")

    def test_corrupt_archive_never_creates_prefix(self):
        downloads = self.package("0.1.0")
        (downloads / package.archive_name(self.target)).write_bytes(b"incomplete download")
        self.install(downloads, error="SHA-256 mismatch")
        self.assertFalse(self.prefix.exists())

    def test_unsupported_platform_and_occupied_path(self):
        downloads = self.package("0.1.0")
        self.stub("uname", "echo unsupported")
        self.install(downloads, error="unsupported platform")
        self.assertFalse(self.prefix.exists())
        (self.stubs / "uname").unlink()
        self.current.parent.mkdir(parents=True)
        self.current.write_text("other compiler")
        self.install(downloads, error="will not overwrite")
        self.assertEqual(self.current.read_text(), "other compiler")

    def test_upgrade_rollback_before_switch(self):
        self.install(self.package("0.1.0"))
        self.install(self.package("0.2.0", works=False), error="installation example")
        self.active("0.1.0")
        mv = shlex.quote(shutil.which("mv"))
        self.stub("mv", f'case "${{2:-}}" in */next) exit 9 ;; esac\nexec {mv} "$@"')
        self.install(self.package("0.2.0"), error="could not switch")
        self.active("0.1.0")
        self.assertEqual([path.name for path in (self.prefix / "lib/ccx").iterdir() if path.is_dir()], ["0.1.0"])

    def test_compiler_exit_status_counts(self):
        self.install(self.package("0.1.0"))
        # The example runs, but the compiler that built it reports a failure.
        self.install(self.package("0.2.0", status=1), error="installation example")
        self.active("0.1.0")
        self.install(self.package("0.2.0", installed_status=1), error="installed compiler version")
        self.active("0.1.0")
        self.assertEqual([path.name for path in (self.prefix / "lib/ccx").iterdir() if path.is_dir()], ["0.1.0"])

    def test_failed_final_verification_restores_link(self):
        self.install(self.package("0.1.0"))
        self.install(self.package("0.2.0", active=False), error="installed compiler version")
        self.active("0.1.0")
        self.assertEqual([path.name for path in (self.prefix / "lib/ccx").iterdir() if path.is_dir()], ["0.1.0"])

    def test_example_follows_version(self):
        self.install(self.package("0.1.0"), "--version", "v0.1.0")
        self.active("0.1.0")
        self.install(self.package("0.2.0"), "--version", "v0.2.0")
        self.active("0.2.0")

    def test_prerelease_requires_explicit_version(self):
        downloads = self.package("0.1.0-rc.1")
        self.install(downloads, error="latest must be a stable")
        self.install(downloads, "--version", "v0.1.0-rc.2", error="expected version")
        self.install(downloads, "--version", "v0.1.0-rc.1")
        self.active("0.1.0-rc.1")


if __name__ == "__main__":
    unittest.main()
