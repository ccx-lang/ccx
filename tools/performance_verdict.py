#!/usr/bin/env python3
"""Statistics and verdicts of the performance gate.

Each ratio is log(candidate time / baseline time) for one interleaved pair. A case is measured in
several code layouts, and the verdict uses the spread of the per-layout means, so that a layout that
happens to suit one side cannot decide it. See tests/CI.md#本机性能门禁 for the rules.
"""

import math
from statistics import mean, stdev

LAYOUTS = 8
ROUNDS = 3
MIN_LAYOUTS = 6
MIN_LAYOUT_PAIRS = 2
MIN_IMPROVEMENT = 0.01
LAYOUT_SENSITIVE = 0.01
SIZE_O1_REDUCTION = 0.01
O2_COMPILE_SINGLE = 0.02
O2_COMPILE_CUMULATIVE = 0.05
COMPILE_ROUNDS = 12
STRICT_LEVELS = ("O0", "O1")
EXIT_CODES = {"faster": 0, "slower": 1, "failed": 1, "unreliable": 2, "neutral": 3, "compile_slower": 4,
              "size_o1": 10, "size_local": 11}
PASSING = frozenset({"faster", "size_o1", "size_local", "neutral"})

# Two-sided 95% quantiles of Student's t distribution for 1 to 30 degrees of freedom.
T_975 = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145,
         2.131, 2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048,
         2.045, 2.042)


def trimmed_mean(values):
    """Mean after dropping the lowest and the highest value when there are at least three."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    if len(ordered) >= 3:
        ordered = ordered[1:-1]
    return mean(ordered)


def interval(values):
    """Return (mean, low, high) of the 95% t interval of the mean."""
    if len(values) < 2:
        raise ValueError("an interval needs at least two values")
    if len(values) - 1 > len(T_975):
        raise ValueError("too many values for the t table")
    center = mean(values)
    half = T_975[len(values) - 2] * stdev(values) / math.sqrt(len(values))
    return center, center - half, center + half


def percent(value):
    return round((math.exp(value) - 1) * 100, 3)


def judge_case(layouts):
    """Judge one case from the valid log ratios of each layout."""
    means = [trimmed_mean(ratios) for ratios in layouts if len(ratios) >= MIN_LAYOUT_PAIRS]
    result = {"valid_layouts": len(means), "layout_percent": [percent(value) for value in means],
              "layout_sensitive": (any(value < math.log(1 - LAYOUT_SENSITIVE) for value in means) and
                                   any(value > math.log(1 + LAYOUT_SENSITIVE) for value in means)),
              "effect_percent": None, "low_percent": None, "high_percent": None, "reason": None}
    if len(means) < MIN_LAYOUTS:
        return result | {"status": "unreliable", "reason": "too few layouts"}
    center, low, high = interval(means)
    if low > 0:
        status = "slower"
    elif high < 0 and center <= math.log(1 - MIN_IMPROVEMENT):
        status = "faster"
    else:
        status = "neutral"
    return result | {"status": status, "effect_percent": percent(center), "low_percent": percent(low),
                     "high_percent": percent(high)}


def confirm(first, second):
    """Combine a case's first verdict with the verdict of its retest on new layouts."""
    if first["status"] not in ("slower", "faster"):
        return first
    if second["status"] == "unreliable":
        return second | {"status": "unreliable", "first": first}
    if second["status"] == first["status"]:
        return second | {"status": first["status"], "first": first}
    return second | {"status": "neutral", "first": first, "reason": "not confirmed"}


def judge_compile(level, product_faster, single, cumulative):
    """Judge compile time at one level from paired log ratios against the base and the frozen compiler."""
    single_interval, cumulative_interval = interval(single), interval(cumulative)
    if level in STRICT_LEVELS or not product_faster:
        rule = "strict"
        ok = single_interval[1] <= 0 and cumulative_interval[1] <= 0
    else:
        rule = "relaxed"
        ok = (single_interval[2] <= math.log(1 + O2_COMPILE_SINGLE) and
              cumulative_interval[2] <= math.log(1 + O2_COMPILE_CUMULATIVE))
    summary = lambda bounds: {"effect_percent": percent(bounds[0]), "low_percent": percent(bounds[1]),
                              "high_percent": percent(bounds[2])}
    return {"level": level, "ok": ok, "rule": rule, "single": summary(single_interval),
            "cumulative": summary(cumulative_interval)}


def size_status(base_bytes, candidate_bytes, compile_strict_ok):
    """Classify a size change of the compiler's own text, or None when it did not shrink."""
    if candidate_bytes >= base_bytes:
        return None
    if candidate_bytes * 100 <= base_bytes * round(100 * (1 - SIZE_O1_REDUCTION)) and compile_strict_ok:
        return "size_o1"
    return "size_local"


def overall(cases, history, control, compile, size, failed=False):
    """Combine the case, historical, control, compile time and size results into the gate verdict."""
    if failed:
        return "failed"
    measured = [*cases, *history]
    if any(item["status"] == "slower" for item in measured):
        return "slower"
    if not all(level["ok"] for level in compile):
        return "compile_slower"
    if control["status"] != "neutral" or any(item["status"] == "unreliable" for item in measured):
        return "unreliable"
    if any(item["status"] == "faster" for item in cases):
        return "faster"
    return size or "neutral"


def allowed_verdicts(branch):
    """Verdicts that let BRANCH push a code change; None when the branch needs no performance record."""
    if branch.startswith("release/"):
        return None
    if branch.startswith("size-opt-"):
        return frozenset()
    if branch.startswith("perf/"):
        return frozenset({"faster", "size_o1"})
    return PASSING
