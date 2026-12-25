#!/usr/bin/env python3
"""Report the GitHub events that a collaboration role acts on.

The roles of docs/collaboration/ share one GitHub account, so the tool tells them apart by the status
labels that each role sets and by the signature on the first line of a comment or pull request. A
role hears the status labels that the other roles set, the pull requests that other roles open (the
lead only), merges and closes, and the comments and reviews that it did not sign itself. The
implementer follows only the pull requests that it signed.

`wait` polls until at least one event arrives, prints the events and exits, so that an agent without
background notifications runs it again after handling them. `watch` prints events as they arrive
until it is stopped. `pending` prints the issues and pull requests that wait on the role now. Run it
when a session starts: an event that an earlier session received but did not handle is not reported
again.

Each role keeps its position under the Git common directory, so a later run reports what happened
in between and the worktrees of one repository share it. The first run only records the position,
and nothing from before it is reported."""

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
import time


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


@dataclass(frozen=True)
class Role:
    signatures: tuple
    labels: frozenset
    own_pulls_only: bool
    pending: tuple


ROLES = {
    "lead": Role(signatures=("角色：主管", "Role: lead"),
                 labels=frozenset({"status:in-progress", "status:review", "status:blocked"}),
                 own_pulls_only=False,
                 pending=(("status:review", "pull"), ("status:approved", "pull"), ("status:blocked", None))),
    "implementer": Role(signatures=("角色：实现", "Role: implementer"),
                        labels=frozenset({"status:ready", "status:changes", "status:approved", "status:blocked"}),
                        own_pulls_only=True,
                        pending=(("status:changes", "pull"), ("status:ready", "issue"), ("status:in-progress", "issue"),
                                 ("status:blocked", None))),
}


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


def signed(body):
    """Split a comment into its signature line, or "unsigned", and the rest of its text on one line."""
    lines = [line.strip() for line in (body or "").splitlines() if line.strip()]
    if lines and SIGNATURE.match(lines[0]):
        return lines[0], " ".join(lines[1:])[:100]
    return "unsigned", " ".join(lines)[:100]


def foreign(role, entry):
    """Whether `entry` is a pull request of another role that `role` does not follow."""
    return role.own_pulls_only and kind(entry) == "pull" and not signed(entry.get("body"))[0].startswith(role.signatures)


class Watcher:
    """Turns the changes of one repository since the saved position into a role's events."""

    def __init__(self, role, repo, api, state_path, clock=utc_now):
        self.role = role
        self.repo = repo
        self.api = api
        self.state_path = Path(state_path)
        self.clock = clock

    def poll(self):
        """Return the events since the saved position and save the new position. A poll that raises
        leaves the saved position as it was, so the next poll reports the same events."""
        started = self.clock()
        if not self.state_path.exists():
            items = {str(entry["number"]): {"labels": status_labels(entry)}
                     for entry in self.api(f"repos/{self.repo}/issues?state=open&per_page=100")}
            self.save({"since": started, "floor": started, "items": items, "seen": []})
            return []
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        since = max(earlier(state["since"], OVERLAP), state.get("floor", ""))
        seen = set(state["seen"])
        lines = []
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
            return foreign(self.role, entries[number])

        for entry in updated:
            if not ignored(str(entry["number"])):
                lines += self.item_events(entry, state["items"], since, seen, state["seen"])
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
                            review_signature = signed(review["body"])[0]
                lines += self.comment_event(f"{what}:{comment['id']}", number, what, comment["body"],
                                            comment["html_url"], seen, state["seen"], review_signature)
        for entry in updated:
            if kind(entry) == "pull" and entry["state"] == "open" and not ignored(str(entry["number"])):
                for review in reviews_of(str(entry["number"])):
                    if review["body"] and (review.get("submitted_at") or "") >= since:
                        lines += self.comment_event(f"review:{review['id']}", str(entry["number"]), "review",
                                                    review["body"], review["html_url"], seen, state["seen"])
        state["since"] = started
        state["seen"] = state["seen"][-SEEN:]
        self.save(state)
        return lines

    def item_events(self, entry, items, since, seen, order):
        number = str(entry["number"])
        item_kind = kind(entry)
        title = f"{entry['title']} {entry['html_url']}"
        labels = status_labels(entry)
        known = items.get(number)
        lines = []
        # The implementer follows only its own pull requests, so only the lead hears one open.
        if known is None and item_kind == "pull" and entry["state"] == "open" and entry["created_at"] >= since \
                and not signed(entry.get("body"))[0].startswith(self.role.signatures):
            lines.append(f"#{number} pull request opened: {title}")
        # An item that the position does not know was opened or labeled since, or closed before the
        # baseline; only an open one can have gained a label the role still has to act on.
        old = known["labels"] if known else ([] if entry["state"] == "open" else labels)
        for label in labels:
            if label not in old and label in self.role.labels:
                lines.append(f"#{number} {noun(item_kind)} labeled {label}: {title}")
        if entry["state"] == "closed":
            # The next poll overlaps this one and returns the item again, no longer known; the
            # closing time tells a close already reported from a new one after reopening.
            key = f"closed:{number}:{entry.get('closed_at')}"
            if key not in seen and (known is not None or (entry.get("closed_at") or "") >= since):
                seen.add(key)
                order.append(key)
                merged = item_kind == "pull" and entry["pull_request"].get("merged_at")
                lines.append(f"#{number} {noun(item_kind)} {'merged' if merged else 'closed'}: {title}")
            items.pop(number, None)
        else:
            items[number] = {"labels": labels}
        return lines

    def comment_event(self, key, number, what, body, url, seen, order, review_signature=None):
        """Return the event for a comment unless it was reported already or the role signed it. A
        comment's own signature line wins over the signature of the review that it belongs to."""
        if key in seen:
            return []
        seen.add(key)
        order.append(key)
        signature, text = signed(body)
        if signature == "unsigned" and review_signature:
            signature = review_signature
        if signature.startswith(self.role.signatures):
            return []
        return [f"#{number} {what} [{signature}] {text} {url}"]

    def save(self, state):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.state_path)


def wait(watcher, interval, timeout=None, sleep=time.sleep, out=sys.stdout, err=sys.stderr):
    """Poll until events arrive and print them. Return 0 after events, TIMED_OUT when `timeout`
    seconds pass without any, and FAILED after FAILURES polls in a row fail."""
    waited = 0
    failures = 0
    while True:
        try:
            lines = watcher.poll()
            failures = 0
        except Exception as error:  # Network and API errors are retried at the next poll.
            failures += 1
            print(f"poll failed: {error}", file=err, flush=True)
            if failures >= FAILURES:
                print(f"{FAILURES} polls in a row failed; stopping", file=err, flush=True)
                return FAILED
            lines = []
        if lines:
            for line in lines:
                print(line, file=out, flush=True)
            return 0
        if timeout is not None and waited >= timeout:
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
            for line in watcher.poll():
                print(line, file=out, flush=True)
            failures = 0
        except Exception as error:  # Network and API errors are retried at the next poll.
            failures += 1
            print(f"poll failed: {error}", file=err, flush=True)
            if failures == FAILURES:
                print(f"watch: {FAILURES} polls in a row failed: {error}", file=out, flush=True)
        if polls is None or count < polls:
            sleep(interval)


def pending(role, repo, api, out=sys.stdout):
    """Print the open issues and pull requests whose status label waits on the role."""
    entries = api(f"repos/{repo}/issues?state=open&per_page=100")
    for label, wanted in role.pending:
        for entry in entries:
            if label in status_labels(entry) and wanted in (None, kind(entry)) and not foreign(role, entry):
                print(f"#{entry['number']} {noun(kind(entry))} {label}: {entry['title']} {entry['html_url']}", file=out)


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
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("role", choices=sorted(ROLES), help="the role whose events to report")
    parser.add_argument("command", choices=("wait", "watch", "pending"))
    parser.add_argument("--repo", help="OWNER/NAME (default: the repository of this checkout)")
    parser.add_argument("--state", help="position file (default: ccx-collaboration/ROLE.json in the Git common directory)")
    parser.add_argument("--interval", type=int, default=60, help="seconds between polls (default: 60)")
    parser.add_argument("--timeout", type=int, help=f"wait: give up after this many seconds with status {TIMED_OUT}")
    args = parser.parse_args(argv)
    role = ROLES[args.role]
    repo = args.repo or default_repo()
    if args.command == "pending":
        pending(role, repo, gh_api)
        return 0
    watcher = Watcher(role, repo, gh_api, args.state or default_state(args.role))
    if args.command == "wait":
        return wait(watcher, args.interval, args.timeout)
    watch(watcher, args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
