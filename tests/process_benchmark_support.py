"""Snapshots for the process benchmark tests."""

from __future__ import annotations

import copy
import json
from typing import Any

from process_benchmark.resources import load_rubric, load_scenario, scenario_text
from process_benchmark.score import score
from process_benchmark.snapshot import parse_snapshot

SCENARIOS = ("employee-onboarding", "expense-reimbursement", "purchase-approval")


def reference(name: str = "purchase-approval") -> dict[str, Any]:
    return copy.deepcopy(json.loads(scenario_text(name, "reference.json")))


def rate(
    raw: dict[str, Any],
    scenario: str | None = None,
    bindings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spec = load_scenario(scenario) if scenario else None
    return score(parse_snapshot(raw), load_rubric(), spec, bindings)


def losses(result: dict[str, Any]) -> dict[str, float]:
    return {
        check["check"]: check["points_lost"]
        for dimension in result["quality"]["dimensions"].values()
        for check in dimension["findings"]
        if check["points_lost"]
    }


def verdicts(result: dict[str, Any]) -> dict[str, str]:
    tests = result["benchmark"]["acceptance"]["tests"]
    return {t["id"]: t["verdict"] for t in tests if t["verdict"] != "pass"}


def rule(raw: dict[str, Any], start: str) -> dict[str, Any]:
    return next(r for r in raw["rules"] if r["name"].startswith(start))


def move_rule(
    to: str, kind: str = "card_moved", tests: list[Any] | None = None, **event: Any
) -> dict[str, Any]:
    keys = ("field", "operation", "value")
    groups = [[dict(zip(keys, t, strict=True)) for t in tests]] if tests else []
    return {
        "name": f"move to {to} on {kind} {event}",
        "event": {"kind": kind, **event},
        "action": "move_single_card",
        "condition": {"any_of": groups},
        "moves_to": [to],
    }
