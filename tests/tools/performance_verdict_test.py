#!/usr/bin/env python3
"""Check the performance verdicts with fixed log ratios: per-case layout statistics, outliers, confirmation,
compile time, size, the overall order and the branch policy."""

import math
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from performance_verdict import (EXIT_CODES, allowed_verdicts, confirm, confirm_compile, interval, judge_case,
                                 judge_compile,
                                 lone_outlier, overall, size_status, trimmed_interval, trimmed_mean)

L = math.log


def layouts(effects, spread=(-0.002, 0.0, 0.002)):
    """One list of log ratios per layout: the layout's effect plus a small spread between rounds."""
    return [[L(1 + effect) + delta for delta in spread] for effect in effects]


class StatisticsTest(unittest.TestCase):
    def test_trimmed_mean_drops_the_extremes(self):
        self.assertEqual(trimmed_mean([5.0, 1.0, 3.0]), 3.0)
        self.assertEqual(trimmed_mean([1.0, 3.0]), 2.0)
        self.assertEqual(trimmed_mean([9.0, 1.0, 2.0, 3.0]), 2.5)
        with self.assertRaises(ValueError):
            trimmed_mean([])

    def test_interval_uses_the_t_quantile(self):
        mean, low, high = interval([1.0, 2.0, 3.0])
        self.assertAlmostEqual(mean, 2.0)
        self.assertAlmostEqual(high - mean, 4.303 * 1.0 / math.sqrt(3), places=3)
        self.assertAlmostEqual(mean - low, high - mean)


    def test_trimmed_interval_is_yuens(self):
        # Eight values trim one from each end; the spread is the winsorized one, over n - 2g - 1 = 5 degrees.
        center, low, high = trimmed_interval([0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 100.0])
        self.assertAlmostEqual(center, 3.5)
        half = 2.571 * math.sqrt(30 / 7) / (.75 * math.sqrt(8))
        self.assertAlmostEqual(high - center, half, places=3)
        self.assertAlmostEqual(center - low, half, places=3)


class CaseTest(unittest.TestCase):
    def test_uniform_small_slowdown_is_slower(self):
        # PR #126 vm: every pair about 1.3% slower, which the 5% budget passed.
        v = judge_case(layouts([0.013 + j for j in (-.003, -.002, -.001, 0, 0, .001, .002, .003)]))
        self.assertEqual(v["status"], "slower")

    def test_sub_percent_noise_is_neutral(self):
        v = judge_case(layouts([-.003, .002, -.001, .003, 0, -.002, .001, .002]))
        self.assertEqual(v["status"], "neutral")

    def test_steady_point_eight_percent_gain_is_neutral(self):
        v = judge_case(layouts([-.008 + j for j in (-.001, 0, .001, 0, -.001, .001, 0, 0)]))
        self.assertEqual(v["status"], "neutral")
        self.assertLess(v["high_percent"], 0)

    def test_steady_gain_is_faster(self):
        v = judge_case(layouts([-.015 + j for j in (-.002, 0, .002, 0, -.001, .001, 0, 0)]))
        self.assertEqual(v["status"], "faster")
        self.assertAlmostEqual(v["effect_percent"], -1.5, delta=.05)

    def test_one_extreme_layout_cannot_hide_a_steady_slowdown(self):
        # A stress run of PR #126 vm: seven layouts about 1% slower, one 10% slower by its position.
        v = judge_case(layouts([.0095, .0117, .0097, .0104, .0095, .0109, .1057, .0095]))
        self.assertEqual(v["status"], "slower")
        self.assertAlmostEqual(v["effect_percent"], 1.0, delta=.1)

    def test_one_extreme_layout_cannot_hide_a_steady_gain(self):
        v = judge_case(layouts([-.015, -.016, -.014, -.015, -.017, -.013, .09, -.015]))
        self.assertEqual(v["status"], "faster")

    def test_one_lucky_layout_is_not_a_gain(self):
        # PR #126 rare_inner: one layout 3.4% faster, the others on both sides of zero.
        v = judge_case(layouts([-.034, .015, -.012, .011, -.015, .013, -.01, .012]))
        self.assertNotEqual(v["status"], "faster")
        self.assertTrue(v["layout_sensitive"])
        self.assertEqual(len(v["layout_percent"]), 8)

    def test_noisy_rounds_are_unreliable(self):
        # Rounds 3% apart inside each layout cannot tell a 1% slowdown from no change.
        v = judge_case(layouts([.02, -.01, .03, -.02, .01, 0, .025, -.015], spread=(-.03, 0, .03)))
        self.assertEqual((v["status"], v["reason"]), ("unreliable", "too noisy"))
        self.assertGreater(v["noise_percent"], 1)

    def test_layout_spread_with_steady_rounds_stays_neutral(self):
        # The layouts disagree by position, not by noise, so the case is judged on their mean.
        v = judge_case(layouts([-.015, .015, -.012, .012, -.015, .013, -.01, .012]))
        self.assertEqual(v["status"], "neutral")
        self.assertGreater(v["high_percent"] - v["low_percent"], 2)
        self.assertLess(v["noise_percent"], .2)

    def test_too_few_layouts_is_unreliable(self):
        v = judge_case(layouts([.0] * 5) + [[0.0]] * 3)
        self.assertEqual((v["status"], v["valid_layouts"]), ("unreliable", 5))
        self.assertEqual(v["reason"], "too few layouts")


class OutlierTest(unittest.TestCase):
    """A comparison judged too noisy has its pair measured again when that pair alone is more than 5% from
    its layout's median."""

    def test_pair_far_above_its_layout_median_is_an_outlier(self):
        groups = layouts([0] * 8)
        groups[3][2] = L(1.10)
        self.assertEqual(lone_outlier(groups), (3, 2))

    def test_pair_far_below_its_layout_median_is_an_outlier(self):
        groups = layouts([.004] * 8)
        groups[5][0] = L(.90)
        self.assertEqual(lone_outlier(groups), (5, 0))

    def test_pair_within_five_percent_is_kept(self):
        groups = layouts([0] * 8)
        groups[3][2] = L(1.045)
        groups[6][0] = L(.955)
        self.assertIsNone(lone_outlier(groups))

    def test_far_pairs_in_two_layouts_are_noise(self):
        groups = layouts([0] * 8)
        groups[3][2] = L(1.10)
        groups[4][1] = L(1.20)
        self.assertIsNone(lone_outlier(groups))

    def test_two_far_pairs_in_one_layout_are_noise(self):
        groups = layouts([0] * 8)
        groups[3] = [L(.85), 0.0, L(1.10)]
        self.assertIsNone(lone_outlier(groups))

    def test_far_pair_among_noisy_others_is_noise(self):
        # Rounds 1.5% apart leave a half-width of about 0.7% without the far pair, above the 0.5% that
        # quiet comparisons stay under, so the far pair is part of the noise.
        groups = layouts([0] * 8, spread=(-.015, 0.0, .015))
        groups[3][2] = L(1.10)
        self.assertIsNone(lone_outlier(groups))
        groups = layouts([0] * 8, spread=(-.005, 0.0, .005))
        groups[3][2] = L(1.10)
        self.assertEqual(lone_outlier(groups), (3, 2))

    def test_layout_with_fewer_than_three_pairs_has_no_outlier(self):
        groups = layouts([0] * 8)
        groups[2] = [0.0, L(1.20)]
        self.assertIsNone(lone_outlier(groups))

    def test_one_outlier_pair_makes_an_otherwise_quiet_case_too_noisy(self):
        groups = layouts([0] * 8)
        groups[3][2] = L(1.15)
        self.assertEqual(judge_case(groups)["reason"], "too noisy")
        del groups[3][2]
        self.assertEqual(judge_case(groups)["status"], "neutral")


class ConfirmTest(unittest.TestCase):
    def test_unconfirmed_change_is_neutral(self):
        first = {"status": "slower"}
        self.assertEqual(confirm(first, {"status": "neutral"})["status"], "neutral")
        self.assertEqual(confirm(first, {"status": "neutral"})["reason"], "not confirmed")
        self.assertEqual(confirm(first, {"status": "unreliable"})["status"], "unreliable")
        confirmed = confirm(first, {"status": "slower", "effect_percent": 1.2})
        self.assertEqual((confirmed["status"], confirmed["effect_percent"]), ("slower", 1.2))
        self.assertEqual(confirmed["first"], first)
        self.assertEqual(confirm({"status": "faster"}, {"status": "slower"})["status"], "neutral")

    def test_neutral_needs_no_confirmation(self):
        first = {"status": "neutral"}
        self.assertIs(confirm(first, {"status": "slower"}), first)

    def test_compile_slowdown_needs_confirmation(self):
        first = {"status": "slower", "ok": False}
        self.assertEqual(confirm_compile(first, {"status": "slower", "ok": False})["status"], "slower")
        unconfirmed = confirm_compile(first, {"status": "ok", "ok": True})
        self.assertEqual((unconfirmed["ok"], unconfirmed["reason"], unconfirmed["first"]), (True, "not confirmed", first))
        self.assertEqual(confirm_compile(first, {"status": "unreliable", "ok": False})["status"], "unreliable")
        passed = {"status": "ok", "ok": True}
        self.assertIs(confirm_compile(passed, {"status": "slower", "ok": False}), passed)

    def test_compile_speedup_needs_confirmation(self):
        first = {"status": "faster", "ok": True}
        confirmed = confirm_compile(first, {"status": "faster", "ok": True})
        self.assertEqual((confirmed["status"], confirmed["first"]), ("faster", first))
        for second in ({"status": "ok", "ok": True}, {"status": "slower", "ok": False}):
            unconfirmed = confirm_compile(first, second)
            self.assertEqual((unconfirmed["status"], unconfirmed["ok"], unconfirmed["reason"], unconfirmed["first"]),
                             ("ok", True, "not confirmed", first))
        self.assertEqual(confirm_compile(first, {"status": "unreliable", "ok": False})["status"], "unreliable")


class SizeTest(unittest.TestCase):
    def test_size_thresholds(self):
        self.assertEqual(size_status(1_319_752, 1_312_348, True), "size_local")  # PR #126: -0.56%
        self.assertEqual(size_status(1_000_000, 988_000, True), "size_o1")
        self.assertEqual(size_status(1_000_000, 990_000, True), "size_o1")
        self.assertEqual(size_status(1_000_000, 988_000, False), "size_local")
        self.assertIsNone(size_status(1_000_000, 1_000_000, True))
        self.assertIsNone(size_status(1_000_000, 1_004_000, True))


class CompileTest(unittest.TestCase):
    @staticmethod
    def pairs(change):
        return [L(1 + change) + delta for delta in (-.001, .001) * 6]

    def test_strict_levels_allow_no_slowdown(self):
        self.assertEqual(judge_compile("O1", True, self.pairs(.005), self.pairs(.005))["status"], "slower")
        self.assertEqual(judge_compile("O1", True, self.pairs(0), self.pairs(0))["status"], "ok")
        self.assertFalse(judge_compile("O1", True, self.pairs(.005), self.pairs(.005))["ok"])
        self.assertFalse(judge_compile("O0", False, self.pairs(.005), self.pairs(.005))["ok"])
        self.assertFalse(judge_compile("O1", False, self.pairs(0), self.pairs(.005))["ok"])
        self.assertTrue(judge_compile("O1", False, self.pairs(-.01), self.pairs(0))["ok"])
        self.assertEqual(judge_compile("O1", True, self.pairs(0), self.pairs(0))["rule"], "strict")

    def test_strict_compile_speedup_of_one_percent_is_faster(self):
        verdict = judge_compile("O1", False, self.pairs(-.015), self.pairs(-.015))
        self.assertEqual((verdict["status"], verdict["ok"]), ("faster", True))
        self.assertEqual(judge_compile("O0", True, self.pairs(-.015), self.pairs(0))["status"], "faster")

    def test_compile_speedup_below_one_percent_is_ok(self):
        self.assertEqual(judge_compile("O1", False, self.pairs(-.005), self.pairs(-.005))["status"], "ok")

    def test_compile_speedup_whose_interval_reaches_zero_is_ok(self):
        # Rounds 5% apart put the interval of a 1.2% gain at about [-2.9%, +0.5%], within the noise limit.
        spread = [L(1 - .012) + delta for delta in (-.025, .025) * 6]
        self.assertEqual(judge_compile("O1", False, spread, spread)["status"], "ok")

    def test_compile_speedup_needs_a_cumulative_change_that_is_not_slower(self):
        self.assertEqual(judge_compile("O1", False, self.pairs(-.015), self.pairs(.005))["status"], "slower")

    def test_relaxed_level_is_never_a_compile_speedup(self):
        self.assertEqual(judge_compile("O2", True, self.pairs(-.03), self.pairs(-.03))["status"], "ok")

    def test_noisy_compile_time_is_unreliable(self):
        noisy = [L(1.0) + delta for delta in (-.05, .05) * 6]
        verdict = judge_compile("O1", False, noisy, noisy)
        self.assertEqual((verdict["status"], verdict["ok"]), ("unreliable", False))

    def test_o2_allows_a_bounded_slowdown_for_a_gain(self):
        relaxed = judge_compile("O2", True, self.pairs(.015), self.pairs(.03))
        self.assertEqual((relaxed["ok"], relaxed["rule"]), (True, "relaxed"))
        self.assertFalse(judge_compile("O2", True, self.pairs(.025), self.pairs(.03))["ok"])
        self.assertFalse(judge_compile("O2", True, self.pairs(.015), self.pairs(.052))["ok"])
        self.assertFalse(judge_compile("O2", False, self.pairs(.005), self.pairs(.005))["ok"])
        self.assertTrue(judge_compile("O3", True, self.pairs(.015), self.pairs(.03))["ok"])


class OverallTest(unittest.TestCase):
    def test_order(self):
        c = lambda status: {"status": status}
        ok, bad = [{"ok": True, "status": "ok"}], [{"ok": False, "status": "slower"}]
        noisy = [{"ok": False, "status": "unreliable"}]
        # A flagged environment control voids the whole run, whatever the cases say.
        self.assertEqual(overall([c("slower")], [], c("faster"), ok, None), "unreliable")
        self.assertEqual(overall([c("neutral")], [], c("unreliable"), ok, None), "unreliable")
        self.assertEqual(overall([c("neutral")], [], c("neutral"), noisy, None), "unreliable")
        self.assertEqual(overall([c("slower")], [], c("neutral"), noisy, None), "slower")
        self.assertEqual(overall([c("slower"), c("faster")], [], c("neutral"), bad, None), "slower")
        self.assertEqual(overall([c("neutral")], [c("slower")], c("neutral"), ok, None), "slower")
        self.assertEqual(overall([c("faster")], [], c("neutral"), bad, None), "compile_slower")
        self.assertEqual(overall([c("faster")], [], c("faster"), ok, None), "unreliable")
        self.assertEqual(overall([c("faster"), c("unreliable")], [], c("neutral"), ok, None), "unreliable")
        self.assertEqual(overall([c("faster")], [c("unreliable")], c("neutral"), ok, None), "unreliable")
        self.assertEqual(overall([c("faster")], [], c("neutral"), ok, "size_local"), "faster")
        self.assertEqual(overall([c("neutral")], [], c("neutral"), ok, "size_o1"), "size_o1")
        self.assertEqual(overall([c("neutral")], [], c("neutral"), ok, "size_local"), "size_local")
        self.assertEqual(overall([c("neutral")], [], c("neutral"), ok, None), "neutral")
        self.assertEqual(overall([c("faster")], [], c("neutral"), ok, None, failed=True), "failed")

    def test_compile_speedup(self):
        c = lambda status: {"status": status}
        fast, bad = {"ok": True, "status": "faster"}, {"ok": False, "status": "slower"}
        ok, noisy = {"ok": True, "status": "ok"}, {"ok": False, "status": "unreliable"}
        self.assertEqual(overall([c("neutral")], [], c("neutral"), [fast, ok], None), "compile_faster")
        self.assertEqual(overall([c("neutral")], [], c("neutral"), [fast, ok], "size_o1"), "compile_faster")
        self.assertEqual(overall([c("faster")], [], c("neutral"), [fast, ok], None), "faster")
        self.assertEqual(overall([c("slower")], [], c("neutral"), [fast, ok], None), "slower")
        self.assertEqual(overall([c("neutral")], [c("slower")], c("neutral"), [fast, ok], None), "slower")
        self.assertEqual(overall([c("neutral")], [], c("neutral"), [fast, bad], None), "compile_slower")
        self.assertEqual(overall([c("neutral")], [], c("neutral"), [fast, noisy], None), "unreliable")
        self.assertEqual(overall([c("unreliable")], [], c("neutral"), [fast, ok], None), "unreliable")
        self.assertEqual(overall([c("neutral")], [], c("faster"), [fast, ok], None), "unreliable")
        self.assertEqual(EXIT_CODES["compile_faster"], 12)


class PolicyTest(unittest.TestCase):
    def test_branch_policy(self):
        self.assertEqual(allowed_verdicts("perf/x"), {"faster", "compile_faster", "size_o1"})
        self.assertEqual(allowed_verdicts("fix/x"), {"faster", "compile_faster", "size_o1", "size_local", "neutral"})
        self.assertEqual(allowed_verdicts("feat/x"), {"faster", "compile_faster", "size_o1", "size_local", "neutral"})
        self.assertEqual(allowed_verdicts("size-opt/cbz"), frozenset())
        self.assertIsNone(allowed_verdicts("release/v0.1.0"))


if __name__ == "__main__":
    unittest.main()
