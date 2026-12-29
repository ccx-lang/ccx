#!/usr/bin/env python3
"""Run the Linux half of local_quality.py through an argv- and stdin-preserving runner."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import subprocess
import sys
import time


PROBE_REPLY = b"ccx-local-quality-linux-v1\n"
COMPLETE = ".ccx-local-quality-complete"
RUN_LOCK = ".ccx-local-quality-active"
HOST_RUN = re.compile(r"run-[0-9a-z_]{8}")
LINUX_RUN = re.compile(r"ccx-quality-[0-9a-f]{32}")


def finish_run(directory, pattern, keep):
    """Mark this run finished and prune only marked, completed runs of the same kind."""
    (directory / COMPLETE).touch()
    completed = []
    for candidate in directory.parent.iterdir():
        if not pattern.fullmatch(candidate.name) or candidate.is_symlink() or not candidate.is_dir():
            continue
        try:
            marker = candidate / COMPLETE
            if marker.is_symlink() or not marker.is_file():
                continue
            completed.append((marker.stat().st_mtime_ns, candidate))
        except FileNotFoundError:
            continue
    for _, candidate in sorted(completed, reverse=True)[keep:]:
        try:
            shutil.rmtree(candidate)
        except FileNotFoundError:
            pass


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


@contextmanager
def working(directory):
    with (directory / RUN_LOCK).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError(f"Linux run is still active: {directory}") from error
        yield


def prepare(directory, head, tree, object_format):
    repo = directory / "source"
    repo.mkdir()
    git(repo, "init", "--quiet", f"--object-format={object_format}", capture=False)
    git(repo, "index-pack", "--stdin", stdin=sys.stdin, capture=False)
    git(repo, "update-ref", "HEAD", head)
    git(repo, "read-tree", tree)
    git(repo, "checkout-index", "--all")
    sys.path.insert(0, str(repo / "tools"))
    verify(repo, head, tree)


def signal_group(process, signum):
    for _ in range(2):
        try:
            os.killpg(process.pid, signum)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            # Darwin can report EPERM while the direct child is awaiting reaping.
            process.poll()
    return True


def stop_group(process):
    if signal_group(process, signal.SIGTERM):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            process.poll()
            if not signal_group(process, 0):
                break
            time.sleep(0.05)
        else:
            signal_group(process, signal.SIGKILL)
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
    # Keep the report at its final location even if the host cannot clean the checkout.
    reports = directory / "quality"
    reports.mkdir()
    build = repo / "build"
    build.mkdir(exist_ok=True)
    (build / "quality").symlink_to(reports, target_is_directory=True)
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


def clean(directory, keep):
    if not directory.is_dir():
        return
    with working(directory):
        repo = directory / "source"
        reports = directory / "quality"
        if repo.is_dir():
            shutil.rmtree(repo)
        if reports.is_dir() and not any(reports.iterdir()):
            reports.rmdir()
        (directory / RUN_LOCK).unlink()
        if any(directory.iterdir()):
            finish_run(directory, LINUX_RUN, int(keep))
            print(f"Linux reports retained at {reports}", file=sys.stderr)
        else:
            directory.rmdir()


def main():
    action, path, *args = sys.argv[1:]
    directory = Path(path).resolve()
    if sys.platform != "linux":
        raise ValueError("the configured runner must execute on Linux")
    if action == "probe":
        if not directory.is_dir() or not os.access(directory, os.W_OK | os.X_OK):
            raise ValueError(f"Linux gate directory is missing or unwritable: {directory}")
        sys.stdout.buffer.write(PROBE_REPLY)
    elif action == "prepare":
        directory.mkdir(mode=0o700)
        with working(directory):
            prepare(directory, *args)
    elif action == "run":
        head, tree, measured, *make_args = args
        with working(directory):
            run(directory, head, tree, measured, make_args)
    elif action == "clean":
        clean(directory, *args)
    else:
        raise ValueError(f"unknown Linux gate action: {action}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Linux gate environment: {error}", file=sys.stderr)
        sys.exit(2)
