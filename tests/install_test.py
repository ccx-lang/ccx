#!/usr/bin/env python3
"""Exercise the installer with local download URLs and injected installation failures."""

import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import package_release as package


class InstallTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.prefix = self.root / "local ccx"
        self.current = self.prefix / "bin/ccx"
        self.stubs = self.root / "stubs"
        self.stubs.mkdir()
        system = "macos" if platform.system() == "Darwin" else "linux"
        machine = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86-64",
                   "riscv64": "riscv64"}[platform.machine()]
        if system == "macos" and machine == "x86-64":
            translated = subprocess.run(["/usr/sbin/sysctl", "-in", "sysctl.proc_translated"],
                                        capture_output=True, text=True).stdout.strip()
            if translated == "1":
                machine = "aarch64"
        self.target = f"{machine}-{system}-lp64"

    def stub(self, name, text):
        path = self.stubs / name
        path.write_text("#!/bin/sh\n" + text + "\n")
        path.chmod(0o755)

    def package(self, version, works=True, active=True):
        downloads = self.root / f"v{version}"
        downloads.mkdir(exist_ok=True)
        archive = downloads / package.archive_name(self.target)
        bin_code = f"""#!/bin/sh
if [ "$1" = --version ]; then
    case "$0" in */.stage.*/*) ;; *) [ "{int(active)}" = 1 ] || exit 8 ;; esac
    echo 'ccx {version}'
    exit
fi
test "$1" = --target={self.target} || exit 2
test "$3" = example.c && test -f "$3" && test "$4" = -o || exit 3
printf '#!/bin/sh\\nexit {0 if works else 8}\\n' > "$5"
chmod +x "$5"
"""
        files = {"BUILDINFO": f"version {version}\n".encode(), "bin/ccx": bin_code.encode(),
                 f"lib/ccx/targets/{self.target}.target": b"Package target\n"}
        package.write_archive(archive, f"ccx-{version}-{self.target}", files)
        (downloads / "SHA256SUMS").write_text(f"{package.digest(archive)}  {archive.name}\n")
        return downloads

    def install(self, downloads, *options, error=None):
        env = {**os.environ, "CCX_DOWNLOAD_URL": downloads.as_uri(),
               "CCX_PREFIX": str(self.prefix), "CCX_VERSION": "latest",
               "PATH": str(self.stubs) + os.pathsep + os.environ["PATH"]}
        result = subprocess.run(["sh", package.ROOT / "install.sh", *options], env=env, cwd=self.root,
                                capture_output=True, text=True)
        if error:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(error, result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def active(self, version):
        self.assertEqual(os.readlink(self.current), str(self.prefix / f"lib/ccx/{version}/bin/ccx"))
        self.assertEqual(subprocess.check_output([self.current, "--version"], text=True, cwd=self.root),
                         f"ccx {version}\n")
        work = self.root / "example"
        work.mkdir(exist_ok=True)
        (work / "example.c").write_text("int main(void) { return 0; }\n")
        subprocess.run([self.current, f"--target={self.target}", "--emit=exe", "example.c", "-o", "program"],
                       check=True, cwd=work)
        subprocess.run([work / "program"], check=True, cwd=work)

    def test_install_reinstall_and_keep_previous(self):
        for version in ("0.1.0", "0.2.0", "0.3.0", "0.3.0"):
            self.install(self.package(version))
            self.active(version)
        paths = self.prefix / "lib/ccx"
        self.assertEqual(sorted(path.name for path in paths.iterdir()), ["0.2.0", "0.3.0"])
        binary = paths / "0.3.0/bin/ccx"
        binary.write_text("damaged")
        self.install(self.package("0.3.0"))
        self.active("0.3.0")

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
        self.assertEqual([path.name for path in (self.prefix / "lib/ccx").iterdir()], ["0.1.0"])

    def test_failed_final_verification_restores_link(self):
        self.install(self.package("0.1.0"))
        self.install(self.package("0.2.0", active=False), error="installed compiler version")
        self.active("0.1.0")
        self.assertEqual([path.name for path in (self.prefix / "lib/ccx").iterdir()], ["0.1.0"])

    def test_prerelease_requires_explicit_version(self):
        downloads = self.package("0.1.0-rc.1")
        self.install(downloads, error="latest must be a stable")
        self.install(downloads, "--version", "v0.1.0-rc.2", error="expected version")
        self.install(downloads, "--version", "v0.1.0-rc.1")
        self.active("0.1.0-rc.1")


if __name__ == "__main__":
    unittest.main()
