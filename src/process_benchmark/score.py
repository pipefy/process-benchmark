"""Turn check results into a score. Pure: same input and rubric, same output."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any

from process_benchmark import __version__
from process_benchmark.model import ProcessModel, canonical, digest
from process_benchmark.quality import CHECKS, CheckResult, Finding, has_secret
from process_benchmark.scenario import TestResult, Verdict, bind, run_tests
from process_benchmark.snapshot import Snapshot

# The bounds keep the search linear in a long text.
_EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+")
# Characters that can move the cursor or reverse the text.
UNSAFE = re.compile(r"[\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_CONTROL = re.compile(rf"(?:[\x00-\x1f]|{UNSAFE.pattern})+")
MAX_TEXT = 200


@dataclass(frozen=True, slots=True)
class Range:
    low: Fraction
    high: Fraction

    def capped(self, low: int | None, high: int | None) -> Range:
        return Range(
            self.low if low is None else min(self.low, Fraction(low)),
            self.high if high is None else min(self.high, Fraction(high)),
        )


def rounded(value: Fraction) -> float:
    """One decimal, half up."""
    return int(value * 10 + Fraction(1, 2)) / 10


def safe_text(text: str) -> str:
    """Text from the process, safe to show: one line, no e-mail, no credential."""
    if has_secret(text):
        return "[hidden: possible credential]"
    text = _EMAIL.sub("[e-mail]", _CONTROL.sub(" ", text))
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def _finding(finding: Finding) -> dict[str, str]:
    shown = {"where": safe_text(finding.where), "problem": safe_text(finding.problem)}
    return shown | ({"fix": finding.fix} if finding.fix else {})


def _listed(findings: list[Finding]) -> list[dict[str, str]]:
    """Phases stay in order. Rules have no order of their own, so sort them by text."""
    if any(not f.where.startswith("phase ") for f in findings):
        findings = sorted(findings, key=lambda f: (f.where, f.problem))
    return [_finding(f) for f in findings]


def is_a_process(snapshot: Snapshot) -> bool:
    has_field = bool(snapshot.start_form) or any(p.fields for p in snapshot.phases)
    return bool(snapshot.phases) and has_field


# For each part that can be missing: the checks that it can change. True means that the
# missing part can also clear a defect, so the defect is not certain.
_REACH = {"flow.reachable": True, "flow.finishes": True, "ownership.handoffs": True}
# An unread rule can fill the field that a rule waits for.
_FILLS = {"rules.conditions_can_match": True, "rules.survives_fill_order": True}
# An unread rule can make the move of a rule that is off.
_REPLACES = {"rules.enabled": True}
_ADDS = dict.fromkeys(
    (
        "flow.final_stays_final",
        "rules.references_exist",
        "rules.no_loops",
        "clarity.decision_help",
        "safety.no_secrets",
    ),
    False,
)
_GAP_EFFECTS: dict[str, dict[str, bool]] = {
    "rules": _REACH
    | _FILLS
    | _REPLACES
    | _ADDS
    | {"rules.no_conflicts": False, "clarity.rule_names": False},
    "agents": _REACH | _FILLS | _REPLACES | _ADDS,
    "field_rules": _REACH
    | {
        "data.field_rules_work": False,
        # A hidden field counts as empty, so a rule that reads it may never match.
        "flow.final_stays_final": True,
        "rules.conditions_can_match": True,
        "rules.enabled": True,
        "data.intake_form": True,
        "data.required_fields": True,
        "rules.survives_fill_order": True,
        "rules.no_loops": False,
        "safety.no_secrets": False,
    },
}
_CRITICAL_IF_UNREAD = frozenset({"rules.references_exist", "safety.no_secrets"})


def _apply_gaps(name: str, result: CheckResult, areas: set[str]) -> bool:
    """Whether unread data can change this check. Its defects may stop being certain."""
    # An area that the table does not know can change everything.
    effects = [_GAP_EFFECTS.get(a, {name: True}).get(name) for a in areas]
    if all(effect is None for effect in effects):
        return False
    if True in effects:
        result.unknowns += result.defects
        result.defects = []
        result.critical_unknown |= result.critical
        result.critical = False
    result.critical_unknown |= name in _CRITICAL_IF_UNREAD
    return True


def score_quality(
    model: ProcessModel, rubric: Mapping[str, Any]
) -> tuple[Range, dict[str, Any]]:
    areas = {g.area for g in model.snapshot.gaps}
    if not is_a_process(model.snapshot) and not areas:
        report = {"note": "this pipe has no phases or no fields, so it scores 0"}
        return Range(Fraction(0), Fraction(0)), report
    low = high = Fraction(100)
    cap_low = cap_high = False
    dimensions: dict[str, Any] = {}
    for dimension in rubric["dimensions"]:
        lost_low = lost_high = Fraction(0)
        checks = []
        for spec in dimension["checks"]:
            result = CHECKS[spec["id"]](model)
            unread = _apply_gaps(spec["id"], result, areas)
            points, limit = Fraction(spec["points"]), spec["defects_for_full_loss"]
            sure = min(len(result.defects), limit)
            worst = (
                limit
                if unread or result.unresolved
                else min(sure + len(result.unknowns), limit)
            )
            lost_high += points * sure / limit
            lost_low += points * worst / limit
            cap_high |= result.critical
            cap_low |= result.critical or result.critical_unknown
            if result.defects or result.unknowns or unread:
                checks.append(
                    {
                        "check": spec["id"],
                        "points_lost": rounded(points * sure / limit),
                        "points_at_risk": rounded(points * (worst - sure) / limit),
                        "defects": _listed(result.defects),
                        "unknowns": _listed(result.unknowns),
                    }
                )
        low, high = low - lost_low, high - lost_high
        dimensions[dimension["id"]] = {
            "points": dimension["points"],
            "low": rounded(dimension["points"] - lost_low),
            "high": rounded(dimension["points"] - lost_high),
            "findings": checks,
        }
    cap = rubric["critical_cap"]
    total = Range(low, high).capped(cap if cap_low else None, cap if cap_high else None)
    return total, {"capped": cap_high, "dimensions": dimensions}


def score_acceptance(results: list[TestResult]) -> Range:
    total = sum(r.points for r in results)
    sure = sum(r.points for r in results if r.verdict is Verdict.PASS)
    maybe = sum(r.points for r in results if r.verdict is Verdict.UNKNOWN)
    return Range(Fraction(100 * sure, total), Fraction(100 * (sure + maybe), total))


def _shown(value: Range) -> dict[str, Any]:
    low, high = rounded(value.low), rounded(value.high)
    return {"score": low if low == high else None, "low": low, "high": high}


def score(
    snapshot: Snapshot,
    rubric: Mapping[str, Any],
    scenario: Mapping[str, Any] | None = None,
    bindings: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    model = ProcessModel(snapshot)
    # First, because the hash needs bindings that are valid text.
    bound = (
        None
        if scenario is None
        else bind(scenario, model, {} if bindings is None else bindings)
    )
    quality, quality_report = score_quality(model, rubric)
    output: dict[str, Any] = {
        "scorer_version": __version__,
        "rubric": {"name": rubric["name"], "sha256": digest(rubric)},
        "input_sha256": digest(
            {"snapshot": canonical(model), "bindings": bindings or None}
        ),
        "quality": _shown(quality) | quality_report,
        "not_read": [
            {"area": safe_text(g.area), "reason": safe_text(g.reason)}
            for g in snapshot.gaps
        ],
    }
    headline = quality
    if scenario is not None and bound is not None:
        results = run_tests(scenario, model, bound)
        empty = not is_a_process(snapshot) and not snapshot.gaps
        if empty:
            results = [replace(r, verdict=Verdict.FAIL) for r in results]
        accepted = score_acceptance(results)
        share = Fraction(rubric["benchmark"]["acceptance_percent"], 100)
        headline = Range(
            accepted.low * share + quality.low * (1 - share),
            accepted.high * share + quality.high * (1 - share),
        )
        failed = any(r.critical and r.verdict is Verdict.FAIL for r in results)
        at_risk = any(r.critical and r.verdict is not Verdict.PASS for r in results)
        cap = rubric["benchmark"]["critical_cap"]
        headline = headline.capped(cap if at_risk else None, cap if failed else None)
        if empty:
            headline = Range(Fraction(0), Fraction(0))
        output["scenario"] = {
            "name": f"{scenario['id']}@{scenario['version']}",
            "sha256": digest(scenario),
        }
        output["benchmark"] = _shown(headline) | {
            "capped": failed,
            "acceptance": _shown(accepted)
            | {
                "tests": [
                    {
                        "id": r.id,
                        "title": r.title,
                        "points": r.points,
                        "critical": r.critical,
                        "verdict": r.verdict.value,
                        "detail": safe_text(r.detail),
                    }
                    for r in results
                ]
            },
        }
    shown = _shown(headline)
    complete = shown["score"] is not None and not snapshot.gaps
    output["status"] = "complete" if complete else "partial"
    return output
