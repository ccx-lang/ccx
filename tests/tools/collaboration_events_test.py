#!/usr/bin/env python3
"""Checks that tools/collaboration_events.py reports to each role the label changes that other roles
make, the pull requests opened, merged or closed, and the comments and reviews that the role did not
sign; that the implementer follows only its own pull requests; that it keeps its position between
runs; and that `wait`, `watch` and `pending` behave as docs/collaboration/README.md describes."""

from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import collaboration_events as events


REPO = "owner/repo"
STATUS = ("status:ready", "status:in-progress", "status:blocked", "status:review", "status:changes", "status:approved")
# The labels that the table of docs/collaboration/README.md lists for each role, written out here so
# that a change to the tool's own table cannot also change what the test expects.
DOCUMENTED = {"implementer": ("status:ready", "status:changes", "status:approved", "status:blocked"),
              "lead": ("status:in-progress", "status:review", "status:blocked")}
PULL_LABELS = ("status:review", "status:changes", "status:approved")


def issue(number, labels=(), state="open", pull=False, merged_at=None, created_at="2026-12-01T00:00:00Z",
          closed_at=None, title="Task", body=None):
    """An issue signed by the lead, or a pull request signed by the implementer unless `body` says otherwise."""
    if body is None:
        body = "Role: implementer\n\nCloses #7" if pull else "角色：主管\n\n任务"
    entry = {"number": number, "title": title, "html_url": f"https://github.com/{REPO}/issues/{number}",
             "labels": [{"name": name} for name in labels], "state": state, "created_at": created_at,
             "closed_at": closed_at, "body": body}
    if pull:
        entry["pull_request"] = {"merged_at": merged_at}
    return entry


def comment(identifier, number, body, url_kind="issue_url", review=None):
    entry = {"id": identifier, "body": body, url_kind: f"https://api.github.com/repos/{REPO}/issues/{number}",
             "html_url": f"https://github.com/{REPO}/issues/{number}#issuecomment-{identifier}"}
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
        self.items = {}
        self.requests = []

    def __call__(self, path):
        self.requests.append(path)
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
        self.assertEqual(watcher.poll(), [])
        self.clock.time = "2026-12-25T08:01:00Z"
        return watcher

    def since_of(self, request):
        return request.split("since=")[1].split("&")[0]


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
                    expected = [f"#5 {noun} labeled {label}: Task https://github.com/{REPO}/issues/5"]
                    self.assertEqual(watcher.poll(), expected if label in heard else [])

    def test_a_removed_label_is_not_an_event(self):
        watcher = self.started("implementer", [issue(7, ["status:changes"], pull=True)])
        self.github.updated = [issue(7, [], pull=True)]
        self.assertEqual(watcher.poll(), [])


class StateChangeTest(Events):
    def test_both_roles_hear_a_merge_and_a_close(self):
        for role in ("implementer", "lead"):
            with self.subTest(role=role):
                watcher = self.started(role, [issue(9, pull=True), issue(10)])
                self.github.updated = [
                    issue(9, state="closed", pull=True, merged_at="2026-12-25T08:00:30Z", closed_at="2026-12-25T08:00:30Z"),
                    issue(10, state="closed", closed_at="2026-12-25T08:00:40Z")]
                self.assertEqual(watcher.poll(), [f"#9 pull request merged: Task https://github.com/{REPO}/issues/9",
                                                  f"#10 issue closed: Task https://github.com/{REPO}/issues/10"])

    def test_a_merge_seen_again_in_the_overlap_is_reported_once(self):
        # The next poll asks from before the merge, so GitHub returns the merged pull request again;
        # a second report would make the implementer clean up and claim twice.
        for role in ("implementer", "lead"):
            with self.subTest(role=role):
                watcher = self.started(role, [issue(9, pull=True)])
                self.github.updated = [issue(9, state="closed", pull=True, merged_at="2026-12-25T08:00:50Z",
                                             closed_at="2026-12-25T08:00:50Z")]
                self.assertEqual(len(watcher.poll()), 1)
                self.clock.time = "2026-12-25T08:01:30Z"
                self.assertEqual(watcher.poll(), [])

    def test_a_close_after_reopening_is_reported_again(self):
        watcher = self.started("lead", [issue(10)])
        self.github.updated = [issue(10, state="closed", closed_at="2026-12-25T08:00:40Z")]
        self.assertEqual(len(watcher.poll()), 1)
        self.clock.time = "2026-12-25T08:02:00Z"
        self.github.updated = [issue(10)]
        self.assertEqual(watcher.poll(), [])
        self.clock.time = "2026-12-25T08:03:00Z"
        self.github.updated = [issue(10, state="closed", closed_at="2026-12-25T08:02:30Z")]
        self.assertEqual(watcher.poll(), [f"#10 issue closed: Task https://github.com/{REPO}/issues/10"])

    def test_only_the_lead_hears_a_new_pull_request(self):
        for role, expected in (("lead", [f"#11 pull request opened: Task https://github.com/{REPO}/issues/11"]),
                               ("implementer", [])):
            with self.subTest(role=role):
                watcher = self.started(role)
                self.github.updated = [issue(11, pull=True, created_at="2026-12-25T08:00:20Z")]
                self.assertEqual(watcher.poll(), expected)

    def test_a_role_does_not_hear_the_pull_requests_it_opened(self):
        # The lead's own pull requests are signed `Role: lead`; the implementer's reach the lead.
        watcher = self.started("lead")
        self.github.updated = [issue(14, pull=True, created_at="2026-12-25T08:00:20Z", body="Role: lead\n\nWhy"),
                               issue(15, pull=True, created_at="2026-12-25T08:00:30Z")]
        self.assertEqual(watcher.poll(), [f"#15 pull request opened: Task https://github.com/{REPO}/issues/15"])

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
                    {"id": 4, "body": "角色：审核\n结论：需修改", "submitted_at": "2026-12-25T08:00:50Z", "html_url": "r4"}]
                if role == "lead":
                    expected[0].append("#20 review [角色：审核] 结论：需修改 r4")
                self.assertEqual(watcher.poll(), expected[0])
                self.github.comments = []
                self.clock.time = "2026-12-25T08:02:00Z"
                self.github.updated = [lead_pull(**merged)]
                self.assertEqual(watcher.poll(), expected[1])

    def test_an_item_unknown_to_the_baseline_reports_only_recent_changes(self):
        # A comment on a long-closed issue updates it without closing or labeling it again; a new
        # issue that already carries a label reports that label.
        watcher = self.started("implementer")
        self.github.updated = [issue(3, ["status:ready"], state="closed", closed_at="2026-11-01T00:00:00Z"),
                               issue(12, ["status:ready"], created_at="2026-12-25T08:00:10Z")]
        self.assertEqual(watcher.poll(),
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
                reported = watcher.poll()
                self.assertEqual([line.split(" ", 2)[2].rsplit(" ", 1)[0] for line in reported], expected[role])
                self.assertTrue(all(line.startswith("#7 comment ") for line in reported))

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
                self.github.reviews["20"] = [{"id": 6, "body": "角色：审核\n结论：需修改", "submitted_at": "x",
                                              "html_url": "r6"}]
                self.assertEqual([line.split()[0] for line in watcher.poll()], expected)

    def test_the_position_keeps_the_newest_reported_ids(self):
        # The overlap returns the latest comments again, so the ids kept must be the newest ones.
        original = events.SEEN
        events.SEEN = 2
        self.addCleanup(setattr, events, "SEEN", original)
        watcher = self.started("lead")
        self.github.comments = [comment(n, 7, f"角色：实现\n\n第 {n} 条。") for n in (1, 2, 3)]
        self.assertEqual(len(watcher.poll()), 3)
        self.github.comments = [comment(n, 7, f"角色：实现\n\n第 {n} 条。") for n in (2, 3, 4)]
        self.assertEqual([line.split()[4] for line in watcher.poll()], ["4"])

    def test_a_comment_seen_in_an_overlapping_window_is_reported_once(self):
        # Each poll asks a little before the previous one ended, so the same comment comes back.
        watcher = self.started("lead")
        self.github.comments = [comment(1, 7, "角色：实现\n\n有个问题。")]
        self.assertEqual(len(watcher.poll()), 1)
        self.assertEqual(watcher.poll(), [])

    def test_review_comments_and_reviews_are_reported(self):
        watcher = self.started("implementer", [issue(9, ["status:review"], pull=True)])
        self.github.updated = [issue(9, ["status:review"], pull=True)]
        self.github.review_comments = [comment(5, 9, "角色：审核\n\n这里漏了诊断。", "pull_request_url")]
        self.github.reviews["9"] = [
            {"id": 1, "body": "角色：审核\n结论：需修改", "submitted_at": "2026-12-25T08:00:50Z", "html_url": "u1"},
            {"id": 2, "body": "", "submitted_at": "2026-12-25T08:00:55Z", "html_url": "u2"},
            {"id": 3, "body": "角色：审核\n结论：通过", "submitted_at": "2026-12-20T00:00:00Z", "html_url": "u3"}]
        self.assertEqual(watcher.poll(), [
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
                    {"id": 1, "body": "角色：审核\n结论：需修改", "submitted_at": "2026-12-20T00:00:00Z", "html_url": "u1"},
                    {"id": 2, "body": "", "submitted_at": "2026-12-20T00:00:00Z", "html_url": "u2"},
                    {"id": 3, "body": "角色：主管\n裁决", "submitted_at": "2026-12-20T00:00:00Z", "html_url": "u3"}]
                reported = [line.split(" ", 3)[3].rsplit(" ", 1)[0] for line in watcher.poll()]
                self.assertEqual(reported, ["[角色：审核] 必须修改：漏了诊断。", "[unsigned] 这里再看看。"] + others)


class PositionTest(Events):
    def test_the_first_run_reports_nothing_and_later_runs_resume(self):
        self.started("implementer", [issue(7, ["status:review"], pull=True)])
        self.assertTrue(self.state.exists())
        # Events between two runs reach the next run, which reads the position from the file.
        self.github.updated = [issue(7, ["status:changes"], pull=True)]
        self.assertEqual(len(self.watcher("implementer").poll()), 1)
        self.assertEqual(self.watcher("implementer").poll(), [])

    def test_each_poll_asks_from_the_previous_start_less_the_overlap(self):
        # The first poll asks from the baseline, not from before it, so that what happened before
        # the first run is not reported; later polls overlap the previous one by a minute.
        watcher = self.started("lead")
        self.clock.time = "2026-12-25T08:03:00Z"
        first = len(self.github.requests)
        watcher.poll()
        self.assertEqual(self.since_of(self.github.requests[first]), "2026-12-25T08:00:00Z")
        self.clock.time = "2026-12-25T08:06:00Z"
        second = len(self.github.requests)
        watcher.poll()
        self.assertEqual(self.since_of(self.github.requests[second]), "2026-12-25T08:02:00Z")

    def test_a_failed_poll_keeps_the_previous_position(self):
        watcher = self.started("implementer", [issue(7, ["status:review"], pull=True)])
        self.clock.time = "2026-12-25T08:03:00Z"
        self.github.updated = [issue(7, ["status:changes"], pull=True)]
        self.github.comments = None  # Iterating None raises inside the poll.
        with self.assertRaises(TypeError):
            watcher.poll()
        self.github.comments = []
        self.clock.time = "2026-12-25T08:04:00Z"
        retry = len(self.github.requests)
        self.assertEqual(len(self.watcher("implementer").poll()), 1)
        # The retry still asks from the position before the failure, or GitHub would leave out what
        # changed in between.
        self.assertEqual(self.since_of(self.github.requests[retry]), "2026-12-25T08:00:00Z")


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
        self.assertEqual(out, f"#9 pull request labeled status:changes: Task https://github.com/{REPO}/issues/9\n")

    def polls(self):
        return sum(request.startswith(f"repos/{REPO}/issues?state=all") for request in self.github.requests)

    def test_wait_gives_up_at_its_timeout(self):
        # With a 60-second interval, a 120-second timeout polls at 0, 60 and 120 seconds.
        self.started("implementer")
        before = self.polls()
        status, out, _ = self.run_wait("implementer", [lambda: None] * 3, timeout=120)
        self.assertEqual((status, out, self.polls() - before), (events.TIMED_OUT, "", 3))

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
        self.assertEqual([line.split(":")[0] for line in out.getvalue().splitlines()],
                         ["#9 pull request status", "#7 issue status", "#8 issue status", "#12 issue status"])
        out = StringIO()
        events.pending(events.ROLES["lead"], REPO, self.github, out)
        self.assertEqual([line.split(" ")[0] for line in out.getvalue().splitlines()], ["#10", "#11", "#12", "#15"])
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
