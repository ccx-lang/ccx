#!/usr/bin/env python3
"""Checks that tools/collaboration_events.py reports to each role the label changes that other roles
make, the pull requests opened, merged or closed, and the comments and reviews that the role did not
sign; that the implementer follows only its own pull requests; that it keeps its position between
runs; and that `wait`, `watch` and `pending` behave as docs/collaboration/README.md describes."""

from contextlib import contextmanager
from io import StringIO
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import collaboration_events as events


REPO = "owner/repo"
ACCOUNT = "shared-account"
STATUS = ("status:ready", "status:in-progress", "status:blocked", "status:review", "status:changes", "status:approved")
# The labels that the table of docs/collaboration/README.md lists for each role, written out here so
# that a change to the tool's own table cannot also change what the test expects.
DOCUMENTED = {"implementer": ("status:ready", "status:changes", "status:approved", "status:blocked"),
              "lead": ("status:in-progress", "status:review", "status:blocked")}
SHARED_STEPS = {
    "blocked": ("blocked",),
    "comment": ("comment",),
    "label-mismatch": ("label-mismatch",),
    "wait-next": ("wait-next",),
    "watch-next": ("watch-next",),
    "codex-next": ("codex-next",),
}
EXPECTED_STEPS = {
    "implementer": {
        **SHARED_STEPS,
        "ready": ("claim", "subtasks", "implement", "check-comments", "open-pr", "request-review"),
        "in-progress": ("resume", "subtasks", "implement", "check-comments", "open-pr", "request-review"),
        "changes": ("read-review", "check-comments", "reply-review", "request-review"),
        "approved": ("approved",),
        "pending-comment": ("pending-comment", "comment"),
        "background-success": ("background-success",),
        "background-failure": ("background-failure",),
        "issue-closed": ("issue-closed",),
        "pull-ended": ("pull-ended",),
    },
    "lead": {
        **SHARED_STEPS,
        "in-progress": ("in-progress",),
        "review": ("review",),
        "approved": ("release",),
        "review-passed": ("release",),
        "review-changes": ("review-changes",),
        "issue-closed": ("clean-up",),
        "pull-ended": ("tick-subtask", "clean-up"),
        "pull-opened": ("pull-opened",),
        "external-comment": ("external-comment",),
        "idle": ("idle",),
    },
}


def expected_steps(role):
    document = events.ROOT / "docs" / "collaboration" / f"{role}.md"
    fragments = events.read_step_fragments(document)
    return {action: "\n\n".join(fragments[name] for name in names)
            for action, names in EXPECTED_STEPS[role].items()}


PULL_LABELS = ("status:review", "status:changes", "status:approved")


def issue(number, labels=(), state="open", pull=False, merged_at=None, created_at="2026-12-01T00:00:00Z",
          closed_at=None, title="Task", body=None, login=ACCOUNT):
    """An issue signed by the lead, or a pull request signed by the implementer unless `body` says otherwise."""
    if body is None:
        body = "Role: implementer\n\nCloses #7" if pull else "角色：主管\n\n任务"
    entry = {"number": number, "title": title, "html_url": f"https://github.com/{REPO}/issues/{number}",
             "labels": [{"name": name} for name in labels], "state": state, "created_at": created_at,
             "closed_at": closed_at, "body": body, "user": {"login": login}}
    if pull:
        entry["pull_request"] = {"merged_at": merged_at}
    return entry


def comment(identifier, number, body, url_kind="issue_url", review=None, login=ACCOUNT, created_at=None):
    entry = {"id": identifier, "body": body, url_kind: f"https://api.github.com/repos/{REPO}/issues/{number}",
             "html_url": f"https://github.com/{REPO}/issues/{number}#issuecomment-{identifier}",
             "user": {"login": login}, "created_at": created_at}
    if review is not None:
        entry["pull_request_review_id"] = review
    return entry


class FakeGitHub:
    """Answers the API paths that the tool requests from a table that a test edits between polls."""

    def __init__(self):
        self.open_issues = []
        self.updated = []
        self.comments = []
        self.review_comments = []
        self.reviews = {}
        self.item_comments = {}
        self.item_review_comments = {}
        self.commits = {}
        self.items = {}
        self.requests = []

    def __call__(self, path):
        self.requests.append(path)
        if path == "user":
            return [{"login": ACCOUNT}]
        if path.startswith(f"repos/{REPO}/issues?state=open"):
            return self.open_issues
        if path.startswith(f"repos/{REPO}/issues?state=all"):
            return self.updated
        if path.startswith(f"repos/{REPO}/issues/comments"):
            return self.comments
        if path.startswith(f"repos/{REPO}/pulls/comments"):
            return self.review_comments
        if path.startswith(f"repos/{REPO}/pulls/") and "/reviews" in path:
            return self.reviews.get(path.split("/")[4], [])
        if path.startswith(f"repos/{REPO}/pulls/") and "/commits" in path:
            return self.commits.get(path.split("/")[4], [])
        if path.startswith(f"repos/{REPO}/pulls/") and "/comments" in path:
            return self.item_review_comments.get(path.split("/")[4], [])
        if path.startswith(f"repos/{REPO}/issues/") and "/comments" in path:
            return self.item_comments.get(path.split("/")[4], [])
        if path.startswith(f"repos/{REPO}/issues/") and path.split("/")[4].isdigit():
            number = path.split("/")[4]
            return [self.items.get(number) or issue(int(number))]
        raise AssertionError(f"unexpected request {path}")


class GitHubApiTest(unittest.TestCase):
    def test_pages_are_joined_and_an_object_is_a_list_of_one(self):
        # `gh api --paginate --slurp` wraps the pages of a list in one array, and an object in an array of one.
        outputs = {"list": '[[{"number": 1}], [{"number": 2}]]', "object": '[{"number": 3}]'}

        def run(command, **_):
            return subprocess.CompletedProcess(command, 0, stdout=outputs[command[-1]], stderr="")
        with mock.patch.object(events.subprocess, "run", run):
            self.assertEqual(events.gh_api("list"), [{"number": 1}, {"number": 2}])
            self.assertEqual(events.gh_api("object"), [{"number": 3}])


class Clock:
    def __init__(self):
        self.time = "2026-12-25T08:00:00Z"

    def __call__(self):
        return self.time


def headlines(watcher):
    return [notice.line for notice in watcher.poll()]


def watch_once(watcher):
    out = StringIO()
    events.watch(watcher, 60, out=out, polls=1)
    return out.getvalue()


class Events(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "state" / "role.json"
        self.github = FakeGitHub()
        self.clock = Clock()

    def watcher(self, role):
        return events.Watcher(events.ROLES[role], REPO, self.github, self.state, self.clock)

    def started(self, role, open_issues=()):
        """Return a watcher whose baseline at 08:00 knows `open_issues` and whose next poll starts at 08:01."""
        self.state.unlink(missing_ok=True)
        self.github.open_issues = list(open_issues)
        self.github.updated = []
        self.clock.time = "2026-12-25T08:00:00Z"
        watcher = self.watcher(role)
        self.assertEqual(headlines(watcher), [])
        self.clock.time = "2026-12-25T08:01:00Z"
        return watcher

    def since_of(self, request):
        return request.split("since=")[1].split("&")[0]

    def updated_request(self, offset):
        return next(path for path in self.github.requests[offset:] if "?state=all" in path)


class LabelTest(Events):
    def test_each_role_hears_the_labels_that_its_table_lists(self):
        # A role that heard every label would hear its own actions; one that lost a listed label would
        # miss the step that waits on it.
        for role, heard in DOCUMENTED.items():
            for label in STATUS:
                with self.subTest(role=role, label=label):
                    pull = label in PULL_LABELS
                    watcher = self.started(role, [issue(5, pull=pull)])
                    self.github.updated = [issue(5, [label], pull=pull)]
                    noun = "pull request" if pull else "issue"
                    expected = f"#5 {noun} labeled {label}: Task https://github.com/{REPO}/issues/5"
                    output = watch_once(watcher)
                    self.assertEqual([line for line in output.splitlines() if line.startswith("#")],
                                     [expected] if label in heard else [])
                    if label in heard:
                        action = label.removeprefix("status:")
                        steps = expected_steps(role)
                        self.assertEqual(output, f"{expected}\n{steps[action]}\n{steps['watch-next']}\n")

    def test_a_removed_label_is_not_an_event(self):
        watcher = self.started("implementer", [issue(7, ["status:changes"], pull=True)])
        self.github.updated = [issue(7, [], pull=True)]
        self.assertEqual(headlines(watcher), [])

    def test_implementer_pr_signatures_allow_the_legacy_whitespace(self):
        for body in ("Role: implementer \nDetails", "\nRole: implementer\nDetails"):
            with self.subTest(body=body):
                watcher = self.started("implementer")
                pull = issue(7, ["status:changes"], pull=True, body=body)
                self.github.updated = [pull]
                self.github.open_issues = [pull]
                self.assertIn(f"#7 pull request labeled status:changes: Task https://github.com/{REPO}/issues/7",
                              headlines(watcher))
                out = StringIO()
                events.pending(events.ROLES["implementer"], REPO, self.github, out)
                self.assertIn("#7 pull request status:changes", out.getvalue())

    def test_a_label_on_the_wrong_item_keeps_the_event_but_has_no_action(self):
        for role, label in (("implementer", "status:changes"), ("lead", "status:review")):
            with self.subTest(role=role):
                watcher = self.started(role, [issue(7)])
                self.github.updated = [issue(7, [label])]
                output = watch_once(watcher)
                self.assertIn(f"#7 issue labeled {label}:", output)
                self.assertIn(expected_steps(role)["label-mismatch"], output)
                self.assertNotIn("gh pr", output)


class StateChangeTest(Events):
    def test_both_roles_hear_a_merge_and_a_close(self):
        for role in ("implementer", "lead"):
            with self.subTest(role=role):
                watcher = self.started(role, [issue(9, pull=True), issue(10)])
                self.github.updated = [
                    issue(9, state="closed", pull=True, merged_at="2026-12-25T08:00:30Z", closed_at="2026-12-25T08:00:30Z"),
                    issue(10, state="closed", closed_at="2026-12-25T08:00:40Z")]
                self.assertEqual(headlines(watcher), [f"#9 pull request merged: Task https://github.com/{REPO}/issues/9",
                                                  f"#10 issue closed: Task https://github.com/{REPO}/issues/10"])

    def test_a_merge_seen_again_in_the_overlap_is_reported_once(self):
        # The next poll asks from before the merge, so GitHub returns the merged pull request again;
        # a second report would make the implementer clean up and claim twice.
        for role in ("implementer", "lead"):
            with self.subTest(role=role):
                watcher = self.started(role, [issue(9, pull=True)])
                self.github.updated = [issue(9, state="closed", pull=True, merged_at="2026-12-25T08:00:50Z",
                                             closed_at="2026-12-25T08:00:50Z")]
                self.assertEqual(len(headlines(watcher)), 1)
                self.clock.time = "2026-12-25T08:01:30Z"
                self.assertEqual(headlines(watcher), [])

    def test_a_close_after_reopening_is_reported_again(self):
        watcher = self.started("lead", [issue(10)])
        self.github.updated = [issue(10, state="closed", closed_at="2026-12-25T08:00:40Z")]
        self.assertEqual(len(headlines(watcher)), 1)
        self.clock.time = "2026-12-25T08:02:00Z"
        self.github.updated = [issue(10)]
        self.assertEqual(headlines(watcher), [])
        self.clock.time = "2026-12-25T08:03:00Z"
        self.github.updated = [issue(10, state="closed", closed_at="2026-12-25T08:02:30Z")]
        self.assertEqual(headlines(watcher), [f"#10 issue closed: Task https://github.com/{REPO}/issues/10"])

    def test_only_the_lead_hears_a_new_pull_request(self):
        for role, expected in (("lead", [f"#11 pull request opened: Task https://github.com/{REPO}/issues/11"]),
                               ("implementer", [])):
            with self.subTest(role=role):
                watcher = self.started(role)
                self.github.updated = [issue(11, pull=True, created_at="2026-12-25T08:00:20Z")]
                self.assertEqual(headlines(watcher), expected)

    def test_a_role_does_not_hear_the_pull_requests_it_opened(self):
        # The lead's own pull requests are signed `Role: lead`; the implementer's reach the lead.
        watcher = self.started("lead")
        self.github.updated = [issue(14, pull=True, created_at="2026-12-25T08:00:20Z", body="Role: lead\n\nWhy"),
                               issue(15, pull=True, created_at="2026-12-25T08:00:30Z")]
        self.assertEqual(headlines(watcher), [f"#15 pull request opened: Task https://github.com/{REPO}/issues/15"])

    def test_the_implementer_follows_only_its_own_pull_requests(self):
        # When the lead's own pull request needs changes or merges, only the lead acts on it; the
        # implementer must neither rework it nor clean up its own worktree.
        def lead_pull(labels=(), **fields):
            return issue(20, labels, pull=True, body="Role: lead\n\nWhy", **fields)
        merged = {"state": "closed", "merged_at": "2026-12-25T08:01:40Z", "closed_at": "2026-12-25T08:01:40Z"}
        for role, expected in (("implementer", ([], [])),
                               ("lead", ([f"#20 comment [角色：审核] 结论：需修改 https://github.com/{REPO}/issues/20#issuecomment-1"],
                                         [f"#20 pull request merged: Task https://github.com/{REPO}/issues/20"]))):
            with self.subTest(role=role):
                watcher = self.started(role, [lead_pull(["status:review"])])
                self.github.updated = [lead_pull(["status:changes"])]
                self.github.comments = [comment(1, 20, "角色：审核\n结论：需修改")]
                self.github.reviews["20"] = [
                    {"id": 4, "user": {"login": ACCOUNT}, "body": "角色：审核\n结论：需修改", "submitted_at": "2026-12-25T08:00:50Z", "html_url": "r4"}]
                if role == "lead":
                    expected[0].append("#20 review [角色：审核] 结论：需修改 r4")
                self.assertEqual(headlines(watcher), expected[0])
                self.github.comments = []
                self.clock.time = "2026-12-25T08:02:00Z"
                self.github.updated = [lead_pull(**merged)]
                self.assertEqual(headlines(watcher), expected[1])

    def test_an_item_unknown_to_the_baseline_reports_only_recent_changes(self):
        # A comment on a long-closed issue updates it without closing or labeling it again; a new
        # issue that already carries a label reports that label.
        watcher = self.started("implementer")
        self.github.updated = [issue(3, ["status:ready"], state="closed", closed_at="2026-11-01T00:00:00Z"),
                               issue(12, ["status:ready"], created_at="2026-12-25T08:00:10Z")]
        self.assertEqual(headlines(watcher),
                         [f"#12 issue labeled status:ready: Task https://github.com/{REPO}/issues/12"])


class CommentTest(Events):
    def test_a_role_does_not_hear_its_own_signed_comments(self):
        bodies = ["角色：主管\n\n已放行。", "角色：实现\n\n已领取。", "角色：审核\n结论：通过", "Role: implementer\n\nCloses #7",
                  "合并后再看。"]
        expected = {
            "implementer": ["[角色：主管] 已放行。", "[角色：审核] 结论：通过", "[unsigned] 合并后再看。"],
            "lead": ["[角色：实现] 已领取。", "[角色：审核] 结论：通过", "[Role: implementer] Closes #7",
                     "[unsigned] 合并后再看。"],
        }
        for role in expected:
            with self.subTest(role=role):
                watcher = self.started(role)
                self.github.comments = [comment(index, 7, body) for index, body in enumerate(bodies)]
                reported = headlines(watcher)
                self.assertEqual([line.split(" ", 2)[2].rsplit(" ", 1)[0] for line in reported], expected[role])
                self.assertTrue(all(line.startswith("#7 comment ") for line in reported))

    def test_comment_signatures_keep_the_original_spacing_and_suffix_rules(self):
        watcher = self.started("implementer", [issue(7)])
        self.github.comments = [comment(1, 7, "\n 角色：实现  \n本人回复。"),
                                comment(2, 7, " 角色：主管（裁决） \n请继续。"),
                                comment(3, 7, "角色：实现（补充）\n补充回复。")]
        self.assertEqual(headlines(watcher),
                         [f"#7 comment [角色：主管（裁决）] 请继续。 https://github.com/{REPO}/issues/7#issuecomment-2"])

    def test_empty_review_wrappers_do_not_echo_a_signed_thread_reply(self):
        watcher = self.started("implementer", [issue(9, pull=True)])
        self.github.updated = self.github.open_issues[:]
        self.github.review_comments = [comment(1, 9, "角色：实现\n已经处理。", "pull_request_url", review=2),
                                        comment(3, 9, "角色：主管\n还有一项。", "pull_request_url", review=4)]
        self.github.item_review_comments["9"] = [dict(entry, created_at="2026-12-25T08:00:50Z")
                                                  for entry in self.github.review_comments]
        self.github.item_review_comments["9"][0]["created_at"] = "2026-12-25T08:00:40Z"
        self.github.reviews["9"] = [{"id": identifier, "user": {"login": ACCOUNT}, "body": "",
                                      "submitted_at": when, "html_url": f"review-{identifier}"}
                                     for identifier, when in ((2, "2026-12-25T08:00:40Z"), (4, "2026-12-25T08:00:50Z"))]
        self.assertEqual(headlines(watcher),
                         [f"#9 review comment [角色：主管] 还有一项。 https://github.com/{REPO}/issues/9#issuecomment-3"])
        out = StringIO()
        events.pending(events.ROLES["implementer"], REPO, self.github, out)
        self.assertIn("还有一项。", out.getvalue())
        self.assertNotIn("review-2", out.getvalue())
        self.assertNotIn("review-4", out.getvalue())

    def test_a_comment_on_an_item_missing_from_the_updated_list_is_filtered_by_its_item(self):
        # A comment that arrives after the poll listed the updated items, or an edited comment, names an
        # item that the list does not hold; the implementer must still skip the lead's pull request.
        self.github.items = {"20": issue(20, pull=True, body="Role: lead\n\nWhy"),
                             "9": issue(9, pull=True), "7": issue(7)}
        for role, expected in (("implementer", ["#9", "#7"]), ("lead", ["#9", "#7", "#20"])):
            with self.subTest(role=role):
                watcher = self.started(role)
                self.github.comments = [comment(1, 20, "角色：主管\n\n已修正。"), comment(2, 9, "角色：审核\n\n看过了。"),
                                        comment(3, 7, "角色：审核\n\n补充。")]
                self.github.review_comments = [comment(5, 20, "这里漏了诊断。", "pull_request_url", review=6)]
                self.github.reviews["20"] = [{"id": 6, "user": {"login": ACCOUNT}, "body": "角色：审核\n结论：需修改", "submitted_at": "x",
                                              "html_url": "r6"}]
                self.assertEqual([line.split()[0] for line in headlines(watcher)], expected)

    def test_the_position_keeps_the_newest_reported_ids(self):
        # The overlap returns the latest comments again, so the ids kept must be the newest ones.
        original = events.SEEN
        events.SEEN = 2
        self.addCleanup(setattr, events, "SEEN", original)
        watcher = self.started("lead")
        self.github.comments = [comment(n, 7, f"角色：实现\n\n第 {n} 条。") for n in (1, 2, 3)]
        self.assertEqual(len(headlines(watcher)), 3)
        self.github.comments = [comment(n, 7, f"角色：实现\n\n第 {n} 条。") for n in (2, 3, 4)]
        self.assertEqual([line.split()[4] for line in headlines(watcher)], ["4"])

    def test_a_comment_seen_in_an_overlapping_window_is_reported_once(self):
        # Each poll asks a little before the previous one ended, so the same comment comes back.
        watcher = self.started("lead")
        self.github.comments = [comment(1, 7, "角色：实现\n\n有个问题。")]
        self.assertEqual(len(headlines(watcher)), 1)
        self.assertEqual(headlines(watcher), [])

    def test_review_comments_and_reviews_are_reported(self):
        watcher = self.started("implementer", [issue(9, ["status:review"], pull=True)])
        self.github.updated = [issue(9, ["status:review"], pull=True)]
        self.github.review_comments = [comment(5, 9, "角色：审核\n\n这里漏了诊断。", "pull_request_url")]
        self.github.reviews["9"] = [
            {"id": 1, "user": {"login": ACCOUNT}, "body": "角色：审核\n结论：需修改", "submitted_at": "2026-12-25T08:00:50Z", "html_url": "u1"},
            {"id": 2, "user": {"login": ACCOUNT}, "body": "", "submitted_at": "2026-12-25T08:00:55Z", "html_url": "u2"},
            {"id": 3, "user": {"login": ACCOUNT}, "body": "角色：审核\n结论：通过", "submitted_at": "2026-12-20T00:00:00Z", "html_url": "u3"}]
        self.assertEqual(headlines(watcher), [
            f"#9 review comment [角色：审核] 这里漏了诊断。 https://github.com/{REPO}/issues/9#issuecomment-5",
            "#9 review [角色：审核] 结论：需修改 u1"])

    def test_an_inline_comment_carries_the_signature_of_its_review(self):
        # Inline comments of a review are unsigned themselves; the review body names the role. A
        # comment's own signature wins, as in a reply that its author signed.
        for role, others in (("implementer", ["[角色：主管] 可以合并。"]), ("lead", ["[角色：实现] 已在 abc123 修正。"])):
            with self.subTest(role=role):
                watcher = self.started(role, [issue(9, ["status:review"], pull=True)])
                self.github.updated = [issue(9, ["status:review"], pull=True)]
                self.github.review_comments = [
                    comment(5, 9, "必须修改：漏了诊断。", "pull_request_url", review=1),
                    comment(6, 9, "这里再看看。", "pull_request_url", review=2),
                    comment(7, 9, "可以合并。", "pull_request_url", review=3),
                    comment(8, 9, "角色：实现\n已在 abc123 修正。", "pull_request_url", review=1)]
                self.github.reviews["9"] = [
                    {"id": 1, "user": {"login": ACCOUNT}, "body": "角色：审核\n结论：需修改", "submitted_at": "2026-12-20T00:00:00Z", "html_url": "u1"},
                    {"id": 2, "user": {"login": ACCOUNT}, "body": "", "submitted_at": "2026-12-20T00:00:00Z", "html_url": "u2"},
                    {"id": 3, "user": {"login": ACCOUNT}, "body": "角色：主管\n裁决", "submitted_at": "2026-12-20T00:00:00Z", "html_url": "u3"}]
                reported = [line.split(" ", 3)[3].rsplit(" ", 1)[0] for line in headlines(watcher)]
                self.assertEqual(reported, ["[角色：审核] 必须修改：漏了诊断。", "[unsigned] 这里再看看。"] + others)


class PositionTest(Events):
    def test_the_first_run_reports_nothing_and_later_runs_resume(self):
        self.started("implementer", [issue(7, ["status:review"], pull=True)])
        self.assertTrue(self.state.exists())
        # Events between two runs reach the next run, which reads the position from the file.
        self.github.updated = [issue(7, ["status:changes"], pull=True)]
        self.assertEqual(len(headlines(self.watcher("implementer"))), 1)
        self.assertEqual(headlines(self.watcher("implementer")), [])

    def test_each_poll_asks_from_the_previous_start_less_the_overlap(self):
        # The first poll asks from the baseline, not from before it, so that what happened before
        # the first run is not reported; later polls overlap the previous one by a minute.
        watcher = self.started("lead")
        self.clock.time = "2026-12-25T08:03:00Z"
        first = len(self.github.requests)
        headlines(watcher)
        self.assertEqual(self.since_of(self.updated_request(first)), "2026-12-25T08:00:00Z")
        self.clock.time = "2026-12-25T08:06:00Z"
        second = len(self.github.requests)
        headlines(watcher)
        self.assertEqual(self.since_of(self.updated_request(second)), "2026-12-25T08:02:00Z")

    def test_a_failed_poll_keeps_the_previous_position(self):
        watcher = self.started("implementer", [issue(7, ["status:review"], pull=True)])
        self.clock.time = "2026-12-25T08:03:00Z"
        self.github.updated = [issue(7, ["status:changes"], pull=True)]
        self.github.comments = None  # Iterating None raises inside the poll.
        with self.assertRaises(TypeError):
            headlines(watcher)
        self.github.comments = []
        self.clock.time = "2026-12-25T08:04:00Z"
        retry = len(self.github.requests)
        self.assertEqual(len(headlines(self.watcher("implementer"))), 1)
        # The retry still asks from the position before the failure, or GitHub would leave out what
        # changed in between.
        self.assertEqual(self.since_of(self.updated_request(retry)), "2026-12-25T08:00:00Z")

    def test_an_event_without_steps_does_not_consume_the_position(self):
        watcher = self.started("implementer")
        previous = self.state.read_bytes()
        self.github.updated = [issue(7, ["status:ready"])]
        with mock.patch.object(watcher, "item_events", return_value=[events.Notice("new event", "new-action")]):
            with self.assertRaisesRegex(ValueError, "missing event action 'new-action'"):
                watcher.poll()
        self.assertEqual(self.state.read_bytes(), previous)
        self.assertIn("labeled status:ready", headlines(watcher)[0])


class IdlePromptTest(Events):
    def setUp(self):
        super().setUp()
        self.prompts = self.state.parent.parent / "prompts.md"
        self.prompts.write_text("# Intro\n\nFor readers only.\n\n## First?\n\nFirst body.\n\n"
                                "## Second?\n\nSecond body.\n\n## Third?\n\nThird body.\n")
        patch = mock.patch.object(events, "IDLE_PROMPTS", self.prompts)
        patch.start()
        self.addCleanup(patch.stop)

    def at(self, time):
        self.clock.time = f"2026-12-25T{time}Z"

    def prompt(self, watcher, title):
        notices = watcher.poll()
        self.assertEqual([notice.action for notice in notices], ["idle"])
        self.assertEqual(notices[0].line.splitlines()[2], title)
        return notices[0].line

    def test_watch_prints_the_complete_prompt_once_at_thirty_minutes(self):
        watcher = self.started("lead")
        self.at("08:29:59")
        self.assertEqual(watch_once(watcher), "")
        self.at("08:30:00")
        out = mock.Mock(wraps=StringIO())
        events.watch(watcher, 60, out=out, polls=1)
        actions = expected_steps("lead")
        out.write.assert_called_once_with(
            "主管已连续 1800 秒没有收到事件。\n\nFirst?\n\nFirst body.\n"
            f"{actions['idle']}\n{actions['watch-next']}\n")
        self.assertEqual(watch_once(watcher), "")

    def test_twenty_minute_restarts_keep_the_timer_and_rotation(self):
        self.started("lead")
        self.at("08:20:00")
        second_process = self.watcher("lead")
        self.assertEqual(second_process.poll(), [])
        self.at("08:30:00")
        self.prompt(second_process, "First?")
        self.at("08:40:00")
        third_process = self.watcher("lead")
        self.assertEqual(third_process.poll(), [])
        self.at("09:00:00")
        message = self.prompt(third_process, "Second?")
        self.assertTrue(message.startswith("主管已连续 3600 秒没有收到事件。\n"))

    def test_event_wins_at_the_deadline_and_resumes_from_the_next_prompt(self):
        self.started("lead")
        self.at("08:30:00")
        self.prompt(self.watcher("lead"), "First?")
        self.at("09:00:00")
        self.github.updated = [issue(9, ["status:in-progress"])]
        self.assertEqual([notice.action for notice in self.watcher("lead").poll()], ["in-progress"])
        self.at("09:29:59")
        self.assertEqual(self.watcher("lead").poll(), [])
        self.at("09:30:00")
        self.prompt(self.watcher("lead"), "Second?")

    def test_rotation_stops_after_one_cycle_and_resumes_after_an_event(self):
        watcher = self.started("lead")
        for time, title in (("08:30:00", "First?"), ("09:00:00", "Second?"), ("09:30:00", "Third?")):
            self.at(time)
            self.prompt(watcher, title)
        self.at("10:00:00")
        self.assertEqual(self.watcher("lead").poll(), [])
        self.at("10:30:00")
        self.github.updated = [issue(9, ["status:blocked"])]
        self.assertEqual([notice.action for notice in watcher.poll()], ["blocked"])
        self.at("11:00:00")
        self.prompt(self.watcher("lead"), "First?")

    def test_reloading_the_document_adds_edits_and_removes_prompts(self):
        self.started("lead")
        self.at("08:30:00")
        self.prompt(self.watcher("lead"), "First?")
        self.prompts.write_text("# Replacement\n\n## First?\n\nEdited first.\n\n"
                                "## Third?\n\nEdited third.\n\n## Fourth?\n\nNew body.\n")
        watcher = self.watcher("lead")
        self.at("09:00:00")
        self.assertIn("Edited third.", self.prompt(watcher, "Third?"))
        self.at("09:30:00")
        self.assertIn("New body.", self.prompt(watcher, "Fourth?"))
        self.at("10:00:00")
        self.assertEqual(watcher.poll(), [])

        self.prompts.write_text("## Fifth?\n\nReplacement for the deleted last prompt.\n")
        self.prompt(self.watcher("lead"), "Fifth?")

    def test_missing_empty_or_bodyless_file_fails_without_advancing_the_position(self):
        self.started("lead")
        before = self.state.read_bytes()
        with mock.patch.object(events, "gh_api", self.github), \
                mock.patch.dict(os.environ, {"CODEX_THREAD_ID": ""}):
            for contents, error in ((None, "No such file"), ("# Intro", "no idle prompts"),
                                    ("## Empty?\n\n", "empty idle prompt")):
                with self.subTest(contents=contents):
                    if contents is None:
                        self.prompts.unlink()
                    else:
                        self.prompts.write_text(contents)
                    for command in ("watch", "wait"):
                        with mock.patch.object(events, command, return_value=0) as listen, \
                                mock.patch.object(events, "print", create=True) as output:
                            result = events.main(["lead", command, "--repo", REPO, "--state", str(self.state)])
                        listen.assert_not_called()
                        self.assertEqual(result, events.FAILED)
                        self.assertIn(error, output.call_args.args[0])
                        self.assertEqual(self.state.read_bytes(), before)

    def test_legacy_lead_position_starts_timing_on_its_first_new_poll(self):
        self.started("implementer")
        self.at("11:00:00")
        watcher = self.watcher("lead")
        self.assertEqual(watcher.poll(), [])
        self.at("11:29:59")
        self.assertEqual(watcher.poll(), [])
        self.at("11:30:00")
        self.prompt(watcher, "First?")

    def test_implementer_and_disabled_lead_have_no_prompts(self):
        for role, seconds in (("implementer", 1), ("lead", 0)):
            with self.subTest(role=role):
                self.started(role)
                watcher = events.Watcher(events.ROLES[role], REPO, self.github, self.state,
                                         self.clock, idle=seconds)
                self.at("12:00:00")
                self.assertEqual(watcher.poll(), [])

    def test_wait_returns_the_configured_prompt_with_continuation_steps(self):
        self.started("lead")
        watcher = events.Watcher(events.ROLES["lead"], REPO, self.github, self.state, self.clock, idle=120)
        self.at("08:01:59")
        out = StringIO()
        status = events.wait(watcher, 1, timeout=1, sleep=lambda _: self.at("08:02:00"), out=out)
        self.assertEqual(status, 0)
        actions = expected_steps("lead")
        self.assertEqual(out.getvalue(), "主管已连续 120 秒没有收到事件。\n\nFirst?\n\nFirst body.\n"
                         f"{actions['idle']}\n{actions['wait-next']}\n")

    def test_codex_recomputes_an_idle_prompt_without_consuming_it_early(self):
        watcher = self.started("lead")
        self.at("08:30:00")
        before = self.state.read_bytes()
        send = mock.Mock(side_effect=events.DeliveryError("retry"))
        delivery = events.CodexDelivery(watcher, send, lambda _: False)
        with self.assertRaises(events.DeliveryError):
            delivery.poll()
        self.assertEqual(self.state.read_bytes(), before)
        self.assertFalse(delivery.pending.exists())
        send.side_effect = None
        delivery = events.CodexDelivery(self.watcher("lead"), send, lambda _: False)
        delivery.poll()
        message = send.call_args.args[0]
        self.assertEqual(send.call_args_list[0].args[0], message)
        actions = expected_steps("lead")
        self.assertEqual(message, "主管已连续 1800 秒没有收到事件。\n\nFirst?\n\nFirst body.\n"
                         f"{actions['idle']}\n\n{actions['codex-next']}")
        delivery.poll()
        self.assertEqual(send.call_count, 2)

    def test_codex_checks_for_new_events_after_an_idle_prompt_delivery_fails(self):
        watcher = self.started("lead", [issue(9, pull=True)])
        self.at("08:30:00")
        send = mock.Mock(side_effect=events.DeliveryError("retry"))
        with self.assertRaises(events.DeliveryError):
            events.CodexDelivery(watcher, send, lambda _: False).poll()

        self.at("11:00:00")
        self.github.updated = [issue(9, ["status:review"], pull=True)]
        send.reset_mock(side_effect=True)
        delivery = events.CodexDelivery(self.watcher("lead"), send, lambda _: False)
        delivery.poll()
        actions = expected_steps("lead")
        send.assert_called_once_with(
            f"#9 pull request labeled status:review https://github.com/{REPO}/issues/9\n"
            f"{actions['review']}\n\n{actions['codex-next']}")
        delivery.poll()
        self.assertEqual(send.call_count, 1)


class CommandTest(Events):
    def run_wait(self, role, edits, timeout=None):
        """Run `wait` with a sleep that applies the next edit before the next poll."""
        out, err = StringIO(), StringIO()
        edits = iter(edits)

        def sleep(_):
            self.clock.time = f"2026-12-25T08:{len(self.github.requests) % 60:02d}:00Z"
            next(edits)()

        status = events.wait(self.watcher(role), interval=60, timeout=timeout, sleep=sleep, out=out, err=err)
        return status, out.getvalue(), err.getvalue()

    def failing_then(self, fails, last=lambda: None):
        """Edits that make each poll after the first fail or succeed as `fails` says, then run `last`."""
        def edit(index):
            def apply():
                self.github.comments = None if fails[index] else []
                if index == len(fails) - 1:
                    last()
            return apply
        self.github.comments = None if fails[0] else []
        return [edit(index) for index in range(1, len(fails))]

    def test_wait_polls_until_an_event_and_exits(self):
        self.started("implementer", [issue(9, ["status:review"], pull=True)])
        def later():
            self.github.updated = [issue(9, ["status:changes"], pull=True)]
        status, out, _ = self.run_wait("implementer", [lambda: None, later])
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines()[0], f"#9 pull request labeled status:changes: Task https://github.com/{REPO}/issues/9")
        self.assertIn("`gh pr view N --comments`", out)
        actions = events.read_actions(events.ROLES["implementer"])
        self.assertTrue(out.rstrip().endswith(actions["wait-next"]))
        self.assertNotIn(actions["watch-next"], out)

    def polls(self):
        return sum(request.startswith(f"repos/{REPO}/issues?state=all") for request in self.github.requests)

    def test_wait_gives_up_at_its_timeout(self):
        # With a 60-second interval, a 120-second timeout polls at 0, 60 and 120 seconds.
        self.started("implementer")
        before = self.polls()
        status, out, _ = self.run_wait("implementer", [lambda: None] * 3, timeout=120)
        self.assertEqual((status, self.polls() - before), (events.TIMED_OUT, 3))
        self.assertIn("implementer wait", out)
        self.assertEqual(out.strip(), events.read_actions(events.ROLES["implementer"])["wait-next"])

    def test_wait_stops_after_repeated_failures(self):
        self.started("implementer")
        self.github.comments = None
        before = self.polls()
        status, out, err = self.run_wait("implementer", [lambda: None] * events.FAILURES)
        self.assertEqual((status, out, self.polls() - before), (events.FAILED, "", events.FAILURES))
        self.assertIn(f"{events.FAILURES} polls in a row failed", err)

    def test_wait_counts_only_failures_in_a_row(self):
        # Two runs of failures split by a success are not a broken connection.
        self.started("implementer", [issue(9, ["status:review"], pull=True)])
        fails = [True] * (events.FAILURES - 1) + [False] + [True] * (events.FAILURES - 1) + [False]
        def event():
            self.github.updated = [issue(9, ["status:changes"], pull=True)]
        status, out, _ = self.run_wait("implementer", self.failing_then(fails, event))
        self.assertEqual(status, 0)
        self.assertIn("labeled status:changes", out)

    def test_watch_prints_events_and_reports_a_broken_connection_once(self):
        self.started("implementer", [issue(9, ["status:review"], pull=True)])
        self.github.updated = [issue(9, ["status:changes"], pull=True)]
        out, err = StringIO(), StringIO()
        events.watch(self.watcher("implementer"), 60, sleep=lambda _: None, out=out, err=err, polls=1)
        self.assertEqual(out.getvalue().count("labeled status:changes"), 1)
        # A listener that heard nothing could not tell a broken connection from a quiet repository.
        self.github.comments = None
        for polls, reports in ((events.FAILURES - 1, 0), (events.FAILURES, 1), (events.FAILURES + 2, 1)):
            out = StringIO()
            events.watch(self.watcher("implementer"), 60, sleep=lambda _: None, out=out, err=err, polls=polls)
            self.assertEqual(out.getvalue().count(f"{events.FAILURES} polls in a row failed"), reports)

    def test_watch_counts_only_failures_in_a_row(self):
        self.started("implementer")
        fails = [True] * (events.FAILURES - 1) + [False] + [True] * (events.FAILURES - 1)
        edits = iter(self.failing_then(fails))
        out, err = StringIO(), StringIO()
        events.watch(self.watcher("implementer"), 60, sleep=lambda _: next(edits)(), out=out, err=err, polls=len(fails))
        self.assertNotIn("polls in a row failed", out.getvalue())

    def test_pending_lists_what_waits_on_the_role(self):
        self.github.open_issues = [issue(7, ["status:ready"]), issue(8, ["status:in-progress"]),
                                   issue(9, ["status:changes"], pull=True), issue(10, ["status:review"], pull=True),
                                   issue(11, ["status:approved"], pull=True), issue(12, ["status:blocked"]),
                                   issue(13, ["status:ready"], pull=True),
                                   issue(14, ["status:changes"], pull=True, body="Role: lead\n\nWhy"),
                                   issue(15, ["status:blocked"], pull=True, body="Role: lead\n\nWhy")]
        out = StringIO()
        events.pending(events.ROLES["implementer"], REPO, self.github, out)
        self.assertEqual([line.split(":")[0] for line in out.getvalue().splitlines() if line.startswith("#")],
                         ["#9 pull request status", "#7 issue status", "#8 issue status", "#12 issue status"])
        for step in ("--add-label status:review", "--add-label status:in-progress", "git worktree list",
                     expected_steps("implementer")["blocked"]):
            self.assertIn(step, out.getvalue())
        out = StringIO()
        events.pending(events.ROLES["lead"], REPO, self.github, out)
        self.assertEqual([line.split()[0] for line in out.getvalue().splitlines() if line.startswith("#")],
                         ["#10", "#11", "#12", "#15"])
        for step in ("gh pr ready N --undo", "gh run watch RUN_ID --exit-status", "`status:blocked`"):
            self.assertIn(step, out.getvalue())
        self.assertFalse(self.state.exists())


class ActionTest(Events):
    def test_lifecycle_and_comment_steps_for_each_role(self):
        for role in ("implementer", "lead"):
            with self.subTest(role=role):
                watcher = self.started(role, [issue(7), issue(9, pull=True), issue(10, pull=True)])
                closed = "2026-12-25T08:00:50Z"
                self.github.updated = [issue(7, state="closed", closed_at=closed),
                                       issue(9, state="closed", closed_at=closed, pull=True, merged_at=closed),
                                       issue(10, state="closed", closed_at=closed, pull=True),
                                       issue(12, pull=True, created_at=closed)]
                self.github.comments = [comment(25, 7, "共同账号的评论")]
                output = watch_once(watcher)
                route = {"#7 issue closed": "issue-closed", "#9 pull request merged": "pull-ended",
                         "#10 pull request closed": "pull-ended"}
                if role == "lead":
                    route["#12 pull request opened"] = "pull-opened"
                route["#7 comment"] = "comment"
                steps = expected_steps(role)
                expected = {subject: steps[action] + "\n" for subject, action in route.items()}
                expected["#7 comment"] += steps["watch-next"] + "\n"
                self.assertEqual(event_blocks(output), expected)

    def test_corrupted_steps_fail_before_the_cursor_changes(self):
        root = self.state.parent
        original_reader = events.read_actions
        for role in events.ROLES:
            self.started(role)
            previous = self.state.read_bytes()
            path = Path("docs/collaboration") / f"{role}.md"
            doc = root / path
            doc.parent.mkdir(parents=True, exist_ok=True)
            original = (events.ROOT / path).read_text(encoding="utf-8")
            matches = list(re.finditer(r"^<!-- steps: ([a-z-]+) -->\n.*?^<!-- /steps -->$", original, re.M | re.S))
            self.assertTrue(matches)
            for match in matches:
                name, block = match[1], match[0]
                mutations = {
                    "delete": ("", "missing step fragments"),
                    "rename": (block.replace(f"steps: {name}", "steps: unexpected-name", 1), "missing step fragments"),
                    "duplicate": (f"{block}\n{block}", "duplicate step fragment"),
                    "empty": (f"<!-- steps: {name} -->\n<!-- /steps -->", "empty step fragment"),
                    "unclosed": (block.removesuffix("<!-- /steps -->"), "missing closing steps marker"),
                }
                for mutation, (replacement, error) in mutations.items():
                    with self.subTest(role=role, fragment=name, mutation=mutation):
                        doc.write_text(original[:match.start()] + replacement + original[match.end():], encoding="utf-8")
                        with mock.patch.object(events, "read_actions", side_effect=lambda role: original_reader(role, root)):
                            with self.assertRaisesRegex(ValueError, error):
                                self.watcher(role)
                        self.assertEqual(self.state.read_bytes(), previous)
            doc.write_text(original + "\n<!-- steps: unused -->\nUnused.\n<!-- /steps -->\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unused step fragments.*unused"):
                original_reader(events.ROLES[role], root)

    def test_lead_follows_only_trusted_review_summaries_as_verdicts(self):
        watcher = self.started("lead", [issue(9, pull=True)])
        self.github.updated = [issue(9, pull=True)]
        submissions = (
            (1, "角色：审核\n结论：需修改", ACCOUNT),
            (2, "角色：审核 \n 结论：通过 ", ACCOUNT),
            (3, "\n角色：审核\n结论：需修改", ACCOUNT),
            (4, "角色：审核\n等待补充证据", ACCOUNT),
            (5, "角色：审核\n结论：通过", "outside"),
            (6, "", ACCOUNT),
            (7, "角色：实现\n结论：需修改", ACCOUNT),
            (8, "结论：通过", ACCOUNT),
        )
        self.github.reviews["9"] = [{"id": number, "body": body, "user": {"login": login},
                                      "submitted_at": "2026-12-25T08:00:50Z", "html_url": f"u{number}"}
                                     for number, body, login in submissions]
        notices = watcher.poll()
        self.assertEqual([notice.action for notice in notices],
                         ["review-changes", "review-passed", "comment", "comment", "external-comment", "comment", "comment"])
        out = StringIO()
        events.write_notices(out, notices, watcher.actions, "watch-next")
        blocks = event_blocks(out.getvalue(), keep_url=True)
        self.assertIn("`status:changes`", next(block for key, block in blocks.items() if key.endswith("u1")))
        self.assertIn("gh pr ready N", next(block for key, block in blocks.items() if key.endswith("u2")))
        self.assertIn(watcher.actions["external-comment"], next(block for key, block in blocks.items() if key.endswith("u5")))

    def test_all_action_routes_match_document_fragments_in_order(self):
        for role in ("implementer", "lead"):
            with self.subTest(role=role):
                self.assertEqual(events.read_actions(events.ROLES[role]), expected_steps(role))

    def test_pending_prefers_the_leads_monitor(self):
        watcher = self.started("lead")
        out = StringIO()
        previous = self.state.read_bytes()
        events.pending(events.ROLES["lead"], REPO, self.github, out)
        self.assertEqual(self.state.read_bytes(), previous)
        guidance = out.getvalue()
        self.assertLess(guidance.index("lead watch"), guidance.index("lead wait"))
        self.assertIn("lead watch --codex", guidance)
        self.assertEqual(guidance.strip(), watcher.actions["wait-next"])

    def test_external_pr_cannot_claim_an_implementers_signature(self):
        watcher = self.started("implementer")
        pr = issue(11, ["status:changes"], pull=True, body="Role: implementer\nCloses #7", login="outside")
        self.github.updated = [pr]
        self.github.open_issues = [pr]
        self.assertNotIn("#11", watch_once(watcher))
        out = StringIO()
        events.pending(events.ROLES["implementer"], REPO, self.github, out)
        self.assertNotIn("#11", out.getvalue())
        self.assertIn("implementer wait", out.getvalue())

    def test_wait_prints_claim_and_review_follow_up_steps(self):
        watcher = self.started("implementer", [issue(7), issue(9, ["status:review"], pull=True)])
        self.github.updated = [issue(7, ["status:ready"]), issue(9, ["status:changes"], pull=True)]
        out = StringIO()
        self.assertEqual(events.wait(watcher, 60, out=out), 0)
        claim, changes = out.getvalue().split("#9 pull request labeled status:changes")
        self.assertIn("status:in-progress", claim)
        self.assertIn("revert(", claim)
        self.assertIn("`gh issue view N`", claim)
        self.assertIn("`status:changes`", claim)
        self.assertIn("status:review", changes)
        self.assertIn("reviewThreads(first:100)", changes)
        self.assertIn("comments/ID/replies", changes)
        self.assertIn("--log-failed", changes)
        self.assertIn("docs/collaboration/README.md", changes)
        self.assertIn("implementer wait", changes)

    def test_watch_writes_a_complete_event_once(self):
        watcher = self.started("lead", [issue(9, pull=True)])
        self.github.updated = [issue(9, ["status:review"], pull=True)]
        out = mock.Mock(wraps=StringIO())
        events.watch(watcher, 60, out=out, polls=1)
        self.assertEqual(out.write.call_count, 1)
        self.assertIn("gh pr ready N --undo", out.write.call_args.args[0])
        head, steps = out.write.call_args.args[0].split("\n", 1)
        self.assertIn("status:review", head)
        expected = expected_steps("lead")
        self.assertEqual(steps, f"{expected['review']}\n{expected['watch-next']}\n")

    def test_only_the_lead_sees_an_external_accounts_comment(self):
        self.github.comments = [comment(1, 7, "角色：主管\n\n外部评论。", login="outside")]
        for role in ("implementer", "lead"):
            with self.subTest(role=role):
                watcher = self.started(role, [issue(7)])
                out = StringIO()
                events.watch(watcher, 60, out=out, polls=1)
                if role == "implementer":
                    self.assertNotIn("#7 comment", out.getvalue())
                else:
                    self.assertIn("outside", out.getvalue())
                    self.assertIn(expected_steps(role)["external-comment"], out.getvalue())

    def test_pending_lists_only_comments_after_the_implementers_last_activity(self):
        self.github.open_issues = [issue(7, ["status:in-progress"]), issue(9, ["status:review"], pull=True)]
        self.github.item_comments["7"] = [
            comment(1, 7, "角色：主管\n旧问题", created_at="2026-12-25T08:00:00Z"),
            comment(2, 7, "角色：实现\n已领取", created_at="2026-12-25T08:01:00Z"),
            comment(3, 7, "角色：主管\n新问题", created_at="2026-12-25T08:02:00Z"),
        ]
        self.github.item_comments["9"] = [
            comment(4, 9, "角色：主管\n旧意见", created_at="2026-12-25T08:03:00Z"),
            comment(5, 9, "角色：实现\n已回复意见", created_at="2026-12-25T08:04:00Z"),
            comment(6, 9, "角色：主管\n新意见", created_at="2026-12-25T08:05:00Z"),
        ]
        self.github.commits["9"] = [{"commit": {"committer": {"date": "2026-12-25T08:06:00Z"}},
                                     "committer": {"login": ACCOUNT}}]
        out = StringIO()
        events.pending(events.ROLES["implementer"], REPO, self.github, out)
        self.assertIn("新问题", out.getvalue())
        self.assertIn("新意见", out.getvalue())
        self.assertNotIn("旧问题", out.getvalue())
        self.assertNotIn("旧意见", out.getvalue())
        self.assertFalse(any("/commits" in path for path in self.github.requests))
        self.assertFalse(self.state.exists())

    def test_pending_shows_new_discussion_on_only_the_claimed_blocked_issue(self):
        self.github.open_issues = [issue(7, ["status:blocked"]), issue(8, ["status:blocked"]), issue(11)]
        self.github.item_comments["7"] = [
            comment(1, 7, "角色：实现\n承担该任务。", created_at="2026-12-25T08:00:00Z"),
            comment(2, 7, "角色：主管\n原任务的新要求。", created_at="2026-12-25T08:05:00Z"),
        ]
        self.github.item_comments["8"] = [comment(3, 8, "角色：主管\n未认领事项。", created_at="2026-12-25T08:06:00Z")]
        self.github.item_comments["11"] = [
            comment(4, 11, "角色：实现\n此前的回复。", created_at="2026-12-25T08:00:00Z"),
            comment(5, 11, "角色：主管\n没有在做的事项。", created_at="2026-12-25T08:06:00Z"),
        ]
        out = StringIO()
        events.pending(events.ROLES["implementer"], REPO, self.github, out)
        self.assertIn("原任务的新要求", out.getvalue())
        self.assertNotIn("未认领事项", out.getvalue())
        self.assertNotIn("没有在做的事项", out.getvalue())

    def test_pending_uses_an_inline_reply_as_the_cutoff_and_checks_authors(self):
        self.github.open_issues = [issue(9, ["status:review"], pull=True)]
        self.github.item_comments["9"] = [
            comment(1, 9, "角色：主管\n已经回复", created_at="2026-12-25T08:03:00Z"),
            comment(2, 9, "角色：主管\n外部账号", login="outside", created_at="2026-12-25T08:06:00Z"),
        ]
        self.github.item_review_comments["9"] = [
            comment(3, 9, "角色：实现\n已处理", "pull_request_url", created_at="2026-12-25T08:04:00Z"),
            comment(4, 9, "还有一处", "pull_request_url", review=5, created_at="2026-12-25T08:06:00Z"),
        ]
        self.github.reviews["9"] = [{"id": 5, "body": "角色：审核\n结论：需修改", "user": {"login": ACCOUNT},
                                     "submitted_at": "2026-12-25T08:06:00Z", "html_url": "r5"}]
        self.github.commits["9"] = [{"commit": {"committer": {"date": "2026-12-25T08:08:00Z"}},
                                     "committer": {"login": "outside"}}]
        out = StringIO()
        events.pending(events.ROLES["implementer"], REPO, self.github, out)
        self.assertNotIn("已经回复", out.getvalue())
        self.assertNotIn("外部账号", out.getvalue())
        self.assertIn("review comment [角色：审核] 还有一处", out.getvalue())
        self.assertIn("review [角色：审核] 结论：需修改", out.getvalue())
        pending_step = events.read_step_fragments(events.ROOT / "docs/collaboration/implementer.md")["pending-comment"]
        self.assertIn(pending_step, out.getvalue())

        self.github.item_review_comments["9"].append(
            comment(6, 9, "角色：实现\n已再次回复", "pull_request_url", created_at="2026-12-25T08:07:00Z"))
        out = StringIO()
        events.pending(events.ROLES["implementer"], REPO, self.github, out)
        self.assertNotIn(pending_step, out.getvalue())
        self.assertIn("implementer wait", out.getvalue())

    def test_pending_dates_inline_comments_when_their_draft_review_was_submitted(self):
        self.github.open_issues = [issue(9, pull=True)]
        self.github.item_comments["9"] = [
            comment(1, 9, "角色：实现\n处理中。", created_at="2026-12-25T08:04:00Z"),
        ]
        self.github.item_review_comments["9"] = [
            comment(2, 9, "新提交的意见。", "pull_request_url", review=5, created_at="2026-12-25T08:02:00Z"),
            comment(3, 9, "新建的回复。", "pull_request_url", review=6, created_at="2026-12-25T08:05:00Z"),
            comment(4, 9, "已经答过的意见。", "pull_request_url", review=6, created_at="2026-12-25T08:02:00Z"),
        ]
        self.github.reviews["9"] = [
            {"id": 5, "body": "", "user": {"login": ACCOUNT}, "submitted_at": "2026-12-25T08:06:00Z", "html_url": "r5"},
            {"id": 6, "body": "", "user": {"login": ACCOUNT}, "submitted_at": "2026-12-25T08:03:00Z", "html_url": "r6"},
        ]
        out = StringIO()
        events.pending(events.ROLES["implementer"], REPO, self.github, out)
        self.assertIn("新提交的意见", out.getvalue())
        self.assertIn("新建的回复", out.getvalue())
        self.assertNotIn("已经答过的意见", out.getvalue())
        self.assertNotIn(" r5", out.getvalue())
        self.assertNotIn(" r6", out.getvalue())



class CodexDeliveryTest(Events):
    def test_delivery_failure_keeps_the_position_and_retries_the_same_batch(self):
        watcher = self.started("implementer", [issue(7), issue(9, pull=True)])
        previous = self.state.read_bytes()
        self.github.updated = [issue(7, ["status:ready"], title="UNTRUSTED TITLE"),
                               issue(9, ["status:approved"], pull=True)]
        self.github.comments = [comment(1, 7, "角色：主管\nUNTRUSTED BODY")]
        delivered = []

        def send(notices, state, previous_digest):
            self.assertEqual(self.state.read_bytes(), previous)
            delivered.append(events.codex_message(watcher.role, notices, watcher.actions))
            if len(delivered) == 1:
                raise RuntimeError("queue unavailable")

        with self.assertRaisesRegex(RuntimeError, "queue unavailable"):
            watcher.poll(before_save=send)
        self.assertEqual(self.state.read_bytes(), previous)
        watcher.poll(before_save=send)
        self.assertNotEqual(self.state.read_bytes(), previous)
        message, retry = delivered
        self.assertEqual(message, retry)
        self.assertIn(f"#7 issue labeled status:ready https://github.com/{REPO}/issues/7", message)
        self.assertIn(f"#7 comment https://github.com/{REPO}/issues/7#issuecomment-1", message)
        self.assertNotIn("UNTRUSTED", message)
        self.assertNotIn("#9", message)
        self.assertTrue(message.rstrip().endswith(watcher.actions["codex-next"]))
        self.assertEqual(watcher.poll(), [])

    def test_filtered_events_advance_the_cursor_for_both_roles(self):
        for role in ("implementer", "lead"):
            with self.subTest(role=role):
                watcher = self.started(role, [issue(7), issue(9, pull=True)])
                self.github.updated = [issue(7, ["status:changes"]), issue(9, ["status:approved"], pull=True)]
                self.github.comments = [comment(2, 7, "角色：审核\nreviewer issue comment")]
                self.github.review_comments = [comment(3, 9, "inline without signature", "pull_request_url", review=4)]
                self.github.reviews = {
                    "9": [dict(comment(4, 9, "角色：审核\n结论：需修改"), submitted_at=self.clock.time)]
                }
                if role == "lead":
                    self.github.updated = [issue(7, ["status:in-progress"]), issue(9, ["status:review"]),
                                           issue(11, pull=True, created_at=self.clock.time)]
                    self.github.comments = self.github.review_comments = []
                    self.github.reviews = {}
                before = self.state.read_bytes()
                send = mock.Mock()
                delivery = events.CodexDelivery(watcher, send, lambda _: False)
                delivery.poll()
                send.assert_not_called()
                self.assertNotEqual(self.state.read_bytes(), before)
                self.assertFalse(delivery.pending.exists())
                self.assertEqual(watcher.poll(), [])

    def test_the_lead_only_gets_a_link_to_an_external_comment(self):
        watcher = self.started("lead", [issue(7)])
        self.github.comments = [comment(1, 7, "UNTRUSTED COMMENT", login="external-account")]
        send = mock.Mock()
        delivery = events.CodexDelivery(watcher, send, lambda _: False)
        delivery.poll()
        expected = expected_steps("lead")
        send.assert_called_once_with(f"#7 external-comment https://github.com/{REPO}/issues/7#issuecomment-1\n"
                                     f"{expected['external-comment']}\n\n{expected['codex-next']}")

    def test_restart_after_cursor_save_does_not_requeue_the_old_batch(self):
        watcher = self.started("implementer", [issue(7)])
        self.github.updated = [issue(7, ["status:ready"])]
        send = mock.Mock()
        delivery = events.CodexDelivery(watcher, send, lambda _: False)
        watcher.poll(before_save=delivery.stage)  # Interrupt just after saving the position.
        self.assertTrue(delivery.pending.exists())
        delivery.poll()
        self.assertEqual(send.call_count, 1)
        self.assertFalse(delivery.pending.exists())

    def test_codex_reports_a_poll_outage_once_and_retries_failed_warning_delivery(self):
        watcher = self.started("lead")
        failed_polls = []
        attempted_warnings = []

        def offline(_):
            failed_polls.append(len(failed_polls) + 1)
            raise RuntimeError("DETAIL THAT MUST STAY IN THE LOG")

        def send(message):
            attempted_warnings.append((len(failed_polls), message))
            if len(attempted_warnings) == 1:
                raise events.DeliveryError("queue offline")

        def stopping(timeout):
            return timeout and len(failed_polls) == 8

        watcher.api = offline
        log = StringIO()
        log_path = self.state.with_name("lead.json.codex.log")
        events.watch_codex(watcher, 60, send, stopping, log_path, err=log)
        self.assertEqual([poll for poll, _ in attempted_warnings], [5, 6])
        warning = (f"watch: 5 polls in a row failed; the listener will keep retrying.\n"
                   f"Log: {log_path}\n\n{expected_steps('lead')['codex-next']}")
        self.assertTrue(all(message == warning for _, message in attempted_warnings))
        self.assertIn("DETAIL THAT MUST STAY IN THE LOG", log.getvalue())

    def test_codex_flag_checks_leave_the_position_untouched(self):
        self.started("implementer")
        previous = self.state.read_bytes()
        argv = [sys.executable, str(events.ROOT / "tools/collaboration_events.py"), "implementer"]
        argv_end = ["--repo", REPO, "--state", str(self.state), "--timeout", "0"]
        for mode, thread, expected in (
            (["watch", "--codex"], "", "implementer wait"),
            (["watch"], "test-thread", "implementer watch --codex"),
            (["wait", "--codex"], "test-thread", "--codex is only valid with watch"),
            (["pending", "--codex"], "test-thread", "--codex is only valid with watch"),
        ):
            with self.subTest(mode=mode):
                result = subprocess.run(argv + mode + argv_end,
                                        env=dict(os.environ, CODEX_THREAD_ID=thread),
                                        capture_output=True, text=True, timeout=4)
                self.assertEqual(result.returncode, events.FAILED)
                self.assertIn(expected, result.stderr)
                self.assertEqual(self.state.read_bytes(), previous)

class CodexProcessTest(Events):
    """Exercise the public CLI, real detachment and OS cursor locks, with local gh and Codex stubs."""

    def setUp(self):
        super().setUp()
        self.directory = self.state.parent.parent
        self.bin = self.directory / "bin"
        self.bin.mkdir()
        self.fixture = self.directory / "github.json"
        self.publish()
        self.queues = self.directory / "queues.jsonl"
        self.attempts = self.directory / "attempts.jsonl"
        self.reject = self.directory / "reject"
        self.stub("gh", '''
if os.environ.get("CCX_TEST_GH_FAILURE"):
    sys.exit(1)
data = json.loads(Path("GITHUB").read_text())
request = sys.argv[-1]
if request == "user":
    payload = {"login": "shared-account"}
elif "issues?state=" in request:
    payload = data["issues"]
elif "issues/comments?" in request:
    payload = data["comments"]
else:
    payload = []
print(json.dumps([payload]))
'''.replace('"GITHUB"', repr(str(self.fixture))))
        self.stub("codex", '''
if sys.argv[1:] == ["queue", "--help"]:
    if os.environ.get("CCX_TEST_QUEUE_UNAVAILABLE"):
        sys.exit(2)
    print("queue --thread <THREAD> --message <TEXT>")
    sys.exit()
assert sys.argv[1:3] == ["queue", "--thread"] and sys.argv[4] == "--message"
entry = json.dumps({"thread": sys.argv[3], "message": sys.argv[5]}) + "\\n"
with Path("ATTEMPTS").open("a") as f:
    f.write(entry)
if Path("REJECT").exists():
    print("queue rejected the message", sys.argv[3], sys.argv[5], file=sys.stderr)
    sys.exit(1)
if release := os.environ.get("CCX_TEST_QUEUE_RELEASE"):
    import time
    for _ in range(200):
        if Path(release).exists():
            break
        time.sleep(0.05)
    else:
        sys.exit(9)
with Path("QUEUES").open("a") as f:
    f.write(entry)
'''.replace('"ATTEMPTS"', repr(str(self.attempts))).replace('"QUEUES"', repr(str(self.queues)))
           .replace('"REJECT"', repr(str(self.reject))))
        self.env = dict(os.environ, PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}")
        self.env.pop("CODEX_THREAD_ID", None)
        self.script = events.ROOT / "tools" / "collaboration_events.py"

    def stub(self, name, body):
        file = self.bin / name
        file.write_text(f"#!{sys.executable}\nimport json, os, sys\nfrom pathlib import Path\n" + body)
        file.chmod(0o700)

    def background_command(self, *command, script=None):
        return [sys.executable, "-B", str(script or self.script), "implementer", "run", "--codex", "--", *command]

    def assert_completion(self, record, name, result, action):
        self.assertEqual(record["thread"], "background-thread")
        message = record["message"]
        self.assertRegex(message, re.escape(f"后台命令 `{name}` 已结束，退出状态 {result}，耗时 ")
                         + r"[0-9]+\.[0-9] 秒。")
        self.assertTrue(message.endswith(expected_steps("implementer")[action]))
        for private in (str(self.directory), "argv-secret", "env-secret", "background-thread", "child output"):
            self.assertNotIn(private, message)

    def test_background_command_notifies_for_each_exit_path(self):
        self.stub("gate", """
import signal
assert sys.argv[2:] == ["--", "argv-secret"]
assert os.environ["CCX_SECRET"] == "env-secret"
os.write(1, b"child output\\n")
os.write(2, b"child error\\n")
if sys.argv[1] == "signal":
    os.kill(os.getpid(), signal.SIGTERM)
sys.exit(int(sys.argv[1]))
""")
        denied = self.bin / "denied"
        denied.write_text("not executable")
        env = dict(self.env, CODEX_THREAD_ID="background-thread", CCX_SECRET="env-secret", CCX_TEST_GH_FAILURE="1")
        cases = (
            ("gate", ["0"], 0, "0", "background-success"),
            ("gate", ["19"], 19, "19", "background-failure"),
            ("gate", ["75"], 75, "75", "background-failure"),
            ("missing", [], 127, "127", "background-failure"),
            ("denied", [], 126, "126", "background-failure"),
            ("gate", ["signal"], 143, "143 (SIGTERM)", "background-failure"),
        )
        for name, args, status, result_text, action in cases:
            with self.subTest(name=name, args=args):
                self.attempts.unlink(missing_ok=True)
                self.queues.unlink(missing_ok=True)
                result = subprocess.run(self.background_command(str(self.bin / name), *args, "--", "argv-secret"),
                                        cwd=self.directory, env=env, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, status, result.stderr)
                if name == "gate":
                    self.assertEqual(result.stdout, b"child output\n")
                    self.assertEqual(result.stderr, b"child error\n")
                else:
                    self.assertEqual(result.stdout, b"")
                    self.assertIn(f"cannot start {name}".encode(), result.stderr)
                attempts = self.records(self.attempts)
                self.assertEqual(len(attempts), 1)
                self.assertEqual(self.records(self.queues), attempts)
                self.assert_completion(attempts[0], name, result_text, action)

    def test_background_command_keeps_status_when_delivery_fails(self):
        self.reject.touch()
        command = self.background_command(sys.executable, "-c", "import sys; sys.exit(19)")
        result = subprocess.run(command, env=dict(self.env, CODEX_THREAD_ID="background-thread"),
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 19, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "collaboration events: could not notify Codex: codex queue exited with status 1\n")
        self.assertEqual(self.records(self.queues), [])
        attempts = self.records(self.attempts)
        self.assertEqual(len(attempts), 1)
        self.assert_completion(attempts[0], Path(sys.executable).name, "19", "background-failure")

    def test_background_command_warns_before_start_when_delivery_is_unavailable(self):
        empty_path = self.directory / "empty"
        empty_path.mkdir()
        command = self.background_command(sys.executable, "-c",
                                          "import sys; print('started', file=sys.stderr); sys.exit(19)")
        cases = ((self.env, "CODEX_THREAD_ID is missing"),
                 (dict(self.env, PATH=str(empty_path), CODEX_THREAD_ID="background-thread"),
                  "codex was not found on PATH"))
        for env, reason in cases:
            with self.subTest(reason=reason):
                result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 19, result.stderr)
                self.assertEqual(result.stderr, f"collaboration events: cannot notify Codex: {reason}\nstarted\n")
                self.assertEqual(self.records(self.attempts), [])

    def test_background_command_validates_steps_before_start(self):
        script = self.directory / "tools" / self.script.name
        script.parent.mkdir()
        shutil.copyfile(self.script, script)
        document = self.directory / "docs" / "collaboration" / "implementer.md"
        document.parent.mkdir(parents=True)
        original = (events.ROOT / "docs" / "collaboration" / "implementer.md").read_text()
        invalid = original.replace("<!-- steps: background-failure -->", "<!-- steps: missing -->")
        document.write_text(original)
        self.stub("gate", """
document = Path(sys.argv[1])
document.write_text(document.read_text().replace("<!-- steps: background-failure -->", "<!-- steps: missing -->"))
print("started")
sys.exit(19)
""")
        command = self.background_command(str(self.bin / "gate"), str(document), script=script)
        env = dict(self.env, CODEX_THREAD_ID="background-thread")

        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 19, result.stderr)
        self.assertEqual(result.stdout, "started\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(document.read_text(), invalid)
        attempts = self.records(self.attempts)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.records(self.queues), attempts)
        self.assert_completion(attempts[0], "gate", "19", "background-failure")

        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertRegex(result.stderr, "missing step fragments.*background-failure")
        self.assertEqual(self.records(self.attempts), attempts)

    def test_background_command_keeps_status_when_interrupted_during_delivery(self):
        release = self.directory / "release"
        env = dict(self.env, CODEX_THREAD_ID="background-thread", CCX_TEST_QUEUE_RELEASE=str(release))
        command = self.background_command(sys.executable, "-c", "raise SystemExit(19)")
        with subprocess.Popen(command, env=env, start_new_session=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                attempts = self.until(lambda: self.records(self.attempts), "codex queue did not start")
                self.assertEqual(len(attempts), 1)
                os.killpg(process.pid, signal.SIGINT)
                os.killpg(process.pid, signal.SIGTERM)
            finally:
                release.touch()
            stdout, stderr = process.communicate(timeout=15)
        self.assertEqual((stdout, stderr), (b"", b""))
        self.assertEqual(process.returncode, 19)
        self.assertEqual(self.records(self.attempts), attempts)
        self.assertEqual(self.records(self.queues), attempts)
        self.assert_completion(attempts[0], Path(sys.executable).name, "19", "background-failure")

    def test_background_command_preserves_ignored_sighup(self):
        self.stub("gate", """
import signal, time
assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
Path("ready").touch()
for _ in range(200):
    if Path("release").exists():
        sys.exit(0)
    time.sleep(0.05)
sys.exit(9)
""")
        env = dict(self.env, CODEX_THREAD_ID="background-thread")
        command = ["nohup", *self.background_command(str(self.bin / "gate"))]
        with subprocess.Popen(command, cwd=self.directory, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                self.until((self.directory / "ready").exists, "background command did not start")
                os.kill(process.pid, signal.SIGHUP)
            finally:
                (self.directory / "release").touch()
            stdout, stderr = process.communicate(timeout=15)
        self.assertEqual((stdout, stderr), (b"", b""))
        self.assertEqual(process.returncode, 0)
        attempts = self.records(self.attempts)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.records(self.queues), attempts)
        self.assert_completion(attempts[0], "gate", "0", "background-success")

    def test_background_command_kills_a_group_that_ignores_termination(self):
        self.stub("gate", """
import signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path("starting").write_text(str(os.getpid()))
Path("starting").replace("ready")
time.sleep(30)
""")
        env = dict(self.env, CODEX_THREAD_ID="background-thread")
        ready = self.directory / "ready"
        with subprocess.Popen(self.background_command(str(self.bin / "gate")), cwd=self.directory,
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                self.until(ready.exists, "background command did not start")
                pid = int(ready.read_text())
                self.addCleanup(self.stop_listener, pid, signal.SIGKILL)
                started = time.monotonic()
                process.terminate()
                stdout, stderr = process.communicate(timeout=17)
                self.assertGreaterEqual(time.monotonic() - started, 10)
                self.assertEqual((stdout, stderr), (b"", b""))
                self.assertEqual(process.returncode, 137)
                self.assertFalse(self.pid_alive(pid))
            finally:
                if process.poll() is None:
                    process.kill()
        attempts = self.records(self.attempts)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.records(self.queues), attempts)
        self.assert_completion(attempts[0], "gate", "137 (SIGKILL)", "background-failure")

    def test_background_command_interrupt_stops_the_process_group(self):
        self.stub("gate", """
import signal, subprocess
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
def terminate(signum, _frame):
    child.wait()
    raise SystemExit(128 + signum)
signal.signal(signal.SIGTERM, terminate)
with Path("starting").open("w") as output:
    json.dump([os.getpid(), child.pid], output)
Path("starting").replace("ready")
import time
time.sleep(20)
""")
        env = dict(self.env, CODEX_THREAD_ID="background-thread")
        ready = self.directory / "ready"
        command = self.background_command(str(self.bin / "gate"))
        inject_eperm = """
import errno, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
import collaboration_events
killpg = os.killpg
def with_race(pid, sig):
    if not Path("injected-eperm").exists():
        Path("injected-eperm").touch()
        raise PermissionError(errno.EPERM, "process group contains only zombies")
    killpg(pid, sig)
os.killpg = with_race
sys.exit(collaboration_events.main())
"""
        command = [*command[:2], "-c", inject_eperm, str(self.script.parent), *command[3:]]
        with subprocess.Popen(command, cwd=self.directory, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                self.until(ready.exists, "background command did not start")
                pids = json.loads(ready.read_text())
                for pid in pids:
                    self.addCleanup(self.stop_listener, pid, signal.SIGKILL)
                process.terminate()
                stdout, stderr = process.communicate(timeout=10)
                self.assertEqual((stdout, stderr), (b"", b""))
                self.assertEqual(process.returncode, 143)
                self.assertFalse(any(self.pid_alive(pid) for pid in pids))
            finally:
                if process.poll() is None:
                    process.kill()
        attempts = self.records(self.attempts)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.records(self.queues), attempts)
        self.assert_completion(attempts[0], "gate", "143", "background-failure")
        self.assertTrue((self.directory / "injected-eperm").exists())

    def publish(self, issues=(), comments=()):
        temporary = self.fixture.with_suffix(".tmp")
        temporary.write_text(json.dumps({"issues": issues, "comments": comments}))
        temporary.replace(self.fixture)

    def records(self, file):
        if not file.exists():
            return []
        data = file.read_text()
        # An observer may open the append-only log just before the writer flushes its final entry.
        return [json.loads(line) for line in data.splitlines(keepends=True) if line.endswith("\n")]

    def until(self, condition, message):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if result := condition():
                return result
            time.sleep(0.025)
        self.fail(message)

    def command(self, role, mode, state=None, script=None):
        return [sys.executable, "-B", str(script or self.script), role, *mode, "--repo", REPO,
                "--state", str(state or self.state), "--interval", "1"]

    def run_cli(self, mode, role="implementer", state=None, script=None, thread=None, **overrides):
        env = dict(self.env, **overrides)
        if thread:
            env["CODEX_THREAD_ID"] = thread
        return subprocess.run(self.command(role, mode, state, script), env=env,
                              capture_output=True, text=True, timeout=20)

    @contextmanager
    def foreground(self, mode, state):
        command = self.command("implementer", [mode], state) + ["--interval", "60"]
        with subprocess.Popen(command, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                self.until(state.exists, "foreground listener did not initialize")
                yield process
            finally:
                if process.poll() is None:
                    process.terminate()
                process.communicate(timeout=10)

    def prime(self, state=None, role="implementer"):
        result = self.run_cli(["wait", "--timeout", "0"], state=state, role=role)
        self.assertEqual(result.returncode, events.TIMED_OUT, result.stderr)

    def start_listener(self, thread, state=None, script=None, role="implementer", options=(), **overrides):
        result = self.run_cli(["watch", "--codex", *options], role=role, thread=thread, state=state,
                              script=script, **overrides)
        self.assertEqual(result.returncode, 0, result.stderr)
        line = re.fullmatch(r"Codex listener PID ([0-9]+); log (.+)\n", result.stdout)
        self.assertIsNotNone(line, result.stdout)
        pid = int(line[1])
        self.addCleanup(self.stop_listener, pid)
        self.assertEqual(os.getpgid(pid), pid)
        self.assertTrue(Path(line[2]).is_file())
        return pid

    def pid_alive(self, pid):
        result = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
        return result.returncode == 0 and not result.stdout.lstrip().startswith("Z")

    def stop_listener(self, pid, sig=signal.SIGTERM):
        if self.pid_alive(pid):
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                return
            self.until(lambda: not self.pid_alive(pid), f"listener {pid} did not stop")

    def test_queue_failure_retries_one_batched_message(self):
        self.prime()
        before = self.state.read_bytes()
        self.reject.touch()
        self.publish([issue(7, ["status:ready"], title="UNTRUSTED TITLE")],
                     [comment(11, 7, "角色：主管\nUNTRUSTED BODY")])
        self.start_listener("thread-a")
        first = self.until(lambda: self.records(self.attempts), "no queue attempt")[0]
        self.assertEqual(self.state.read_bytes(), before)
        self.assertEqual(self.records(self.queues), [])
        # This label is gone by the retry. A replacement must still deliver the saved batch.
        self.publish()
        retry_pid = self.start_listener("thread-b")
        self.assertTrue(self.pid_alive(retry_pid))
        self.reject.unlink()
        self.until(lambda: self.records(self.queues), "queue was not retried")
        self.until(lambda: self.state.read_bytes() != before, "delivery did not advance the cursor")
        steps = expected_steps("implementer")
        self.assertEqual(first["message"],
                         f"#7 issue labeled status:ready https://github.com/{REPO}/issues/7\n{steps['ready']}\n\n"
                         f"#7 comment https://github.com/{REPO}/issues/7#issuecomment-11\n{steps['comment']}\n\n"
                         f"{steps['codex-next']}")
        self.assertEqual(self.records(self.queues), [dict(first, thread="thread-b")])

    def test_handover_after_idle_or_sigkill_preserves_other_positions(self):
        # Include paths with the same stem: their temporary cursor files must also differ.
        other = self.state.with_suffix(".other")
        old = self.start_listener("old")
        independent = self.start_listener("independent", state=other)
        self.until(lambda: self.state.exists() and other.exists(), "positions not initialized")
        replacement = self.start_listener("replacement")
        self.until(lambda: not self.pid_alive(old), "replaced listener did not exit")
        self.publish([issue(7, ["status:ready"])])
        self.until(lambda: len(self.records(self.queues)) >= 2, "both positions did not receive the new event")
        self.assertCountEqual([item["thread"] for item in self.records(self.queues)], ["replacement", "independent"])
        self.until(lambda: json.loads(self.state.read_bytes())["items"].get("7"), "cursor did not advance")
        self.stop_listener(replacement, signal.SIGKILL)
        final = self.start_listener("after-kill")
        self.publish([issue(7, ["status:ready"]), issue(8, ["status:ready"])])
        self.until(lambda: len(self.records(self.queues)) >= 4, "delivery after SIGKILL did not reach both listeners")
        after = self.records(self.queues)[2:]
        self.assertCountEqual([item["thread"] for item in after], ["after-kill", "independent"])
        self.assertTrue(all(item["message"].startswith("#8 ") for item in after))
        self.assertTrue(self.pid_alive(independent) and self.pid_alive(final))

    def test_foreground_conflicts_and_pending_does_not_take_the_lock(self):
        self.prime()
        previous = self.state.read_bytes()
        pid = self.start_listener("owning-thread", CCX_TEST_GH_FAILURE="1")
        for mode in ("wait", "watch"):
            with self.subTest(mode=mode):
                rejected = self.run_cli([mode])
                self.assertEqual(rejected.returncode, events.FAILED, rejected.stdout)
                self.assertIn("Codex session owning-thread", rejected.stderr)
                self.assertIn(f"PID {pid}", rejected.stderr)
                self.assertEqual(self.state.read_bytes(), previous)
        inside_codex = self.run_cli(["watch"], thread="other-thread")
        self.assertEqual(inside_codex.returncode, events.FAILED)
        self.assertIn("Codex session owning-thread", inside_codex.stderr)
        self.assertIn("implementer watch --codex", inside_codex.stderr)
        self.assertEqual(self.run_cli(["pending"]).returncode, 0)
        self.assertEqual(self.state.read_bytes(), previous)
        self.stop_listener(pid)
        for mode in ("wait", "watch"):
            with self.subTest(foreground=mode):
                state = self.directory / mode / "foreground.json"
                with self.foreground(mode, state) as owner:
                    before = state.read_bytes()
                    rejected = self.run_cli(["watch", "--codex"], state=state, thread="next")
                    self.assertEqual(rejected.returncode, events.FAILED, rejected.stdout)
                    self.assertIn("stop the running implementer wait or watch", rejected.stderr)
                    self.assertIn(f"PID {owner.pid}", rejected.stderr)
                    self.assertEqual(state.read_bytes(), before)

    def test_running_listener_follows_the_codex_shim_after_upgrade(self):
        self.prime()
        before = self.state.read_bytes()
        shim = self.bin / "codex"
        old_codex = self.directory / "codex-1"
        new_codex = self.directory / "codex-2"
        shim.replace(old_codex)
        shutil.copy2(old_codex, new_codex)
        shim.symlink_to(old_codex)
        self.start_listener("upgrading")
        updated_shim = self.bin / "codex-next"
        updated_shim.symlink_to(new_codex)
        updated_shim.replace(shim)
        old_codex.unlink()
        self.publish([issue(7, ["status:ready"])])
        self.until(lambda: self.records(self.queues), "the upgraded CLI did not deliver the event")
        self.until(lambda: self.state.read_bytes() != before, "the upgraded CLI did not advance the position")
        self.assertEqual([item["thread"] for item in self.records(self.queues)], ["upgrading"])

    def test_replaced_or_removed_control_pipe_stops_the_old_listener(self):
        for operation in ("remove", "replace"):
            with self.subTest(operation=operation):
                state = self.directory / operation / "role.json"
                self.prime(state)
                old = self.start_listener(operation, state=state)
                fifo = events.runtime_path(state) / "stop"
                if operation == "remove":
                    shutil.rmtree(state.parent)
                else:
                    new_fifo = fifo.with_name("replacement")
                    os.mkfifo(new_fifo)
                    new_fifo.replace(fifo)
                self.until(lambda: not self.pid_alive(old), "orphan listener stayed alive")
                if operation == "remove":
                    self.assertFalse(state.parent.exists())

    def test_failed_replacement_reports_that_no_listener_is_left(self):
        self.prime()
        previous = self.state.read_bytes()
        old = self.start_listener("old", CCX_TEST_GH_FAILURE="1")
        log = self.state.with_name(self.state.name + ".codex.log")
        log.rename(log.with_suffix(".saved"))
        log.mkdir()  # Fail the replacement after it has acquired the released position.
        result = self.run_cli(["watch", "--codex"], thread="replacement")
        self.assertEqual(result.returncode, events.FAILED, result.stdout)
        self.assertIn("no listener is running", result.stderr)
        self.assertIn("implementer watch --codex", result.stderr)
        self.assertIn("implementer wait", result.stderr)
        self.until(lambda: not self.pid_alive(old), "old listener did not exit")
        self.assertEqual(self.state.read_bytes(), previous)
        self.prime()

    def test_two_foreground_listeners_cannot_share_a_position(self):
        for mode in ("wait", "watch"):
            with self.subTest(mode=mode):
                state = self.directory / mode / "foreground.json"
                with self.foreground(mode, state) as owner:
                    previous = state.read_bytes()
                    for contender in ("wait", "watch"):
                        rejected = self.run_cli([contender, "--timeout", "0"], state=state)
                        self.assertEqual(rejected.returncode, events.FAILED, rejected.stdout)
                        self.assertIn("another implementer wait or watch", rejected.stderr)
                        self.assertIn(f"PID {owner.pid}", rejected.stderr)
                        self.assertEqual(state.read_bytes(), previous)

    def test_foreground_listener_releases_the_position_after_sigterm_or_sigkill(self):
        for mode, sig in (("wait", signal.SIGTERM), ("watch", signal.SIGKILL)):
            with self.subTest(mode=mode, sig=sig):
                state = self.directory / mode / "foreground.json"
                with self.foreground(mode, state) as owner:
                    owner.send_signal(sig)
                    self.assertEqual(owner.wait(timeout=10), -sig)
                self.prime(state)

    def test_missing_queue_support_leaves_cursor_unchanged(self):
        self.prime()
        previous = self.state.read_bytes()
        for overrides in ({"PATH": ""}, {"CCX_TEST_QUEUE_UNAVAILABLE": "1"}):
            with self.subTest(overrides=overrides):
                result = self.run_cli(["watch", "--codex"], thread="no-queue", **overrides)
                self.assertEqual(result.returncode, events.FAILED)
                self.assertIn("codex queue is unavailable", result.stderr)
                self.assertIn("implementer wait", result.stderr)
                self.assertEqual(self.state.read_bytes(), previous)

    def test_lead_codex_worker_uses_the_prompt_snapshot_and_the_idle_flag(self):
        self.prime(role="lead")
        self.start_listener("lead", role="lead", options=("--idle", "1"))
        prompt = events.ROOT / events.IDLE_PROMPTS
        copied = events.runtime_path(self.state) / events.IDLE_PROMPTS
        self.assertEqual(copied.read_bytes(), prompt.read_bytes())
        messages = self.until(lambda: self.records(self.queues), "lead worker did not send an idle prompt")
        self.assertEqual(messages[0]["thread"], "lead")
        message = messages[0]["message"]
        (title, _), text = events.read_idle_prompts(prompt)[0]
        self.assertIn(f"\n\n{title}\n\n{text}\n", message)
        self.assertIn(expected_steps("lead")["idle"], message)
        self.assertTrue(message.endswith(expected_steps("lead")["codex-next"]))

    def test_source_worktree_can_be_removed_and_lead_watch_keeps_running(self):
        repo = self.directory / "repo"
        worktree = self.directory / "worktree"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        git = ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false"]
        subprocess.run(git + ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                              "commit", "--allow-empty", "-qm", "Fixture"], check=True)
        subprocess.run(git + ["worktree", "add", "-q", "--detach", str(worktree), "HEAD"], check=True)
        for relative in ("tools/collaboration_events.py", "docs/collaboration/implementer.md"):
            target = worktree / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(events.ROOT / relative, target)
        self.prime()
        pid = self.start_listener("detached", script=worktree / "tools" / "collaboration_events.py")
        subprocess.run(git + ["worktree", "remove", "--force", str(worktree)], check=True)
        self.assertFalse(worktree.exists())
        lead = self.state.with_name("lead.json")
        self.prime(lead, "lead")
        output = self.directory / "lead.out"
        with output.open("w") as out, subprocess.Popen(self.command("lead", ["watch"], lead),
                                                        env=self.env, stdout=out, stderr=subprocess.PIPE) as monitor:
            try:
                self.publish([issue(7, ["status:ready"]), issue(8, ["status:in-progress"])])
                messages = self.until(lambda: self.records(self.queues), "deleted worktree stopped delivery")
                self.assertEqual([item["thread"] for item in messages], ["detached"])
                self.assertIn("#7 issue labeled status:ready", messages[0]["message"])
                self.until(lambda: "#8 issue labeled status:in-progress" in output.read_text(),
                           "lead watch stopped reporting events")
                self.assertTrue(self.pid_alive(pid))
            finally:
                monitor.terminate()
                monitor.communicate(timeout=10)


def event_blocks(output, keep_url=False):
    blocks = {}
    key = None
    for line in output.splitlines():
        if line.startswith("#"):
            key = line if keep_url else line.split(":", 1)[0].split(" [", 1)[0]
            blocks[key] = ""
        elif key:
            blocks[key] += line + "\n"
    return blocks


if __name__ == "__main__":
    unittest.main()
