#!/usr/bin/env python3
"""Checks that tools/collaboration_events.py reports to each role the label changes that other roles
make, the pull requests opened, merged or closed, and the comments and reviews that the role did not
sign; that it keeps its position between runs; and that `wait` and `pending` behave as documented."""

from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import collaboration_events as events


REPO = "owner/repo"


def issue(number, labels=(), state="open", pull=False, merged_at=None, created_at="2026-12-01T00:00:00Z",
          closed_at=None, title="Task", body=""):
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
        raise AssertionError(f"unexpected request {path}")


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
        """Return a watcher whose baseline knows `open_issues` and whose next poll starts at 08:01."""
        self.github.open_issues = list(open_issues)
        watcher = self.watcher(role)
        self.assertEqual(watcher.poll(), [])
        self.clock.time = "2026-12-25T08:01:00Z"
        return watcher


class LabelTest(Events):
    def test_each_role_hears_the_labels_that_other_roles_set(self):
        # A watcher that reported every label, or the role's own labels, fails one of the two roles.
        for role, heard, own in (("implementer", "status:ready", "status:in-progress"),
                                 ("lead", "status:in-progress", "status:ready")):
            with self.subTest(role=role):
                self.state.unlink(missing_ok=True)
                watcher = self.started(role, [issue(7)])
                self.github.updated = [issue(7, [heard])]
                self.assertEqual(watcher.poll(),
                                 [f"#7 issue labeled {heard}: Task https://github.com/{REPO}/issues/7"])
                self.github.updated = [issue(7, [heard, own])]
                self.assertEqual(watcher.poll(), [])

    def test_a_removed_label_is_not_an_event(self):
        watcher = self.started("implementer", [issue(7, ["status:changes"], pull=True)])
        self.github.updated = [issue(7, [], pull=True)]
        self.assertEqual(watcher.poll(), [])

    def test_a_pull_request_needing_changes_reaches_the_implementer(self):
        watcher = self.started("implementer", [issue(9, ["status:review"], pull=True)])
        self.github.updated = [issue(9, ["status:changes"], pull=True)]
        self.assertEqual(watcher.poll(),
                         [f"#9 pull request labeled status:changes: Task https://github.com/{REPO}/issues/9"])


class StateChangeTest(Events):
    def test_both_roles_hear_a_merge_and_a_close(self):
        for role in ("implementer", "lead"):
            with self.subTest(role=role):
                self.state.unlink(missing_ok=True)
                watcher = self.started(role, [issue(9, pull=True), issue(10)])
                self.github.updated = [
                    issue(9, state="closed", pull=True, merged_at="2026-12-25T08:00:30Z", closed_at="2026-12-25T08:00:30Z"),
                    issue(10, state="closed", closed_at="2026-12-25T08:00:40Z")]
                self.assertEqual(watcher.poll(), [f"#9 pull request merged: Task https://github.com/{REPO}/issues/9",
                                                  f"#10 issue closed: Task https://github.com/{REPO}/issues/10"])

    def test_only_the_lead_hears_a_new_pull_request(self):
        for role, expected in (("lead", [f"#11 pull request opened: Task https://github.com/{REPO}/issues/11"]),
                               ("implementer", [])):
            with self.subTest(role=role):
                self.state.unlink(missing_ok=True)
                watcher = self.started(role)
                self.github.updated = [issue(11, pull=True, created_at="2026-12-25T08:00:20Z")]
                self.assertEqual(watcher.poll(), expected)

    def test_a_role_does_not_hear_the_pull_requests_it_opened(self):
        # The lead's own pull requests are signed `Role: lead`; the implementer's reach the lead.
        watcher = self.started("lead")
        self.github.updated = [issue(14, pull=True, created_at="2026-12-25T08:00:20Z", body="Role: lead\n\nWhy"),
                               issue(15, pull=True, created_at="2026-12-25T08:00:30Z", body="Role: implementer\n\nCloses #7")]
        self.assertEqual(watcher.poll(), [f"#15 pull request opened: Task https://github.com/{REPO}/issues/15"])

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
                self.state.unlink(missing_ok=True)
                watcher = self.started(role)
                self.github.comments = [comment(index, 7, body) for index, body in enumerate(bodies)]
                reported = watcher.poll()
                self.assertEqual([line.split(" ", 2)[2].rsplit(" ", 1)[0] for line in reported], expected[role])
                self.assertTrue(all(line.startswith("#7 comment ") for line in reported))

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
        for role, expected in (("implementer", ["[角色：审核] 必须修改：漏了诊断。", "[unsigned] 这里再看看。"]),
                               ("lead", ["[角色：审核] 必须修改：漏了诊断。", "[unsigned] 这里再看看。"])):
            with self.subTest(role=role):
                self.state.unlink(missing_ok=True)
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
                others = ["[角色：主管] 可以合并。"] if role == "implementer" else ["[角色：实现] 已在 abc123 修正。"]
                self.assertEqual(reported, expected + others)


class PositionTest(Events):
    def test_the_first_run_reports_nothing_and_later_runs_resume(self):
        watcher = self.started("implementer", [issue(7, ["status:review"], pull=True)])
        self.assertTrue(self.state.exists())
        # Events between two runs reach the next run, which reads the position from the file.
        self.github.updated = [issue(7, ["status:changes"], pull=True)]
        self.assertEqual(len(self.watcher("implementer").poll()), 1)
        self.assertEqual(self.watcher("implementer").poll(), [])

    def test_a_failed_poll_keeps_the_previous_position(self):
        watcher = self.started("implementer", [issue(7, ["status:review"], pull=True)])
        self.github.updated = [issue(7, ["status:changes"], pull=True)]
        self.github.comments = None  # Iterating None raises inside the poll.
        with self.assertRaises(TypeError):
            watcher.poll()
        self.github.comments = []
        retry = len(self.github.requests)
        self.assertEqual(len(self.watcher("implementer").poll()), 1)
        # The retry still asks from the position before the failure, or GitHub would leave out what
        # changed in between.
        self.assertIn("since=2026-12-25T07:59:00Z", self.github.requests[retry])

    def test_the_since_parameter_overlaps_the_previous_poll(self):
        watcher = self.started("lead")
        watcher.poll()
        self.assertIn("since=2026-12-25T07:59:00Z", self.github.requests[-1])


class CommandTest(Events):
    def run_wait(self, role, polls, timeout=None):
        """Run `wait` with a sleep that applies the next table edit, returning status and output."""
        out, err = StringIO(), StringIO()
        edits = iter(polls)

        def sleep(_):
            self.clock.time = f"2026-12-25T08:{len(self.github.requests):02d}:00Z"
            next(edits)()

        status = events.wait(self.watcher(role), interval=60, timeout=timeout, sleep=sleep, out=out, err=err)
        return status, out.getvalue(), err.getvalue()

    def test_wait_polls_until_an_event_and_exits(self):
        self.started("implementer", [issue(9, ["status:review"], pull=True)])
        def later():
            self.github.updated = [issue(9, ["status:changes"], pull=True)]
        status, out, _ = self.run_wait("implementer", [lambda: None, later])
        self.assertEqual(status, 0)
        self.assertEqual(out, f"#9 pull request labeled status:changes: Task https://github.com/{REPO}/issues/9\n")

    def test_wait_gives_up_at_its_timeout(self):
        self.started("implementer")
        status, out, _ = self.run_wait("implementer", [lambda: None] * 3, timeout=120)
        self.assertEqual((status, out), (events.TIMED_OUT, ""))

    def test_wait_stops_after_repeated_failures(self):
        self.started("implementer")
        self.github.comments = None
        status, out, err = self.run_wait("implementer", [lambda: None] * events.FAILURES)
        self.assertEqual((status, out), (events.FAILED, ""))
        self.assertIn(f"{events.FAILURES} polls in a row failed", err)

    def test_watch_prints_events_and_reports_a_broken_connection_once(self):
        self.started("implementer", [issue(9, ["status:review"], pull=True)])
        self.github.updated = [issue(9, ["status:changes"], pull=True)]
        out, err = StringIO(), StringIO()
        events.watch(self.watcher("implementer"), 60, sleep=lambda _: None, out=out, err=err, polls=1)
        self.assertEqual(out.getvalue().count("labeled status:changes"), 1)
        # A listener that heard nothing could not tell a broken connection from a quiet repository.
        self.github.comments = None
        out = StringIO()
        events.watch(self.watcher("implementer"), 60, sleep=lambda _: None, out=out, err=err,
                     polls=events.FAILURES + 2)
        self.assertEqual(out.getvalue().count(f"{events.FAILURES} polls in a row failed"), 1)

    def test_pending_lists_what_waits_on_the_role(self):
        self.github.open_issues = [issue(7, ["status:ready"]), issue(8, ["status:in-progress"]),
                                   issue(9, ["status:changes"], pull=True), issue(10, ["status:review"], pull=True),
                                   issue(11, ["status:approved"], pull=True), issue(12, ["status:blocked"]),
                                   issue(13, ["status:ready"], pull=True)]
        out = StringIO()
        events.pending(events.ROLES["implementer"], REPO, self.github, out)
        self.assertEqual([line.split(":")[0] for line in out.getvalue().splitlines()],
                         ["#9 pull request status", "#7 issue status", "#8 issue status", "#12 issue status"])
        out = StringIO()
        events.pending(events.ROLES["lead"], REPO, self.github, out)
        self.assertEqual([line.split(" ")[0] for line in out.getvalue().splitlines()], ["#10", "#11", "#12"])
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
