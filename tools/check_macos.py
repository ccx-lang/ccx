#!/usr/bin/env python3
"""Run the macOS check used by CI and record the measured tree on success."""

import os
import platform
import subprocess
import sys

from quality_gate import MACOS_CHECK_RUNNERS, ROOT, content_tree, native_environment, record_pass


def main():
    if platform.system() != "Darwin":
        print("make check-macos requires macOS", file=sys.stderr)
        return 1
    tree = content_tree()
    if not tree:
        print("make check-macos requires a Git working tree", file=sys.stderr)
        return 1
    env = native_environment(os.environ)
    env["CCX_REQUIRE_RUNNERS"] = " ".join(MACOS_CHECK_RUNNERS)
    # The check must really run and fail on errors, regardless of the outer make's flags.
    for key in ("MAKEFLAGS", "MFLAGS", "GNUMAKEFLAGS"):
        env.pop(key, None)
    try:
        subprocess.run([sys.executable, "tests/tools/install_test.py"], cwd=ROOT, env=env, check=True)
        subprocess.run(["make", "check"], cwd=ROOT, env=env, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"macOS check failed: {error}", file=sys.stderr)
        return 1
    return 0 if record_pass(tree, check_macos=True) else 1


if __name__ == "__main__":
    sys.exit(main())
