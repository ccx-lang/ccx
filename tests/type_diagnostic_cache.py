#!/usr/bin/env python3
"""Check imported tag names in a failed build from source and cached interfaces."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def main(compiler):
    repository = Path(__file__).resolve().parents[1]
    target = repository / "targets/aarch64-macos-lp64.target"
    expected = (b"client.ccx:10:12: incompatible C types: "
                b"expected struct util.counter::Counter *, found struct other.counter::Counter *\n")

    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary) / "imported_types"
        shutil.copytree(repository / "tests/diagnostics/imported_types", root)

        def build(output, *options):
            return subprocess.run(
                [compiler, "build", "diagnostics.build", f"--target-file={target}", "-O1", "-o", output, *options],
                cwd=root, capture_output=True, timeout=15,
            )

        def expect_mismatch(label, *options):
            result = build(label, *options)
            if result.returncode != 1 or result.stderr != expected or (root / label).exists():
                raise SystemExit(f"{label}: expected {expected!r}, got exit {result.returncode} and {result.stderr!r}")

        expect_mismatch("no-cache")
        expect_mismatch("cold-cache", "--cache-dir=cold")

        # Seed the cache with a valid call in the same manifest, then verify a cache
        # hit for each provider before restoring the mismatched call.
        client = root / "client.ccx"
        rejected = client.read_bytes()
        call = b"left::read(&found)"
        if rejected.count(call) != 1:
            raise SystemExit("expected one mismatched call in client.ccx")
        client.write_bytes(rejected.replace(call, b"left::read(&expected)"))

        seed = build("seed", "--cache-dir=warm")
        if seed.returncode:
            raise SystemExit(f"cache seed: {seed.stderr!r}")
        probe = build("reuse-probe", "--cache-dir=warm", "--stats=reuse.stats")
        if probe.returncode:
            raise SystemExit(f"cache reuse probe: {probe.stderr!r}")
        stats = (root / "reuse.stats").read_text(encoding="utf-8").splitlines()
        for module in ("util.counter", "other.counter"):
            if f"module {module} reused" not in stats:
                raise SystemExit(f"cache reuse probe expected a hit for {module}")

        client.write_bytes(rejected)
        expect_mismatch("warm-cache", "--cache-dir=warm")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
