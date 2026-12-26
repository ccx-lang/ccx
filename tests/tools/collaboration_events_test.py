#!/usr/bin/env python3
"""Checks that tools/collaboration_events.py reports to each role the label changes that other roles
make, the pull requests opened, merged or closed, and the comments and reviews that the role did not
sign; that the implementer follows only its own pull requests; that it keeps its position between
runs; and that `wait`, `watch` and `pending` behave as docs/collaboration/README.md describes."""

from io import StringIO
from pathlib import Path
import re
import subprocess
import sys
import tempfile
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
LABEL_STEPS = {
    "implementer": {"status:ready": "--add-label status:in-progress", "status:changes": "--add-label status:review",
                    "status:approved": "不需要处理", "status:blocked": "需要实现者处理"},
    "lead": {"status:in-progress": "不需要处理", "status:review": "gh pr ready N --undo",
             "status:blocked": "能裁决的写明裁决"},
}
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
                        self.assertIn(LABEL_STEPS[role][label], output)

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
                self.assertIn("不需要处理", output)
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
        for step in ("--add-label status:review", "--add-label status:in-progress", "git worktree list", "需要实现者处理"):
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
                blocks = event_blocks(output)
                self.assertIn("工作树", blocks["#7 issue closed"])
                for subject in ("#9 pull request merged", "#10 pull request closed"):
                    self.assertIn("工作树", blocks[subject])
                    self.assertIn("本地分支", blocks[subject])
                self.assertIn("回复", blocks["#7 comment"])
                if role == "lead":
                    self.assertIn("`status:review`", blocks["#12 pull request opened"])
                    self.assertIn("不需要处理", blocks["#12 pull request opened"])
                else:
                    self.assertNotIn("#12 pull request opened", blocks)
                self.assertIn(f"{role} watch", output)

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

    def test_composed_actions_follow_document_order_and_share_the_release_procedure(self):
        implementer = events.read_actions(events.ROLES["implementer"])
        self.assertLess(implementer["ready"].index("gh issue view N"), implementer["ready"].index("按 AGENTS.md 实现"))
        self.assertLess(implementer["changes"].index("gh pr view N --comments"),
                        implementer["changes"].index("implementer pending"))
        self.assertLess(implementer["changes"].index("implementer pending"),
                        implementer["changes"].index("/comments/ID/replies"))
        self.assertLess(implementer["changes"].index("/comments/ID/replies"),
                        implementer["changes"].index("--add-label status:review"))
        fragments = events.read_step_fragments(events.ROOT / "docs/collaboration/implementer.md")
        for action in ("ready", "in-progress"):
            self.assertIn(fragments["subtasks"], implementer[action])
            self.assertIn("gh pr create --draft", implementer[action])
            self.assertIn("--add-label status:review", implementer[action])
        lead = events.read_actions(events.ROLES["lead"])
        self.assertEqual(lead["review-passed"], lead["approved"])
        self.assertIn("--json headRefOid", lead["review-passed"])
        self.assertIn("status:blocked", lead["review-passed"])
        self.assertIn("--log-failed", implementer["changes"])
        self.assertIn("docs/collaboration/README.md", lead["review"])
        self.assertLess(lead["review-passed"].index("合并方式"), lead["review-passed"].index("gh run watch"))
        self.assertLess(lead["review-passed"].index("--event workflow_dispatch"), lead["review-passed"].index("gh run rerun"))
        self.assertIn("- [x]", lead["pull-ended"])

    def test_idle_watch_is_silent_and_pending_prefers_the_leads_monitor(self):
        watcher = self.started("lead")
        out = StringIO()
        events.watch(watcher, 60, out=out, sleep=lambda _: None, polls=3)
        self.assertEqual(out.getvalue(), "")
        events.pending(events.ROLES["lead"], REPO, self.github, out)
        guidance = out.getvalue()
        self.assertLess(guidance.index("lead watch"), guidance.index("lead wait"))
        self.assertIn("位置文件", guidance)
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
        self.assertIn("派", out.write.call_args.args[0])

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
                    self.assertIn("仅供参考", out.getvalue())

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
