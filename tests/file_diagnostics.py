#!/usr/bin/env python3
"""Check exact file failure diagnostics and preservation of outputs."""

import errno
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile


def check_error(command, message, **options):
    result = subprocess.run(command, capture_output=True, timeout=30, **options)
    if result.returncode == 1 and not result.stdout and result.stderr == (message + "\n").encode():
        print(f"PASS {message}")
        return True
    print(f"FAIL expected {message!r}, got exit {result.returncode}, "
          f"stdout {result.stdout!r} and stderr {result.stderr!r}", file=sys.stderr)
    return False


def limit_output_size():
    # A partial write must fail before rename. Ignore SIGXFSZ so the runtime sees EFBIG.
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (64, 64))


def main(compiler):
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        source = root / "input.ccx"
        source.write_text("module io_diagnostics;\nint main(void) { return 0; }\n")
        plain = root / "plain"
        plain.write_bytes(source.read_bytes())
        directory = root / "directory"
        directory.mkdir()
        readonly = root / "readonly"
        readonly.mkdir(mode=0o500)
        private = root / "private.ccx"
        private.write_bytes(source.read_bytes())
        private.chmod(0)

        compile_object = [compiler, "--target=aarch64-linux-lp64", "--emit=obj"]
        cases = [
            (root / "missing" / "test.o", "cannot open output: no such file or directory"),
            (plain / "test.o", "cannot open output: not a directory"),
            (directory, "cannot write output: is a directory"),
        ]
        if os.geteuid() != 0:
            cases.append((readonly / "test.o", "cannot open output: permission denied"))
        else:
            print("SKIP file permission checks when running as root")
        results = [
            check_error([*compile_object, source, "-o", output], f"{output}: {diagnostic}")
            for output, diagnostic in cases
        ]
        if os.geteuid() != 0:
            results.append(check_error([*compile_object, private, "-o", root / "private.o"],
                                       f"{private}: cannot open input: permission denied"))

        cache = plain / "cache"
        results.append(check_error(
            [compiler, "build", "tests/modules/build.ccx", f"--cache-dir={cache}", "-o", root / "cached"],
            f"{cache}: cannot create directory: not a directory",
        ))
        if os.geteuid() != 0:
            cache = readonly / "nested" / "cache"
            results.append(check_error(
                [compiler, "build", "tests/modules/build.ccx", f"--cache-dir={cache}", "-o", root / "cached"],
                f"{cache}: cannot create directory: permission denied",
            ))

        replaced = root / "preserved.o"
        original = b"original output\n"
        replaced.write_bytes(original)
        results.append(check_error(
            [*compile_object, source, "-o", replaced],
            f"{replaced}: cannot write output: system error {errno.EFBIG}",
            preexec_fn=limit_output_size,
            # The quality build's exit-time profile also runs under this file size limit.
            env={**os.environ, "LLVM_PROFILE_FILE": os.devnull},
        ))
        leftovers = sorted(root.rglob("*.tmp.*"))
        if not replaced.is_file() or replaced.read_bytes() != original or leftovers:
            print(f"FAIL failed write changed the original output or left temporary files {leftovers}",
                  file=sys.stderr)
            results.append(False)
        return int(not all(results))


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]).resolve()))
