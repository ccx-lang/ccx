#!/usr/bin/env python3
"""Report the GitHub events that a collaboration role acts on.

The roles of docs/collaboration/ share one GitHub account, so the tool tells them apart by the status
labels that each role sets and by the signature on the first line of the shared account's comments,
reviews and pull requests. Each event carries the steps from the receiving role's document. A
role hears the status labels that the other roles set, the pull requests that other roles open (the
lead only), merges and closes, and the comments and reviews that it did not sign itself. The
implementer follows only the pull requests that it signed.

`wait` polls until at least one event arrives, prints the events and exits, so that an agent without
background notifications runs it again after handling them. `watch` prints events as they arrive
until it is stopped, and `watch --codex` queues events into an existing Codex session. The lead
also gets rotating prompts from docs/collaboration/idle-prompts.md during a period without events.
`pending` prints the issues and pull requests that wait on the role now. Run it
when a session starts: an event that an earlier session received but did not handle is not reported
again. `implementer run --codex -- COMMAND` runs a background command and queues its outcome.

Each role keeps its position under the Git common directory, so a later run reports what happened
in between and the worktrees of one repository share it. The first run only records the position,
and nothing from before it is reported."""

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import errno
import fcntl
from hashlib import sha256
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
from typing import Optional


ROOT = Path(__file__).resolve().parent.parent
FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# Each poll asks for changes from a little before the previous poll ended, so that an update that
# GitHub had not indexed yet is not lost; ids already reported filter the overlap.
OVERLAP = timedelta(seconds=60)
SEEN = 2000
FAILURES = 5
FAILED = 2
TIMED_OUT = 3
SIGNATURE = re.compile(r"^(角色：\S+|Role: \S+)")
LABEL_KINDS = {"status:ready": "issue", "status:in-progress": "issue", "status:changes": "pull",
               "status:review": "pull", "status:approved": "pull"}
STEP_START = re.compile(r"<!-- steps: ([a-z-]+) -->")
STEP_END = "<!-- /steps -->"
IDLE_PROMPTS = Path("docs/collaboration/idle-prompts.md")
IDLE_SECONDS = 1800


@dataclass(frozen=True)
class Role:
    name: str
    signatures: tuple
    labels: frozenset
    own_pulls_only: bool
    pending: tuple


ROLES = {
    "lead": Role(name="lead", signatures=("角色：主管", "Role: lead"),
                 labels=frozenset({"status:in-progress", "status:review", "status:blocked"}),
                 own_pulls_only=False,
                 pending=(("status:review", "pull"), ("status:approved", "pull"), ("status:blocked", None))),
    "implementer": Role(name="implementer", signatures=("角色：实现", "Role: implementer"),
                        labels=frozenset({"status:ready", "status:changes", "status:approved", "status:blocked"}),
                        own_pulls_only=True,
                        pending=(("status:changes", "pull"), ("status:ready", "issue"), ("status:in-progress", "issue"),
                                 ("status:blocked", None))),
}
ACTION_STEPS = {
    "implementer": {
        "ready": ("claim", "subtasks", "implement", "check-comments", "open-pr", "request-review"),
        "in-progress": ("resume", "subtasks", "implement", "check-comments", "open-pr", "request-review"),
        "changes": ("read-review", "check-comments", "reply-review", "request-review"),
        "pending-comment": ("pending-comment", "comment"),
    },
    "lead": {
        "review-passed": ("release",),
        "approved": ("release",),
        "pull-ended": ("tick-subtask", "clean-up"),
        "issue-closed": ("clean-up",),
        "idle": ("idle",),
    },
}


@dataclass(frozen=True)
class Notice:
    line: str
    action: str
    external_author: Optional[str] = None
    delivery_line: Optional[str] = None
    reviewer: bool = False


def item_notice(number, event, entry, action):
    subject = f"#{number} {event}"
    url = entry["html_url"]
    return Notice(f"{subject}: {entry['title']} {url}", action, delivery_line=f"{subject} {url}")


def read_step_fragments(path):
    fragments = {}
    current = None
    body = []
    for line in path.read_text(encoding="utf-8").splitlines():
        marker = line.strip()
        if start := STEP_START.fullmatch(marker):
            if current is not None:
                raise ValueError(f"missing closing steps marker for {current!r} in {path}")
            current = start[1]
            if current in fragments:
                raise ValueError(f"duplicate step fragment {current!r} in {path}")
        elif marker == STEP_END:
            if current is None:
                raise ValueError(f"closing steps marker without an opening marker in {path}")
            text = "\n".join(body).strip()
            if not text:
                raise ValueError(f"empty step fragment {current!r} in {path}")
            fragments[current] = text
            current = None
            body = []
        elif marker.startswith(("<!-- steps:", "<!-- /steps")):
            raise ValueError(f"invalid steps marker {marker!r} in {path}")
        elif current is not None:
            body.append(line)
    if current is not None:
        raise ValueError(f"missing closing steps marker for {current!r} in {path}")
    return fragments


def read_actions(role, root=ROOT):
    """Load and validate the role's steps before reading or advancing the event position."""
    path = root / "docs" / "collaboration" / f"{role.name}.md"
    fragments = read_step_fragments(path)
    required = {"issue-closed", "pull-ended", "comment", "label-mismatch", "wait-next", "watch-next", "codex-next"}
    required.update(label.removeprefix("status:") for label in role.labels)
    required.update(label.removeprefix("status:") for label, _ in role.pending)
    if role.own_pulls_only:
        required.update({"pending-comment", "background-success", "background-failure"})
    else:
        required.update({"pull-opened", "review-changes", "review-passed", "external-comment", "idle"})
    recipes = {action: ACTION_STEPS[role.name].get(action, (action,)) for action in required}
    used = {name for names in recipes.values() for name in names}
    if missing := used.difference(fragments):
        raise ValueError(f"missing step fragments in {path}: {', '.join(sorted(missing))}")
    if unused := fragments.keys() - used:
        raise ValueError(f"unused step fragments in {path}: {', '.join(sorted(unused))}")
    return {action: "\n\n".join(fragments[name] for name in names) for action, names in recipes.items()}


def read_idle_prompts(path):
    sections = re.split(r"^##[ \t]+([^\n]+)$", path.read_text(encoding="utf-8"), flags=re.M)
    if len(sections) == 1:
        raise ValueError(f"no idle prompts in {path}")
    prompts = []
    occurrences = Counter()
    for heading, body in zip(sections[1::2], sections[2::2]):
        title, text = heading.strip(), body.strip()
        if not title or not text:
            raise ValueError(f"empty idle prompt {title!r} in {path}")
        occurrences[title] += 1
        # A heading survives edits to its body. Distinguish repeated headings by occurrence.
        prompts.append(([title, occurrences[title]], text))
    return prompts


def write_notices(out, notices, actions, next_action):
    """Each event and its full steps reach a line monitor in one write."""
    if not notices:
        out.write(f"{actions[next_action]}\n")
        out.flush()
        return
    for index, notice in enumerate(notices, 1):
        lines = [notice.line]
        if notice.external_author is not None:
            lines.append(f"作者账号 {notice.external_author}")
        lines.append(actions[notice.action])
        if index == len(notices):
            lines.append(actions[next_action])
        out.write("\n".join(lines) + "\n")
        out.flush()


def gh_api(path):
    """Return the entries of every page of a GitHub REST list, or a single object as a list of one."""
    result = subprocess.run(["gh", "api", "--paginate", "--slurp", path], capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"gh api {path}: {result.stderr.strip()[:300]}")
    return [entry for page in json.loads(result.stdout) for entry in (page if isinstance(page, list) else [page])]


def utc_now():
    return datetime.now(timezone.utc).strftime(FORMAT)


def earlier(moment, delta):
    return (datetime.strptime(moment, FORMAT) - delta).strftime(FORMAT)


def kind(entry):
    return "pull" if "pull_request" in entry else "issue"


def noun(item_kind):
    return "pull request" if item_kind == "pull" else "issue"


def status_labels(entry):
    return sorted(label["name"] for label in entry["labels"] if label["name"].startswith("status:"))


def github_account(api):
    users = api("user")
    account = users[0].get("login") if users else None
    if not isinstance(account, str) or not account:
        raise ValueError("cannot identify the current GitHub login")
    return account


def same_account(user, account):
    return ((user or {}).get("login") or "").casefold() == account.casefold()


def signed(entry, account):
    """Split a comment into its signature line, or "unsigned", and the rest of its text on one line."""
    lines = [line.strip() for line in (entry.get("body") or "").splitlines() if line.strip()]
    signature = "unsigned"
    if same_account(entry.get("user"), account) and lines and SIGNATURE.match(lines[0]):
        signature, *lines = lines
    return signature, " ".join(lines)[:100]


def foreign(role, entry, account):
    """Whether `entry` is a pull request of another role that `role` does not follow."""
    return (role.own_pulls_only and kind(entry) == "pull"
            and not signed(entry, account)[0].startswith(role.signatures))


def comment_notice(role, account, number, what, entry, inherited=None, pending=False):
    external = not same_account(entry.get("user"), account)
    if role.own_pulls_only and external:
        return None
    signature, text = signed(entry, account)
    if signature == "unsigned" and inherited and not external:
        signature = inherited
    if signature.startswith(role.signatures):
        return None
    action = "pending-comment" if pending else "comment"
    author = None
    if external:
        author = (entry.get("user") or {}).get("login") or "未知"
        action = "external-comment"
    elif not role.own_pulls_only and what == "review" and signature == "角色：审核":
        lines = (entry.get("body") or "").splitlines()
        if len(lines) > 1 and lines[0].strip() == "角色：审核":
            action = {"结论：通过": "review-passed", "结论：需修改": "review-changes"}.get(lines[1].strip(), action)
    url = entry["html_url"]
    delivery_kind = what if action == "comment" else action
    return Notice(f"#{number} {what} [{signature}] {text} {url}", action, author,
                  f"#{number} {delivery_kind} {url}", signature.startswith("角色：审核"))


class Watcher:
    """Turns the changes of one repository since the saved position into a role's events."""

    def __init__(self, role, repo, api, state_path, clock=utc_now, idle=IDLE_SECONDS):
        self.role = role
        self.repo = repo
        self.api = api
        self.state_path = Path(state_path)
        self.clock = clock
        self.actions = read_actions(role)
        self.idle = idle if role.name == "lead" else 0
        self.prompts = read_idle_prompts(ROOT / IDLE_PROMPTS) if self.idle else []

    def poll(self, before_save=None):
        """Return new events and advance the position. Run delivery before committing an updated
        position so that failure leaves the same events available on the next poll."""
        started = self.clock()
        self.account = github_account(self.api)
        if not self.state_path.exists():
            items = {str(entry["number"]): {"labels": status_labels(entry)}
                     for entry in self.api(f"repos/{self.repo}/issues?state=open&per_page=100")}
            state = {"since": started, "floor": started, "items": items, "seen": []}
            self.append_idle_notice([], state)
            self.save(state)
            return []
        previous = self.state_path.read_bytes()
        state = json.loads(previous)
        since = max(earlier(state["since"], OVERLAP), state.get("floor", ""))
        seen = set(state["seen"])
        notices = []
        reviews = {}

        def reviews_of(number):
            if number not in reviews:
                reviews[number] = self.api(f"repos/{self.repo}/pulls/{number}/reviews?per_page=100")
            return reviews[number]

        updated = self.api(f"repos/{self.repo}/issues?state=all&sort=updated&direction=asc&since={since}&per_page=100")
        entries = {str(entry["number"]): entry for entry in updated}

        def ignored(number):
            """Whether item `number` is a pull request that the role does not follow. A comment that
            arrived after the updated items were listed, or an edit that left its item as it was, names
            an item outside the list; one request finds that item."""
            if not self.role.own_pulls_only:
                return False
            if number not in entries:
                entries[number] = self.api(f"repos/{self.repo}/issues/{number}")[0]
            return foreign(self.role, entries[number], self.account)

        for entry in updated:
            if not ignored(str(entry["number"])):
                notices += self.item_events(entry, state["items"], since, seen, state["seen"])
        for path, what in ((f"repos/{self.repo}/issues/comments?since={since}&per_page=100", "comment"),
                           (f"repos/{self.repo}/pulls/comments?since={since}&per_page=100", "review comment")):
            for comment in self.api(path):
                url = comment.get("issue_url") or comment.get("pull_request_url") or ""
                number = url.rsplit("/", 1)[-1]
                if ignored(number):
                    continue
                # The inline comments of a review are unsigned; the review body names the role.
                review_signature = None
                if comment.get("pull_request_review_id") and f"{what}:{comment['id']}" not in seen:
                    for review in reviews_of(number):
                        if review["id"] == comment["pull_request_review_id"]:
                            review_signature = signed(review, self.account)[0]
                notices += self.comment_event(f"{what}:{comment['id']}", number, what, comment,
                                              seen, state["seen"], review_signature)
        for entry in updated:
            if kind(entry) == "pull" and entry["state"] == "open" and not ignored(str(entry["number"])):
                for review in reviews_of(str(entry["number"])):
                    if (review.get("body") or "").strip() and (review.get("submitted_at") or "") >= since:
                        notices += self.comment_event(f"review:{review['id']}", str(entry["number"]), "review",
                                                      review, seen, state["seen"])
        self.append_idle_notice(notices, state)
        for notice in notices:
            if notice.action not in self.actions:
                raise ValueError(f"missing event action {notice.action!r} for {self.role.name}")
        state["since"] = started
        state["seen"] = state["seen"][-SEEN:]
        if before_save is not None:
            before_save(notices, state, sha256(previous).hexdigest())
        self.save(state)
        return notices

    def append_idle_notice(self, notices, state):
        if self.role.name != "lead":
            return
        checked = self.clock()
        idle = state.setdefault("idle", {"since": checked})
        if notices:
            idle.update(since=checked, shown=[])
            idle.pop("last_at", None)
            return
        if not self.prompts:
            return
        now = datetime.strptime(checked, FORMAT)
        last_at = datetime.strptime(idle.get("last_at", idle["since"]), FORMAT)
        if (now - last_at).total_seconds() < self.idle:
            return

        last = idle.get("last")
        start = next((index + 1 for index, (key, _) in enumerate(self.prompts) if key == last), 0)
        shown = idle.setdefault("shown", [])
        for key, text in self.prompts[start:] + self.prompts[:start]:
            if key in shown:
                continue
            shown.append(key)
            idle.update(last=key, last_at=checked)
            seconds = int((now - datetime.strptime(idle["since"], FORMAT)).total_seconds())
            message = f"主管已连续 {seconds} 秒没有收到事件。\n\n{key[0]}\n\n{text}"
            notices.append(Notice(message, "idle", delivery_line=message))
            break

    def item_events(self, entry, items, since, seen, order):
        number = str(entry["number"])
        item_kind = kind(entry)
        labels = status_labels(entry)
        known = items.get(number)
        notices = []
        # The implementer follows only its own pull requests, so only the lead hears one open.
        if known is None and item_kind == "pull" and entry["state"] == "open" and entry["created_at"] >= since \
                and not signed(entry, self.account)[0].startswith(self.role.signatures):
            notices.append(item_notice(number, "pull request opened", entry, "pull-opened"))
        # An item that the position does not know was opened or labeled since, or closed before the
        # baseline; only an open one can have gained a label the role still has to act on.
        old = known["labels"] if known else ([] if entry["state"] == "open" else labels)
        for label in labels:
            if label not in old and label in self.role.labels:
                action = label.removeprefix("status:") if LABEL_KINDS.get(label, item_kind) == item_kind else "label-mismatch"
                notices.append(item_notice(number, f"{noun(item_kind)} labeled {label}", entry, action))
        if entry["state"] == "closed":
            # The next poll overlaps this one and returns the item again, no longer known; the
            # closing time tells a close already reported from a new one after reopening.
            key = f"closed:{number}:{entry.get('closed_at')}"
            if key not in seen and (known is not None or (entry.get("closed_at") or "") >= since):
                seen.add(key)
                order.append(key)
                merged = item_kind == "pull" and entry["pull_request"].get("merged_at")
                action = "pull-ended" if item_kind == "pull" else "issue-closed"
                event = f"{noun(item_kind)} {'merged' if merged else 'closed'}"
                notices.append(item_notice(number, event, entry, action))
            items.pop(number, None)
        else:
            items[number] = {"labels": labels}
        return notices

    def comment_event(self, key, number, what, entry, seen, order, review_signature=None):
        """Return the event for a comment unless it was reported already or the role signed it. A
        comment's own signature line wins over the signature of the review that it belongs to."""
        if key in seen:
            return []
        seen.add(key)
        order.append(key)
        notice = comment_notice(self.role, self.account, number, what, entry, review_signature)
        return [notice] if notice else []

    def save(self, state):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(self.state_path, state)


def write_json(path, data):
    temporary = position_path(path, ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def wait(watcher, interval, timeout=None, sleep=time.sleep, out=sys.stdout, err=sys.stderr):
    """Poll until there is a notice. Return 0 after notices, TIMED_OUT when `timeout`
    seconds pass without any, and FAILED after FAILURES polls in a row fail."""
    waited = 0
    failures = 0
    while True:
        try:
            notices = watcher.poll()
            failures = 0
        except Exception as error:  # Network and API errors are retried at the next poll.
            failures += 1
            print(f"poll failed: {error}", file=err, flush=True)
            if failures >= FAILURES:
                print(f"{FAILURES} polls in a row failed; stopping", file=err, flush=True)
                return FAILED
            notices = []
        if notices:
            write_notices(out, notices, watcher.actions, "wait-next")
            return 0
        if timeout is not None and waited >= timeout:
            write_notices(out, [], watcher.actions, "wait-next")
            return TIMED_OUT
        sleep(interval)
        waited += interval


def watch(watcher, interval, sleep=time.sleep, out=sys.stdout, err=sys.stderr, polls=None):
    """Print events as they arrive. A run of FAILURES failed polls is reported once on `out`, so that
    a listener does not mistake a broken connection for a quiet repository."""
    failures = 0
    count = 0
    while polls is None or count < polls:
        count += 1
        try:
            notices = watcher.poll()
            failures = 0
        except Exception as error:  # Network and API errors are retried at the next poll.
            failures += 1
            print(f"poll failed: {error}", file=err, flush=True)
            if failures == FAILURES:
                print(f"watch: {FAILURES} polls in a row failed: {error}", file=out, flush=True)
        else:
            if notices:
                write_notices(out, notices, watcher.actions, "watch-next")
        if polls is None or count < polls:
            sleep(interval)


class DeliveryError(RuntimeError):
    """The poll reached Codex but its message was not accepted."""


class ListenerStopped(Exception):
    """The listener was asked to hand the position to another session."""


def codex_message(role, notices, actions):
    ignored = {"label-mismatch"}
    ignored.update(("approved",) if role.own_pulls_only else ("in-progress", "pull-opened"))
    blocks = []
    for notice in notices:
        if notice.action in ignored or (role.own_pulls_only and notice.reviewer):
            continue
        if notice.delivery_line is None:
            raise ValueError(f"missing delivery header for {notice.action!r}")
        # GitHub events use only their kind, number and URL. Idle notices come from the local
        # prompt document.
        blocks.append(f"{notice.delivery_line}\n{actions[notice.action]}")
    if not blocks:
        return None
    return "\n\n".join([*blocks, actions["codex-next"]])


def queue_message(codex, thread, message, *, start_new_session=False):
    command = [codex, "queue", "--thread", thread, "--message", message]
    try:
        # Queue diagnostics can contain the thread identifier or message.
        result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
                                start_new_session=start_new_session)
    except (OSError, subprocess.TimeoutExpired) as error:
        # TimeoutExpired includes the original command, including the entire queued message.
        raise DeliveryError(f"codex queue: {type(error).__name__}") from error
    if result.returncode:
        raise DeliveryError(f"codex queue exited with status {result.returncode}")


def signal_background_group(child, signum):
    """Send a signal and report whether the child's process group may still exist."""
    for _ in range(2):
        try:
            os.killpg(child.pid, signum)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            # Darwin can return EPERM while the group has only unreaped processes.
            # Reap the leader if it exited and retry without assuming the group is gone.
            child.poll()
    return True


def stop_background_command(child, signum):
    """Allow the group to clean up, then kill any members still running."""
    if signal_background_group(child, signum):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            child.poll()
            if not signal_background_group(child, 0):
                break
            time.sleep(0.05)
        else:
            signal_background_group(child, signal.SIGKILL)
    return child.wait()


def run_background(command, steps):
    # Take only the basename and limit its characters so argv cannot inject log or message lines.
    name = re.sub(r"[^A-Za-z0-9._+-]", "?", os.path.basename(command[0]))[:80] or "command"
    thread = os.environ.get("CODEX_THREAD_ID")
    codex = shutil.which("codex") if thread else None
    if not codex:
        reason = "codex was not found on PATH" if thread else "CODEX_THREAD_ID is missing"
        print(f"collaboration events: cannot notify Codex: {reason}", file=sys.stderr)

    interrupted = None

    def interrupt(signum, _frame):
        nonlocal interrupted
        if interrupted is None:
            interrupted = signum

    # Record interrupts during startup too, when the child's PID is not yet available.
    signals = (signal.SIGINT, signal.SIGTERM)
    if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
        signals += (signal.SIGHUP,)
    previous = {signum: signal.signal(signum, interrupt) for signum in signals}
    started = time.monotonic()
    try:
        try:
            child = subprocess.Popen(command, start_new_session=True)
        except OSError as error:
            print(f"collaboration events: cannot start {name}: {error.strerror}", file=sys.stderr)
            status = 127 if isinstance(error, FileNotFoundError) else 126
        else:
            while interrupted is None:
                try:
                    status = child.wait(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    pass
            if interrupted is not None:
                status = stop_background_command(child, interrupted)
        if codex:
            elapsed = time.monotonic() - started
            result = f"{128 - status} ({signal.Signals(-status).name})" if status < 0 else str(status)
            action = "background-success" if status == 0 else "background-failure"
            message = f"后台命令 `{name}` 已结束，退出状态 {result}，耗时 {elapsed:.1f} 秒。\n\n{steps[action]}"
            try:
                queue_message(codex, thread, message, start_new_session=True)
            except DeliveryError as error:
                print(f"collaboration events: could not notify Codex: {error}", file=sys.stderr)
        return 128 - status if status < 0 else status
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


class CodexDelivery:
    """Keep the batch and its next cursor until Codex acknowledges the message."""

    def __init__(self, watcher, send, stopping):
        self.watcher = watcher
        self.send = send
        self.stopping = stopping
        self.pending = position_path(watcher.state_path, ".codex-pending")

    def deliver(self, message):
        if self.stopping(0):
            raise ListenerStopped()
        self.send(message)

    def stage(self, notices, state, previous):
        if self.stopping(0):
            raise ListenerStopped()
        if message := codex_message(self.watcher.role, notices, self.watcher.actions):
            if notices[0].action != "idle":
                # Label transitions can disappear before a retry. An idle prompt can be
                # recomputed after polling for fresh events.
                write_json(self.pending, {"previous": previous, "next": state, "message": message})
            self.deliver(message)

    def poll(self):
        if self.pending.exists():
            batch = json.loads(self.pending.read_bytes())
            path = self.watcher.state_path
            # A crash after saving the cursor, or a foreground poll after shutdown, can
            # leave a staged batch whose cursor has already been superseded.
            if path.exists() and sha256(path.read_bytes()).hexdigest() == batch["previous"]:
                self.deliver(batch["message"])
                self.watcher.save(batch["next"])
        else:
            self.watcher.poll(before_save=self.stage)
        self.pending.unlink(missing_ok=True)


def watch_codex(watcher, interval, send, stopping, log_path, err=sys.stderr):
    failures = 0
    warning_pending = False
    delivery = CodexDelivery(watcher, send, stopping)

    while not stopping(0):
        try:
            delivery.poll()
            failures = 0
        except ListenerStopped:
            break
        except DeliveryError as error:
            failures = 0
            print(f"delivery failed (will retry): {error}", file=err, flush=True)
        except Exception as error:
            failures += 1
            warning_pending |= failures == FAILURES
            print(f"poll failed: {error}", file=err, flush=True)
        if warning_pending and not stopping(0):
            try:
                # Details from the API or command stay in the local log, outside the session.
                send(f"watch: {FAILURES} polls in a row failed; the listener will keep retrying.\n"
                     f"Log: {log_path}\n\n"
                     f"{watcher.actions['codex-next']}")
                warning_pending = False
            except DeliveryError as error:
                print(f"warning delivery failed (will retry): {error}", file=err, flush=True)
        if stopping(interval):
            break


def position_path(state, suffix):
    return state.with_name(state.name + suffix)


def try_lock(file):
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def request_stop(path):
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
    except OSError as error:
        # The old listener may finish while the launcher is asking it to stop.
        if error.errno not in (errno.ENOENT, errno.ENXIO):
            raise
    else:
        with os.fdopen(descriptor, "wb", buffering=0) as pipe:
            try:
                pipe.write(b"\0")
            except BrokenPipeError:
                pass


def claim_position(owner, role, codex, plain_watch_in_codex):
    """Acquire the position with the startup lock held. Ownership survives transfer of the fd."""
    if try_lock(owner):
        if plain_watch_in_codex:
            raise RuntimeError(f"use {role} watch --codex to receive events in Codex")
        return
    owner.seek(0)
    record = json.load(owner)
    thread = record["thread"]
    pid = record.get("pid")
    holder = f" (PID {pid})" if pid is not None else ""
    if not codex:
        reason = (f"this position is watched by Codex session {thread}" if thread
                  else f"another {role} wait or watch is already using this position")
        reason += holder
        if plain_watch_in_codex:
            reason += f"; use {role} watch --codex to receive events in Codex"
        raise RuntimeError(reason)
    if not thread:
        raise RuntimeError(f"stop the running {role} wait or watch{holder} before using watch --codex")
    request_stop(record["stop"])
    # The old process checks the request between GitHub calls and before delivery. Let a call
    # already in progress finish under its original cursor lock, even if a client times out.
    deadline = time.monotonic() + 135
    while not try_lock(owner):
        if time.monotonic() >= deadline:
            raise RuntimeError("the previous Codex listener did not release this position")
        time.sleep(0.05)


def record_owner(owner, pid, thread=None, stop=None):
    owner.seek(0)
    owner.truncate()
    json.dump({"pid": pid, "thread": thread, "stop": str(stop) if stop else None}, owner)
    owner.flush()


def require_codex(role, thread):
    codex = shutil.which("codex")
    error = f"use {role} wait in the foreground"
    if not thread:
        raise RuntimeError(f"watch --codex needs CODEX_THREAD_ID; {error}")
    if codex:
        try:
            help_text = subprocess.run([codex, "queue", "--help"], capture_output=True, text=True, timeout=10)
            if help_text.returncode == 0 and "--thread" in help_text.stdout and "--message" in help_text.stdout:
                return os.path.abspath(codex)
        except (OSError, subprocess.TimeoutExpired):
            pass
    raise RuntimeError(f"codex queue is unavailable; {error}")


def runtime_path(state):
    return position_path(state, ".codex-runtime")


def snapshot_listener(root, role, idle):
    script = root / "tools" / "collaboration_events.py"
    doc = Path("docs") / "collaboration" / f"{role.name}.md"
    script.parent.mkdir(parents=True, exist_ok=True)
    (root / doc).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(__file__, script)
    shutil.copyfile(ROOT / doc, root / doc)
    if idle:
        shutil.copyfile(ROOT / IDLE_PROMPTS, root / IDLE_PROMPTS)
    return script


def start_codex_listener(watcher, interval, owner, thread, codex):
    root = runtime_path(watcher.state_path)
    log_path = position_path(watcher.state_path, ".codex.log")
    script = snapshot_listener(root, watcher.role, watcher.idle)
    stop_path = root / "stop"
    try:
        os.mkfifo(stop_path, 0o600)
    except FileExistsError:
        pass  # A process killed before cleanup left its own FIFO behind.
    read_fd, write_fd = os.pipe()
    child = None
    with os.fdopen(read_fd, "rb", buffering=0) as ready:
        try:
            with os.fdopen(write_fd, "wb", buffering=0) as started, log_path.open("ab") as log:
                command = [sys.executable, "-B", str(script), watcher.role.name, "watch", "--codex",
                           "--repo", watcher.repo, "--state", str(watcher.state_path), "--interval", str(interval),
                           "--idle", str(watcher.idle),
                           "--worker", str(owner.fileno()), str(started.fileno()), codex]
                child = subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                         start_new_session=True, pass_fds=(owner.fileno(), started.fileno()))
            if not select.select([ready], [], [], 10)[0] or ready.read(1) != b"1":
                raise RuntimeError(f"Codex listener failed to start; see {log_path}")
            record_owner(owner, child.pid, thread, stop_path)
        except BaseException:
            if child is not None and child.poll() is None:
                child.kill()
                child.wait()
            raise
    return child.pid, log_path


def run_codex_listener(role, repo, state, interval, worker, thread, idle):
    if ROOT != runtime_path(state):
        raise ValueError("a Codex listener must run from its snapshot")
    owner_fd, ready_fd, codex = worker
    with os.fdopen(int(owner_fd), "rb"), os.fdopen(int(ready_fd), "wb", buffering=0) as ready:
        # The inherited owner fd keeps the position locked even after the startup command exits.
        stop_path = ROOT / "stop"
        stop_fd = os.open(stop_path, os.O_RDWR | os.O_NONBLOCK)
        own_pipe = os.fstat(stop_fd)
        with os.fdopen(stop_fd, "rb") as stop:
            def stopping(timeout):
                # A removed or rebuilt position directory no longer contains this listener's
                # FIFO. Stop even if a replacement has already created a FIFO at the old path.
                try:
                    current_pipe = stop_path.stat()
                except (FileNotFoundError, NotADirectoryError):
                    return True
                return not os.path.samestat(own_pipe, current_pipe) or bool(select.select([stop], [], [], timeout)[0])

            def api(path):
                if stopping(0):
                    raise ListenerStopped()
                return gh_api(path)

            previous_handler = signal.signal(signal.SIGTERM, lambda *_: os.write(stop_fd, b"\0"))
            try:
                watcher = Watcher(role, repo, api, state, idle=idle)
                ready.write(b"1")
                ready.close()
                watch_codex(watcher, interval, lambda message: queue_message(codex, thread, message),
                            stopping, position_path(state, ".codex.log"))
            finally:
                signal.signal(signal.SIGTERM, previous_handler)


def pending_comments(role, account, repo, api, entry):
    """List recent comments using the item's current history, independently of the event position."""
    number = entry["number"]
    pull = kind(entry) == "pull"
    labels = status_labels(entry)
    if not pull and not {"status:in-progress", "status:blocked"}.intersection(labels):
        return []
    comments = [("comment", comment) for comment in api(f"repos/{repo}/issues/{number}/comments?per_page=100")]
    reviews_by_id = {}
    if pull:
        reviews = api(f"repos/{repo}/pulls/{number}/reviews?per_page=100")
        reviews_by_id = {review["id"]: review for review in reviews}
        comments.extend(("review", review) for review in reviews
                        if (review.get("body") or "").strip() and review.get("submitted_at"))
        comments.extend(("review comment", item) for item in api(f"repos/{repo}/pulls/{number}/comments?per_page=100"))

    def moment(comment):
        parent_review = reviews_by_id.get(comment.get("pull_request_review_id"), {})
        return max(comment.get("created_at") or "", comment.get("submitted_at") or "",
                   parent_review.get("submitted_at") or "")

    last_reply = max((moment(comment) for _, comment in comments
                      if signed(comment, account)[0].startswith(role.signatures)),
                     default="")
    if not pull and "status:in-progress" not in labels and not last_reply:
        return []
    notices = []
    for what, comment in sorted(comments, key=lambda row: moment(row[1])):
        if moment(comment) > last_reply:
            parent_review = reviews_by_id.get(comment.get("pull_request_review_id"), {})
            inherited = signed(parent_review, account)[0]
            notice = comment_notice(role, account, number, what, comment, inherited, pending=True)
            if notice:
                notices.append(notice)
    return notices


def pending(role, repo, api, out=sys.stdout):
    """Print current tasks and new comments without reading or writing the event position."""
    actions = read_actions(role)
    account = github_account(api)
    entries = [entry for entry in api(f"repos/{repo}/issues?state=open&per_page=100")
               if not foreign(role, entry, account)]
    notices = []
    for label, wanted in role.pending:
        for entry in entries:
            if label in status_labels(entry) and wanted in (None, kind(entry)):
                line = f"#{entry['number']} {noun(kind(entry))} {label}: {entry['title']} {entry['html_url']}"
                notices.append(Notice(line, label.removeprefix("status:")))
    if role.own_pulls_only:
        for entry in entries:
            notices.extend(pending_comments(role, account, repo, api, entry))
    write_notices(out, notices, actions, "wait-next")


def default_repo():
    result = subprocess.run(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"], cwd=ROOT,
                            capture_output=True, text=True, timeout=60)
    if result.returncode:
        sys.exit(f"cannot find the GitHub repository: {result.stderr.strip()}")
    return result.stdout.strip()


def default_state(role):
    common = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=ROOT, capture_output=True, text=True,
                            check=True).stdout.strip()
    return (ROOT / common).resolve() / "ccx-collaboration" / f"{role}.json"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    command = []
    if argv[1:2] == ["run"] and "--" in argv:
        delimiter = argv.index("--")
        argv, command = argv[:delimiter], argv[delimiter + 1:]
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("role", choices=sorted(ROLES), help="the role whose events to report")
    parser.add_argument("command", choices=("wait", "watch", "pending", "run"))
    parser.add_argument("--repo", help="OWNER/NAME (default: the repository of this checkout)")
    parser.add_argument("--state", help="position file (default: ccx-collaboration/ROLE.json in the Git common directory)")
    parser.add_argument("--interval", type=int, default=60, help="seconds between polls (default: 60)")
    parser.add_argument("--idle", type=int, default=IDLE_SECONDS,
                        help=f"seconds without events before a lead prompt (default: {IDLE_SECONDS}, 0: disabled)")
    parser.add_argument("--timeout", type=int, help=f"wait: give up after this many seconds with status {TIMED_OUT}")
    parser.add_argument("--codex", action="store_true", help="watch or implementer run: deliver to the current Codex session")
    parser.add_argument("--worker", nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.idle < 0:
        parser.error("--idle must be nonnegative")
    if args.command == "run" and (args.role != "implementer" or not args.codex or not command):
        parser.error("use implementer run --codex -- COMMAND")
    if args.codex and args.command not in ("watch", "run"):
        parser.error("--codex is only valid with watch or implementer run")
    role = ROLES[args.role]
    thread = os.environ.get("CODEX_THREAD_ID")
    try:
        if args.command == "run":
            return run_background(command, read_actions(role))
        plain_watch_in_codex = args.command == "watch" and thread and not args.codex
        codex = require_codex(role.name, thread) if args.codex and args.worker is None else None
        repo = args.repo or (None if plain_watch_in_codex else default_repo())
        if args.command == "pending":
            pending(role, repo, gh_api)
            return 0
        state = Path(args.state or default_state(role.name)).resolve()
        if args.worker is not None:
            if not args.codex or not thread:
                parser.error("invalid Codex listener worker")
            run_codex_listener(role, repo, state, args.interval, args.worker, thread, args.idle)
            return 0
        watcher = None if plain_watch_in_codex else Watcher(role, repo, gh_api, state, idle=args.idle)
        state.parent.mkdir(parents=True, exist_ok=True)
        with position_path(state, ".owner").open("a+") as owner:
            with position_path(state, ".startup").open("a") as startup:
                fcntl.flock(startup, fcntl.LOCK_EX)
                claim_position(owner, role.name, args.codex, plain_watch_in_codex)
                if codex:
                    try:
                        pid, log_path = start_codex_listener(watcher, args.interval, owner, thread, codex)
                    except (OSError, RuntimeError, ValueError) as error:
                        raise RuntimeError(f"{error}; no listener is running for this position. "
                                           f"Retry {role.name} watch --codex or use {role.name} wait in the foreground") from error
                    print(f"Codex listener PID {pid}; log {log_path}", flush=True)
                    return 0
                record_owner(owner, os.getpid())
            if args.command == "wait":
                return wait(watcher, args.interval, args.timeout)
            watch(watcher, args.interval)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"collaboration events: {error}", file=sys.stderr)
        return FAILED
    return 0


if __name__ == "__main__":
    sys.exit(main())
