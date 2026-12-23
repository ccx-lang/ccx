#!/usr/bin/env python3
"""Statistics and verdicts of the performance gate.

Each ratio is log(candidate time / baseline time) for one interleaved pair. A case is measured in
several code layouts, and the verdict uses the spread of the per-layout means, so that a layout that
happens to suit one side cannot decide it. The most extreme layouts are trimmed from that spread, so
that one layout far from the others cannot widen the interval enough to hide a steady change. See tests/CI.md#本机性能门禁 for the rules.
"""

import math
from statistics import mean, median, stdev

LAYOUTS = 8
ROUNDS = 3
MIN_LAYOUTS = 6
MIN_LAYOUT_PAIRS = 2
MIN_IMPROVEMENT = 0.01
# Above these half-widths a run cannot rule out a slowdown, so it is unreliable rather than neutral.
# Quiet runs on an M1 Max stay below 0.8% for cases and 1.3% for compile time.
MAX_NOISE = 0.01
MAX_COMPILE_NOISE = 0.02
LAYOUT_SENSITIVE = 0.01
# A comparison judged too noisy has a pair measured again, at most OUTLIER_PASSES times, when that pair
# alone is more than OUTLIER from its layout's median and the other pairs are quiet: their half-width is
# at most OUTLIER_QUIET. In the records up to 2026-12-22, the four comparisons judged too noisy each had
# one pair 10% to 14% away, and 0.16% to 0.42% without it; the median of the other comparisons is 0.22%.
# Noise spread over all pairs either puts several pairs that far away or leaves the others noisy too.
OUTLIER = 0.05
OUTLIER_QUIET = MAX_NOISE / 2
OUTLIER_PASSES = 2
# Share of the layouts dropped from each end before the interval across layouts.
LAYOUT_TRIM = 0.2
SIZE_O1_REDUCTION = 0.01
O2_COMPILE_SINGLE = 0.02
O2_COMPILE_CUMULATIVE = 0.05
COMPILE_ROUNDS = 12
STRICT_LEVELS = ("O0", "O1")
EXIT_CODES = {"faster": 0, "slower": 1, "failed": 1, "unreliable": 2, "neutral": 3, "compile_slower": 4,
              "size_o1": 10, "size_local": 11, "compile_faster": 12}
PASSING = frozenset({"faster", "compile_faster", "size_o1", "size_local", "neutral"})
# The verdicts that show a gain: a perf/ branch or a perf commit needs one of them.
GAINS = frozenset({"faster", "compile_faster", "size_o1"})
# Branches under this prefix keep size_local changes as local backups and are never pushed.
SIZE_BRANCHES = "size-opt/"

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


def trimmed_interval(values, trim=LAYOUT_TRIM):
    """Return (trimmed mean, low, high) of Yuen's 95% interval: drop floor(TRIM * n) values from each
    end, and take the spread from the values with those ends pulled in to the nearest kept value."""
    ordered = sorted(values)
    count = len(ordered)
    cut = int(trim * count)
    if cut == 0:
        return interval(ordered)
    kept = ordered[cut:count - cut]
    if len(kept) < 2:
        raise ValueError("a trimmed interval needs at least two kept values")
    winsorized = [kept[0]] * cut + kept + [kept[-1]] * cut
    center = mean(kept)
    half = T_975[len(kept) - 2] * stdev(winsorized) / (len(kept) / count * math.sqrt(count))
    return center, center - half, center + half


def percent(value):
    return round((math.exp(value) - 1) * 100, 3)


def noise_half_width(groups):
    """Half-width of the 95% interval that the spread between rounds inside each layout alone gives.

    Position moves whole layouts and noise moves single rounds, so this measures the host and the
    benchmark without counting the layouts' disagreement."""
    groups = [group for group in groups if len(group) >= 2]
    freedom = sum(len(group) - 1 for group in groups)
    if len(groups) < 2 or freedom < 1:
        return None
    squares = sum((value - mean(group)) ** 2 for group in groups for value in group)
    return T_975[len(groups) - 2] * math.sqrt(squares / freedom) / math.sqrt(sum(map(len, groups)))


def lone_outlier(layouts):
    """(layout, index) of the only ratio more than OUTLIER from its layout's median, among the layouts with
    at least three ratios, when the half-width of the other ratios is at most OUTLIER_QUIET; otherwise
    None. Rounds of one layout differ only by noise, so one ratio far from quiet others points to a pair
    that the host disturbed. Several such ratios, or noisy others, are noise that measuring a pair again
    must not trim away."""
    found = [(number, index) for number, ratios in enumerate(layouts) if len(ratios) >= 3
             for index, ratio in enumerate(ratios) if abs(ratio - median(ratios)) > math.log(1 + OUTLIER)]
    if len(found) != 1:
        return None
    number, index = found[0]
    others = [ratios[:index] + ratios[index + 1:] if at == number else ratios for at, ratios in enumerate(layouts)]
    noise = noise_half_width([ratios for ratios in others if len(ratios) >= MIN_LAYOUT_PAIRS])
    return found[0] if noise is not None and noise <= math.log(1 + OUTLIER_QUIET) else None


def judge_case(layouts):
    """Judge one case from the valid log ratios of each layout."""
    valid = [ratios for ratios in layouts if len(ratios) >= MIN_LAYOUT_PAIRS]
    means = [trimmed_mean(ratios) for ratios in valid]
    noise = noise_half_width(valid)
    result = {"valid_layouts": len(means), "layout_percent": [percent(value) for value in means],
              "layout_sensitive": (any(value < math.log(1 - LAYOUT_SENSITIVE) for value in means) and
                                   any(value > math.log(1 + LAYOUT_SENSITIVE) for value in means)),
              "noise_percent": None if noise is None else percent(noise),
              "effect_percent": None, "low_percent": None, "high_percent": None, "reason": None}
    if len(means) < MIN_LAYOUTS:
        return result | {"status": "unreliable", "reason": "too few layouts"}
    center, low, high = trimmed_interval(means)
    if low > 0:
        status = "slower"
    elif high < 0 and center <= math.log(1 - MIN_IMPROVEMENT):
        status = "faster"
    elif noise > math.log(1 + MAX_NOISE):
        status, result["reason"] = "unreliable", "too noisy"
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


def confirm_compile(first, second):
    """Combine a compile level's first verdict with the verdict of its retest. A slowdown or a gain holds
    only when the retest finds it again; otherwise the level passes as not confirmed."""
    if first["status"] == "slower":
        return second | {"first": first} | ({"reason": "not confirmed"} if second["status"] == "ok" else {})
    if first["status"] == "faster":
        if second["status"] in ("faster", "unreliable"):
            return second | {"first": first}
        return second | {"status": "ok", "ok": True, "first": first, "reason": "not confirmed"}
    return first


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
    noisy = rule == "strict" and any((high - low) / 2 > math.log(1 + MAX_COMPILE_NOISE)
                                     for _, low, high in (single_interval, cumulative_interval))
    # A strict level compiles faster when the single change is a gain of at least MIN_IMPROVEMENT whose
    # interval stays below zero; the cumulative change only has to pass, as above.
    faster = rule == "strict" and single_interval[2] < 0 and single_interval[0] <= math.log(1 - MIN_IMPROVEMENT)
    status = "slower" if not ok else "unreliable" if noisy else "faster" if faster else "ok"
    summary = lambda bounds: {"effect_percent": percent(bounds[0]), "low_percent": percent(bounds[1]),
                              "high_percent": percent(bounds[2])}
    return {"level": level, "ok": status in ("ok", "faster"), "status": status, "rule": rule,
            "single": summary(single_interval), "cumulative": summary(cumulative_interval)}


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
    # A flagged or noisy environment control voids the whole run.
    if control["status"] != "neutral":
        return "unreliable"
    measured = [*cases, *history]
    if any(item["status"] == "slower" for item in measured):
        return "slower"
    if any(level["status"] == "slower" for level in compile):
        return "compile_slower"
    if any(item["status"] == "unreliable" for item in [*measured, *compile]):
        return "unreliable"
    if any(item["status"] == "faster" for item in cases):
        return "faster"
    if any(level["status"] == "faster" for level in compile):
        return "compile_faster"
    return size or "neutral"


def allowed_verdicts(branch):
    """Verdicts that let BRANCH push a code change; None when the branch needs no performance record."""
    if branch.startswith("release/"):
        return None
    if branch.startswith(SIZE_BRANCHES):
        return frozenset()
    if branch.startswith("perf/"):
        return GAINS
    return PASSING
