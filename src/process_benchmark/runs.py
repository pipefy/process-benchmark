"""Compare generators over repeated runs of the same scenarios."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import comb, isqrt
from typing import Any

from process_benchmark.score import rounded

SIGNIFICANCE = Fraction(1, 20)
MAX_COST_USD = 1_000_000


class RunError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Run:
    """One attempt. ``generator`` is free text: any tool, model, team or person."""

    generator: str
    scenario: str
    tenths: int
    delivered: bool
    cost_usd: Fraction | None = None


def _is_result(result: Any) -> bool:
    """Whether it has the parts of a scorer output that a comparison reads."""

    def has(part: Any, **types: type | tuple[type, ...]) -> bool:
        return isinstance(part, Mapping) and all(
            isinstance(part.get(k), t) for k, t in types.items()
        )

    return (
        has(result, scorer_version=str, status=str)
        and has(result.get("rubric"), sha256=str)
        and has(result.get("scenario"), name=str, sha256=str)
        and has(result.get("benchmark"), score=(int, float))
        and not isinstance(result["benchmark"]["score"], bool)
        and 0 <= result["benchmark"]["score"] <= 100
    )


def parse_run(
    raw: Any,
    result: Mapping[str, Any] | None,
    scenarios: Collection[str] | None = None,
) -> Run:
    """``raw`` is ``run.json``. ``result`` is the scorer output, or None if nothing came."""
    if not isinstance(raw, Mapping):
        raise RunError("run.json must be an object")
    generator, scenario = raw.get("generator"), raw.get("scenario")
    delivered = raw.get("delivered")
    if not isinstance(generator, str) or not generator.strip():
        raise RunError("run.json needs a generator")
    if any("\ud800" <= ch <= "\udfff" for ch in generator):
        raise RunError("the generator has a character that is not valid text")
    if not isinstance(scenario, str) or not scenario.strip():
        raise RunError("run.json needs a scenario")
    if scenarios is not None and scenario not in scenarios:
        raise RunError("run.json names a scenario that does not exist")
    if not isinstance(delivered, bool):
        raise RunError("run.json needs delivered: true or false")
    cost = raw.get("cost_usd")
    if cost is not None and (
        isinstance(cost, bool) or not isinstance(cost, (int, float))
    ):
        raise RunError("cost_usd must be a number")
    if cost is not None and not 0 <= cost <= MAX_COST_USD:
        raise RunError(f"cost_usd must be between 0 and {MAX_COST_USD}")
    tenths = 0
    if delivered:
        if result is None:
            raise RunError("a delivered run needs its result.json")
        if not isinstance(result, Mapping):
            raise RunError("result.json must be an object")
        if result.get("status") != "complete" or "benchmark" not in result:
            raise RunError("only complete benchmark scores can be compared")
        if not _is_result(result):
            raise RunError("result.json is not an output of the scorer")
        if result["scenario"]["name"].partition("@")[0] != scenario:
            raise RunError("run.json and result.json name different scenarios")
        tenths = round(result["benchmark"]["score"] * 10)
    return Run(
        generator.strip(),
        scenario,
        tenths,
        delivered,
        None if cost is None else Fraction(str(cost)),
    )


def check_same_rules(results: Sequence[Mapping[str, Any]]) -> None:
    """Scores compare only under one scorer, one rubric and one version per scenario."""
    if len({(r["scorer_version"], r["rubric"]["sha256"]) for r in results}) > 1:
        raise RunError("the results use different scorer or rubric versions")
    versions: dict[str, set[str]] = defaultdict(set)
    for result in results:
        name = result["scenario"]["name"].partition("@")[0]
        versions[name].add(result["scenario"]["sha256"])
    if any(len(v) > 1 for v in versions.values()):
        raise RunError("the results use different versions of one scenario")


def _by_scenario(runs: Sequence[Run]) -> dict[str, list[int]]:
    table: dict[str, list[int]] = defaultdict(list)
    for run in runs:
        table[run.scenario].append(run.tenths)
    return dict(sorted(table.items()))


def _mean(values: Sequence[int]) -> Fraction:
    return Fraction(sum(values), len(values))


def _deviation(values: Sequence[int]) -> float | None:
    """Sample standard deviation in points, from integers only."""
    if len(values) < 2:
        return None
    mean = _mean(values)
    variance = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
    return rounded(Fraction(isqrt(int(variance * 10_000)), 1000))


def summary(runs: Sequence[Run]) -> dict[str, Any]:
    scenarios = _by_scenario(runs)
    overall = sum(_mean(v) for v in scenarios.values()) / len(scenarios)
    costs = [r.cost_usd for r in runs if r.cost_usd is not None]
    return {
        "runs": len(runs),
        "not_delivered": sum(not r.delivered for r in runs),
        "mean": rounded(overall / 10),
        "lowest": min(r.tenths for r in runs) / 10,
        "mean_cost_usd": round(float(sum(costs) / len(costs)), 2) if costs else None,
        "scenarios": {
            name: {
                "runs": len(values),
                "mean": rounded(_mean(values) / 10),
                "deviation": _deviation(values),
                "lowest": min(values) / 10,
            }
            for name, values in scenarios.items()
        },
    }


def _split_sums(values: Sequence[int], take: int) -> dict[int, int]:
    """How many ways each sum appears when ``take`` of the values are drawn."""
    table: list[dict[int, int]] = [defaultdict(int) for _ in range(take + 1)]
    table[0][0] = 1
    for value in values:
        for size in range(take, 0, -1):
            for total, ways in list(table[size - 1].items()):
                table[size][total + value] += ways
    return table[take]


def permutation_p(left: Sequence[Run], right: Sequence[Run]) -> Fraction:
    """Exact two-sided test: labels move only inside each scenario."""
    a, b = _by_scenario(left), _by_scenario(right)
    if a.keys() != b.keys():
        raise RunError("both generators need runs of the same scenarios")
    observed = Fraction(0)
    spread: dict[Fraction, int] = {Fraction(0): 1}
    count = 1
    for name in a:
        pooled, take, rest = a[name] + b[name], len(a[name]), len(b[name])
        observed += _mean(a[name]) - _mean(b[name])
        count *= comb(len(pooled), take)
        following: dict[Fraction, int] = defaultdict(int)
        for total, ways in _split_sums(pooled, take).items():
            gap = Fraction(total, take) - Fraction(sum(pooled) - total, rest)
            for previous, before in spread.items():
                following[previous + gap] += before * ways
        spread = following
    extreme = sum(ways for gap, ways in spread.items() if abs(gap) >= abs(observed))
    return Fraction(extreme, count)


def compare(runs: Sequence[Run]) -> dict[str, Any]:
    groups: dict[str, list[Run]] = defaultdict(list)
    for run in runs:
        groups[run.generator].append(run)
    names = sorted(groups)
    pairs = []
    for index, left in enumerate(names):
        for right in names[index + 1 :]:
            p = permutation_p(groups[left], groups[right])
            means = [
                sum(_mean(v) for v in _by_scenario(groups[n]).values())
                for n in (left, right)
            ]
            higher = left if means[0] > means[1] else right
            pairs.append(
                {
                    "between": [left, right],
                    "p_value": round(float(p), 4),
                    "verdict": f"{higher} scores higher"
                    if p <= SIGNIFICANCE
                    else "no demonstrated difference",
                }
            )
    return {"generators": {n: summary(groups[n]) for n in names}, "pairs": pairs}
