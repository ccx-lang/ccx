#!/usr/bin/env python3
"""Run the Linux half of local_quality.py through an argv- and stdin-preserving runner."""

import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import time


def git(repo, *args, stdin=None, capture=True):
    result = subprocess.run(["git", *args], cwd=repo, check=True, stdin=stdin, text=True,
                            stdout=subprocess.PIPE if capture else sys.stderr)
    return result.stdout.strip() if capture else None


def verify(repo, head, tree):
    if git(repo, "rev-parse", "HEAD") != head or git(repo, "write-tree") != tree:
        raise ValueError("Linux snapshot has a different commit or staged Git tree")
    from performance_records import content_tree
    if content_tree(repo) != tree:
        raise ValueError("Linux working tree differs from the requested Git tree")


def prepare(directory, head, tree, object_format):
    directory.mkdir(mode=0o700)
    repo = directory / "source"
    repo.mkdir()
    git(repo, "init", "--quiet", f"--object-format={object_format}", capture=False)
    git(repo, "index-pack", "--stdin", stdin=sys.stdin, capture=False)
    git(repo, "update-ref", "HEAD", head)
    git(repo, "read-tree", tree)
    git(repo, "checkout-index", "--all")
    sys.path.insert(0, str(repo / "tools"))
    verify(repo, head, tree)


def stop_group(process):
    for signum, grace in ((signal.SIGTERM, 2), (signal.SIGKILL, 0)):
        try:
            os.killpg(process.pid, signum)
        except ProcessLookupError:
            break
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            process.poll()
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
    process.wait()


def run_make(repo, args):
    interrupted = False

    def interrupt(_signum, _frame):
        nonlocal interrupted
        interrupted = True

    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {signum: signal.signal(signum, interrupt) for signum in signals}
    try:
        with subprocess.Popen(["make", "quality", *args], cwd=repo, start_new_session=True,
                              stdin=subprocess.DEVNULL, stdout=sys.stderr) as process:
            while not interrupted:
                # The host holds stdin open. EOF also cancels the gate if the transport goes away.
                ready, _, _ = select.select([sys.stdin], [], [], 0.2)
                if ready and not os.read(sys.stdin.fileno(), 1):
                    break
                status = process.poll()
                if status is not None:
                    return status if status >= 0 else 128 - status
            stop_group(process)
            return 130
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def run(directory, head, tree, measured, make_args):
    repo = directory / "source"
    sys.path.insert(0, str(repo / "tools"))
    verify(repo, head, tree)
    from performance_records import measured_tree
    if measured_tree(tree, repo=repo) != measured:
        raise ValueError("Linux measured Git tree differs from the host")
    status = run_make(repo, make_args)
    if status:
        print(json.dumps({"status": status}))
        return

    verify(repo, head, tree)
    receipt = (repo / ".git" / "ccx-quality" / measured).read_text()
    lines = receipt.splitlines()
    prefix = str(repo / "build" / "quality") + "/"
    if (len(lines) != 3 or not lines[0].startswith(f"report {prefix}")
            or lines[1:] != [f"head {head}", "system Linux"]):
        raise ValueError("Linux gate did not write a matching pass record")
    report = Path(lines[0].removeprefix("report ")).relative_to(repo / "build" / "quality")
    if ".." in report.parts or not (repo / "build" / "quality" / report).is_dir():
        raise ValueError("Linux gate pass record does not name a report")
    print(json.dumps({"status": 0, "record": f"report {directory / 'quality' / report}\n"
                                            f"head {head}\nsystem Linux\n"}))


def clean(directory):
    repo = directory / "source"
    reports = repo / "build" / "quality"
    if reports.is_dir():
        reports.rename(directory / "quality")
        print(f"Linux reports retained at {directory / 'quality'}", file=sys.stderr)
    if repo.is_dir():
        shutil.rmtree(repo)
    if directory.is_dir() and not any(directory.iterdir()):
        directory.rmdir()


def main():
    action, path, *args = sys.argv[1:]
    directory = Path(path).resolve()
    if sys.platform != "linux":
        raise ValueError("the configured runner must execute on Linux")
    if action == "probe":
        if not directory.is_dir() or not os.access(directory, os.W_OK | os.X_OK):
            raise ValueError(f"Linux gate directory is missing or unwritable: {directory}")
    elif action == "prepare":
        prepare(directory, *args)
    elif action == "run":
        head, tree, measured, *make_args = args
        run(directory, head, tree, measured, make_args)
    elif action == "clean":
        clean(directory)
    else:
        raise ValueError(f"unknown Linux gate action: {action}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Linux gate environment: {error}", file=sys.stderr)
        sys.exit(2)
