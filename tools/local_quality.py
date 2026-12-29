#!/usr/bin/env python3
"""Run both local commit gates for the staged tree from a Mac with a Linux runner."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path, PurePosixPath
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from local_quality_linux import HOST_RUN, PROBE_REPLY, finish_run, stop_group
from performance_records import content_tree, git, measured_tree
from quality_gate import GateError, keep_reports, write_pass


ROOT = Path(__file__).resolve().parent.parent
COMMAND_KEY = "ccx.localQualityLinuxCommand"
DIRECTORY_KEY = "ccx.localQualityLinuxDirectory"
MAKE_ARGS_KEY = "ccx.localQualityLinuxMakeArgs"


class Failure(Exception):
    def __init__(self, message, *, status=2, kind="environment failure"):
        super().__init__(message)
        self.status = status
        self.kind = kind


class Interrupt:
    def __init__(self):
        self.signal = None

    def receive(self, signum, _frame):
        self.signal = self.signal or signum

    def check(self):
        if self.signal:
            raise Failure(signal.Signals(self.signal).name, status=128 + self.signal, kind="interrupted")


@contextmanager
def stage(name, log):
    start = time.monotonic()
    log.touch()
    print(f"Start {name}. Log: {log}", flush=True)
    try:
        yield
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr, file=sys.stderr)
        status = error.returncode if isinstance(error, subprocess.CalledProcessError) else 2
        failure = Failure(str(error), status=status if status >= 0 else 128 - status)
        print(f"{name}: {failure.kind}, exit status {failure.status}, "
              f"{time.monotonic() - start:.1f}s. {failure} Log: {log}", flush=True)
        raise failure from error
    except Failure as error:
        print(f"{name}: {error.kind}, exit status {error.status}, "
              f"{time.monotonic() - start:.1f}s. {error} Log: {log}", flush=True)
        raise
    else:
        print(f"Finish {name} in {time.monotonic() - start:.1f}s. Log: {log}", flush=True)


def run(args, root, log, interrupt, *, stdin=subprocess.DEVNULL, stdout=None, control=False,
        cleanup=False, timeout=None):
    if not cleanup:
        interrupt.check()
    deadline = time.monotonic() + timeout if timeout is not None else None
    with log.open("ab") as record:
        with subprocess.Popen(args, cwd=root, stdin=subprocess.PIPE if control else stdin,
                              stdout=record if stdout is None else stdout, stderr=record,
                              start_new_session=True) as process:
            while True:
                if interrupt.signal and not cleanup:
                    if control:
                        process.stdin.close()
                        try:
                            process.wait(timeout=8)
                        except subprocess.TimeoutExpired:
                            stop_group(process)
                    else:
                        stop_group(process)
                    interrupt.check()
                if deadline is not None and time.monotonic() >= deadline:
                    stop_group(process)
                    raise Failure("The command timed out.", status=124)
                try:
                    status = process.wait(timeout=0.2)
                    if not cleanup:
                        interrupt.check()
                    return status if status >= 0 else 128 - status
                except subprocess.TimeoutExpired:
                    pass


def require_success(status, *, check=False):
    if status:
        kind = "check failed" if check else "environment failure"
        raise Failure("See the step log for details.", status=status, kind=kind)


def config(root, key):
    result = subprocess.run(["git", "config", "--get", key], cwd=root, text=True, capture_output=True)
    if result.returncode not in (0, 1):
        result.check_returncode()
    return result.stdout.strip()


def linux_setup(root):
    prefix = shlex.split(config(root, COMMAND_KEY))
    directory = PurePosixPath(config(root, DIRECTORY_KEY))
    if not prefix or not directory.is_absolute():
        raise Failure(f"Configure with 'git config --local {COMMAND_KEY} RUNNER' and "
                      f"'git config --local {DIRECTORY_KEY} /absolute/linux/directory'.")
    return prefix, directory, shlex.split(config(root, MAKE_ARGS_KEY))


def verify(root, head, tree):
    if git("rev-parse", "HEAD", repo=root) != head or git("write-tree", repo=root) != tree:
        raise Failure("The commit or staged Git tree changed during the gates.", kind="input changed")
    loose = git("ls-files", "--others", "--exclude-standard", "-z", repo=root, text=False)
    diff = subprocess.run(["git", "diff", "--quiet"], cwd=root)
    if diff.returncode not in (0, 1):
        diff.check_returncode()
    if diff.returncode or loose or content_tree(repo=root) != tree:
        raise Failure("Stage all edits, deletions and new files before running the gates.", kind="input changed")


def recorded(directory, measured, system):
    try:
        return f"system {system}" in (directory / measured).read_text().splitlines()
    except FileNotFoundError:
        return False


def verify_main(root, head):
    current = git("rev-parse", "refs/remotes/origin/main", repo=root)
    base = git("merge-base", head, current, repo=root)
    paths = git("diff", "--name-only", "-z", "--no-renames", base, current, repo=root, text=False)
    if any(not path.endswith(b".md") for path in paths.split(b"\0") if path):
        raise Failure(f"origin/main ({current[:12]}) has non-Markdown changes. Rebase and run again.",
                      kind="input changed")


def gate(root, logs, interrupt, keep):
    preflight = logs / "preflight.log"
    with stage("worktree and configuration", preflight):
        head = git("rev-parse", "HEAD", repo=root)
        tree = git("write-tree", repo=root)
        verify(root, head, tree)
        measured = measured_tree(tree, repo=root)
        records = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", repo=root)) / "ccx-quality"
        linux_passed = recorded(records, measured, "Linux")
        macos_passed = recorded(records / "macos", measured, "Darwin") or recorded(records, measured, "Darwin")
        if not linux_passed:
            prefix, directory, make_args = linux_setup(root)
            worker = (root / "tools" / "local_quality_linux.py").read_text()
            remote = [*prefix, "python3", "-B", "-c", worker]
            with tempfile.TemporaryFile() as response:
                require_success(run([*remote, "probe", str(directory)], root, preflight, interrupt,
                                    stdout=response, timeout=30))
                response.seek(0)
                output = response.read()
            if output != PROBE_REPLY:
                with preflight.open("ab") as log:
                    log.write(output)
                raise Failure("The Linux runner must return only the probe reply on stdout.")
            linux_run = str(directory / f"ccx-quality-{uuid4().hex}")
    macos_log = logs / "macos.log"
    with stage("macOS check", macos_log):
        if not macos_passed:
            require_success(run(["make", "check-macos"], root, macos_log, interrupt), check=True)
            verify(root, head, tree)
            if not recorded(records / "macos", measured, "Darwin"):
                raise Failure("macOS check produced no matching pass record.")
        else:
            print(f"Reusing the macOS pass for {measured}.", flush=True)

    if linux_passed:
        with stage("Linux quality", logs / "linux.log"):
            interrupt.check()
            verify(root, head, tree)
            print(f"Reusing the Linux pass for {measured}.", flush=True)
        return

    print(f"Linux run directory: {linux_run}", flush=True)
    try:
        export_log = logs / "export.log"
        with stage("export and verify Linux Git tree", export_log):
            with tempfile.TemporaryFile() as revisions, tempfile.TemporaryFile() as pack:
                revisions.write(f"{head}\n{tree}\n".encode())
                revisions.seek(0)
                require_success(run(["git", "pack-objects", "--stdout", "--revs"], root, export_log, interrupt,
                                    stdin=revisions, stdout=pack))
                pack.seek(0)
                object_format = git("rev-parse", "--show-object-format", repo=root)
                require_success(run([*remote, "prepare", linux_run, head, tree, object_format],
                                    root, export_log, interrupt, stdin=pack))

        main_log = logs / "main.log"
        with stage("refresh main", main_log):
            require_success(run(["git", "fetch", "origin", "refs/heads/main:refs/remotes/origin/main"],
                                root, main_log, interrupt))
            verify_main(root, head)
            verify(root, head, tree)

        linux_log = logs / "linux.log"
        with stage("Linux quality", linux_log):
            with tempfile.TemporaryFile() as result:
                require_success(run([*remote, "run", linux_run, head, tree, measured, *make_args],
                                    root, linux_log, interrupt, stdout=result, control=True))
                result.seek(0)
                outcome = json.load(result)
            if not isinstance(outcome, dict) or type(outcome.get("status")) is not int:
                raise Failure("Linux runner returned an invalid gate result.")
            require_success(outcome["status"], check=True)
            record = outcome.get("record", "")
            if (not isinstance(record, str) or not record.startswith("report ")
                    or record.splitlines()[1:] != [f"head {head}", "system Linux"]):
                raise Failure("Linux gate returned a mismatched pass record.")
            verify(root, head, tree)
        with stage("register Linux pass", logs / "record.log"):
            interrupt.check()
            write_pass(records, measured, record)
            print(f"Registered Linux passing tree {measured}. Linux run reports: {linux_run}/quality", flush=True)
    finally:
        cleanup_log = logs / "cleanup.log"
        active_error = sys.exc_info()[0] is not None
        try:
            with stage("remove Linux snapshot", cleanup_log):
                status = run([*remote, "clean", linux_run, str(keep)], root, cleanup_log, interrupt,
                             cleanup=True, timeout=30)
                require_success(status)
        except Failure:
            print(f"Linux cleanup failed. Inspect the remaining run directory: {linux_run}", flush=True)
            if not active_error:
                raise


def main(root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    if sys.platform != "darwin":
        parser.error("use make quality on Linux")
    try:
        keep = keep_reports()
    except GateError as error:
        parser.error(str(error))
    directory = root / "build" / "local-quality"
    directory.mkdir(parents=True, exist_ok=True)
    logs = Path(tempfile.mkdtemp(prefix="run-", dir=directory))
    interrupt = Interrupt()
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {signum: signal.signal(signum, interrupt.receive) for signum in signals}
    try:
        gate(root, logs, interrupt, keep)
        return 0
    except Failure as error:
        return error.status
    finally:
        try:
            finish_run(logs, HOST_RUN, keep)
        except OSError as error:
            print(f"Could not prune local gate reports in {directory}: {error}", file=sys.stderr)
        for signum, handler in previous.items():
            signal.signal(signum, handler)


if __name__ == "__main__":
    sys.exit(main())
