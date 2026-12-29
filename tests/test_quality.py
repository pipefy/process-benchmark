from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from process_benchmark_support import (
    SCENARIOS,
    losses,
    move_rule,
    rate,
    reference,
    rule,
)

from process_benchmark.quality import CHECKS, has_secret
from process_benchmark.resources import load_rubric, rubric_names

SECRET = "token=abcdefghijklmnopqrstuvwxyz"  # pragma: allowlist secret
ROOT = Path(__file__).parents[1]
Change = Callable[[dict[str, Any]], Any]


def _phase(raw: dict[str, Any], phase_id: str) -> dict[str, Any]:
    return next(p for p in raw["phases"] if p["id"] == phase_id)


def _no_final(raw: dict[str, Any]) -> None:
    _phase(raw, "4")["done"] = False


def _isolated_phase(raw: dict[str, Any]) -> None:
    raw["phases"].append(
        {
            "id": "9",
            "name": "Audit",
            "description": "Owner: audit. Check it and move the card to Received.",
            "sla_seconds": 60,
            "moves_to": ["4"],
        }
    )


def _dead_end(raw: dict[str, Any]) -> None:
    _isolated_phase(raw)
    _phase(raw, "9")["moves_to"] = []
    _phase(raw, "1")["moves_to"].append("9")


def _pull_from_final(raw: dict[str, Any]) -> None:
    raw["rules"].append(move_rule("1", phase="4", tests=[("103", "blank", "")]))


def _missing_field(raw: dict[str, Any]) -> None:
    rule(raw, "Approved")["condition"]["any_of"][0].append(
        {"field": "999", "operation": "present"}
    )


def _missing_phase(raw: dict[str, Any]) -> None:
    rule(raw, "Approved")["moves_to"] = ["99"]


def _wrong_option(raw: dict[str, Any]) -> None:
    rule(raw, "Rejected")["condition"]["any_of"][0][0]["value"] = "Refused"


def _overlap(raw: dict[str, Any]) -> None:
    test = rule(raw, "New request up")["condition"]["any_of"][0][0]
    test["value"] = "6000"


def _decision_only_trigger(raw: dict[str, Any]) -> None:
    rule(raw, "Rejected")["event"]["fields"] = ["201"]


def _loop(raw: dict[str, Any]) -> None:
    # A phase with an empty required field would stop the circle.
    for phase in raw["phases"][1:3]:
        for item in phase["fields"]:
            item["required"] = False
    raw["rules"] += [move_rule("3", phase="2"), move_rule("2", phase="3")]


def _repeated_option(raw: dict[str, Any]) -> None:
    _phase(raw, "2")["fields"].append(
        {
            "id": "203",
            "label": "Priority",
            "type": "select",
            "options": ["High", "high "],
        }
    )


def _dead_field_rule(raw: dict[str, Any]) -> None:
    raw["field_rules"] = [
        {"name": "hide", "actions": [{"field": "999", "show": False, "when": True}]}
    ]


def _same_label(raw: dict[str, Any]) -> None:
    raw["start_form"][1]["label"] = "ITEM"


def _hide_everything(raw: dict[str, Any]) -> list[dict[str, Any]]:
    phase_fields = [f for p in raw["phases"] for f in p.get("fields", [])]
    return [
        {"field": f["id"], "show": False, "when": when}
        for f in raw["start_form"] + phase_fields
        for when in (True, False)
    ]


def _nothing_required(raw: dict[str, Any]) -> None:
    for place in (raw["start_form"], *(p.get("fields", []) for p in raw["phases"])):
        for item in place:
            item["required"] = False


def _turned_off(raw: dict[str, Any]) -> None:
    raw["rules"].append(move_rule("4", phase="1") | {"active": False})


DEFECTS: dict[str, tuple[Change, dict[str, float], bool]] = {
    # Without the mark, the last phase counts as a work phase too.
    "no final phase": (
        _no_final,
        {
            "flow.final_phase": 6.0,
            "ownership.time_limits": 2.7,
            "ownership.handoffs": 2.7,
        },
        True,
    ),
    "isolated phase": (_isolated_phase, {"flow.reachable": 2.0}, False),
    "dead end": (
        _dead_end,
        {"flow.finishes": 4.5, "ownership.handoffs": 2.7},
        False,
    ),
    "leaves a final phase": (_pull_from_final, {"flow.final_stays_final": 4.0}, False),
    "move turned off": (_turned_off, {"rules.enabled": 2.0}, False),
    "nothing required": (_nothing_required, {"data.required_fields": 3.0}, False),
    "missing field": (_missing_field, {"rules.references_exist": 2.0}, True),
    "missing phase": (_missing_phase, {"rules.references_exist": 2.0}, True),
    "impossible option": (_wrong_option, {"rules.conditions_can_match": 2.0}, False),
    "conflict": (_overlap, {"rules.no_conflicts": 2.0}, False),
    "stuck card": (_decision_only_trigger, {"rules.survives_fill_order": 2.0}, False),
    "loop": (_loop, {"rules.no_loops": 2.0}, False),
    "no form": (
        lambda raw: raw.update(
            start_form=[], rules=raw["rules"][2:], title_field="201"
        ),
        {"data.intake_form": 5.0},
        False,
    ),
    "repeated option": (_repeated_option, {"data.choice_options": 2.0}, False),
    "dead field rule": (_dead_field_rule, {"data.field_rules_work": 2.0}, False),
    "no title": (lambda raw: raw.pop("title_field"), {"data.card_title": 3.0}, False),
    "same label": (_same_label, {"data.distinct_labels": 1.5}, False),
    "no limit": (
        lambda raw: _phase(raw, "3").pop("sla_seconds"),
        {"ownership.time_limits": 2.7},
        False,
    ),
    "no instruction": (
        lambda raw: _phase(raw, "2").pop("description"),
        {"ownership.instructions": 3.0},
        False,
    ),
    "no handoff": (
        lambda raw: _phase(raw, "3").update(
            description="Owner: buyer. Order the item."
        ),
        {"ownership.handoffs": 2.7},
        False,
    ),
    "same phase name": (
        lambda raw: _phase(raw, "1").update(name="Purchase "),
        {"clarity.phase_names": 4.0},
        False,
    ),
    "same rule name": (
        lambda raw: raw["rules"][0].update(name=raw["rules"][1]["name"]),
        {"clarity.rule_names": 3.0},
        False,
    ),
    "silent decision": (
        lambda raw: _phase(raw, "2")["fields"][0].pop("description"),
        {"clarity.decision_help": 1.0},
        False,
    ),
    "credential": (
        lambda raw: _phase(raw, "3").update(
            description="Owner: buyer. Move the card to Received. "
            + "Password"
            + ": hunter2hunter2"
        ),
        {},
        True,
    ),
}


@pytest.mark.unit
@pytest.mark.parametrize("name", SCENARIOS)
def test_reference_has_no_defect(name: str) -> None:
    result = rate(reference(name), name)
    assert result["status"] == "complete"
    assert result["quality"]["score"] == 100.0
    assert result["benchmark"]["score"] == 100.0


@pytest.mark.unit
@pytest.mark.parametrize("name", DEFECTS)
def test_each_defect_costs_only_its_own_check(name: str) -> None:
    change, expected, capped = DEFECTS[name]
    raw = reference()
    change(raw)
    result = rate(raw)
    assert result["status"] == "complete"
    assert losses(result) == expected
    assert result["quality"]["capped"] is capped
    if capped:
        assert result["quality"]["score"] <= 49
    else:
        assert result["quality"]["score"] < 100


@pytest.mark.unit
def test_every_check_has_a_planted_defect() -> None:
    covered = {check for _, expected, _ in DEFECTS.values() for check in expected}
    assert covered | {"safety.no_secrets"} == set(CHECKS)


@pytest.mark.unit
@pytest.mark.parametrize("name", rubric_names())
def test_rubric_adds_up_to_100_and_names_real_checks(name: str) -> None:
    dimensions = load_rubric(name)["dimensions"]
    checks = [c for d in dimensions for c in d["checks"]]
    assert sum(d["points"] for d in dimensions) == 100
    assert all(d["points"] == sum(c["points"] for c in d["checks"]) for d in dimensions)
    assert {c["id"] for c in checks} == set(CHECKS)
    assert len(checks) == len(CHECKS)


@pytest.mark.unit
def test_rubric_document_matches_the_rubric_file() -> None:
    text = (ROOT / "RUBRIC.md").read_text(encoding="utf-8")
    rows = [line.split("|") for line in text.splitlines() if line.startswith("| `")]
    documented = {
        row[1].split("`")[1]: (int(row[2]), int(row[3].split()[0])) for row in rows
    }
    assert documented == {
        check["id"]: (check["points"], check["defects_for_full_loss"])
        for dimension in load_rubric("v1")["dimensions"]
        for check in dimension["checks"]
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw",
    [
        {"schema_version": 1},
        {
            "schema_version": 1,
            "start_form": [{"id": "1", "label": "A", "type": "short_text"}],
        },
        {"schema_version": 1, "phases": [{"id": "1", "name": "Done", "done": True}]},
    ],
)
def test_a_pipe_without_phases_or_fields_scores_zero(raw: dict[str, Any]) -> None:
    result = rate(raw, "purchase-approval")
    assert (result["quality"]["score"], result["benchmark"]["score"]) == (0.0, 0.0)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("active", "defect"),
    [
        ([], True),
        ([move_rule("4", phase="1")], False),
        ([move_rule("4", phase="1") | {"by_agent": True}], False),
        ([move_rule("4", phase="2")], True),
        ([move_rule("3", phase="1")], True),
        ([move_rule("4", phase="1") | {"external": True}], True),
        ([move_rule("4", phase="1") | {"condition": {"never": True}}], True),
        ([move_rule("4", phase="1", tests=[("101", "present", "")])], False),
    ],
)
def test_active_rule_can_replace_one_that_is_off(
    active: list[dict[str, Any]], defect: bool
) -> None:
    raw = reference()
    _turned_off(raw)
    raw["rules"] += active
    assert ("rules.enabled" in losses(rate(raw))) is defect


@pytest.mark.unit
@pytest.mark.parametrize(
    ("other", "lost", "at_risk"),
    [
        (move_rule("4", phase="1", tests=[("101", "equals", "urgent")]), 2.0, 0.0),
        (move_rule("4", phase="1", tests=[("101", "equals", "usual")]), 0.0, 0.0),
        (move_rule("4", phase="1") | {"condition": {"readable": False}}, 0.0, 2.0),
    ],
)
def test_rule_for_other_cards_does_not_replace_one_that_is_off(
    other: dict[str, Any], lost: float, at_risk: float
) -> None:
    raw = reference()
    usual = move_rule("4", phase="1", tests=[("101", "equals", "usual")])
    raw["rules"] += [usual | {"active": False}, other]
    findings = rate(raw)["quality"]["dimensions"]["automations"]["findings"]
    found = {c["check"]: (c["points_lost"], c["points_at_risk"]) for c in findings}
    assert found.get("rules.enabled", (0.0, 0.0)) == (lost, at_risk)


@pytest.mark.unit
def test_thousands_of_rules_that_are_off_end_quickly_in_a_doubt() -> None:
    raw = reference()
    for i in range(1500):
        test = [("101", "equals", f"kind {i}")]
        rules = [move_rule("4", phase="1", tests=test) for _ in range(2)]
        raw["rules"] += [rules[0] | {"active": False}, rules[1]]
    start = time.perf_counter()
    result = rate(raw)
    assert time.perf_counter() - start < 20
    assert result["status"] == "partial"
    findings = result["quality"]["dimensions"]["automations"]["findings"]
    at_risk = {c["check"]: c["points_at_risk"] for c in findings}
    assert (at_risk["rules.enabled"], at_risk["rules.no_conflicts"]) == (4.0, 4.0)


@pytest.mark.unit
def test_unclear_field_rule_makes_the_required_field_a_doubt() -> None:
    raw = reference()
    actions = _hide_everything(raw)
    raw["field_rules"] = [
        {"name": "x", "condition": {"readable": False}, "actions": actions[::2]}
    ]
    findings = rate(raw)["quality"]["dimensions"]["data"]["findings"]
    found = {c["check"]: (c["points_lost"], c["points_at_risk"]) for c in findings}
    assert found["data.required_fields"] == (0.0, 3.0)
    assert found["data.intake_form"] == (0.0, 5.0)
    for action in actions:
        action["show"] = True
    findings = rate(raw)["quality"]["dimensions"]["data"]["findings"]
    assert {c["check"] for c in findings} == {"data.field_rules_work"}


@pytest.mark.unit
def test_unread_field_rule_can_free_the_rule_that_replaces_one_that_is_off() -> None:
    raw = _two_phases({"kind": "card_created"})
    raw["rules"] = [
        move_rule("2", "card_created") | {"active": False},
        move_rule("2", "card_created", [("201", "present", "")]),
        {
            "name": "copy",
            "event": {"kind": "card_created"},
            "action": "update",
            "writes": [{"field": "201", "value": "%{101}"}],
        },
    ]
    hide = {"name": "hide", "actions": [{"field": "101", "show": False}]}
    show = {"name": "show", "actions": [{"field": "101", "show": True}]}
    full = rate(raw | {"field_rules": [hide, show]})["quality"]
    gap = {"gaps": [{"area": "field_rules", "reason": "x"}]}
    part = rate(raw | {"field_rules": [hide]} | gap)["quality"]
    assert part["low"] <= full["low"] <= full["high"] <= part["high"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "change",
    [{"by_agent": True}, {"external": True}, {"moves_to": []}]
    + [{"moves_to": ["1"]}, {"moves_to": ["99"]}],
)
def test_rule_that_is_off_without_an_effect_on_the_board(
    change: dict[str, Any],
) -> None:
    raw = reference()
    _turned_off(raw)
    raw["rules"][-1] |= change
    assert losses(rate(raw)) == {}


@pytest.mark.unit
def test_required_field_must_be_one_that_people_see_during_the_work() -> None:
    raw = reference()
    _nothing_required(raw)
    raw["phases"][1]["fields"][0]["required"] = True
    assert "data.required_fields" not in losses(rate(raw))
    raw["field_rules"] = [{"name": "hide", "actions": _hide_everything(raw)}]
    assert "data.required_fields" in losses(rate(raw))
    raw["field_rules"] = []
    _nothing_required(raw)
    late = {"id": "9", "label": "Receipt", "type": "short_text", "required": True}
    _phase(raw, "4")["fields"] = [late]
    assert "data.required_fields" in losses(rate(raw))


@pytest.mark.unit
def test_two_rules_that_cover_both_orders_are_safe() -> None:
    raw = reference()
    _decision_only_trigger(raw)
    twin = move_rule("1", "field_updated", fields=["202"])
    twin["condition"] = rule(raw, "Rejected")["condition"]
    raw["rules"].append(twin)
    assert rate(raw)["quality"]["score"] == 100.0


@pytest.mark.unit
def test_single_option_that_confirms_a_step_is_valid() -> None:
    raw = reference()
    confirm = {
        "id": "9",
        "label": "Arrived?",
        "type": "radio_vertical",
        "options": ["Yes"],
    }
    raw["phases"][2]["fields"].append(confirm)
    assert rate(raw)["quality"]["score"] == 100.0


@pytest.mark.unit
def test_return_for_correction_is_not_a_loop() -> None:
    assert "rules.no_loops" not in losses(rate(reference()))


@pytest.mark.unit
def test_additions_never_raise_the_score() -> None:
    raw = reference()
    for phase in raw["phases"]:
        phase.pop("sla_seconds", None)
    before = rate(raw, "purchase-approval")
    raw["phases"].insert(
        3,
        {
            "id": "8",
            "name": "Extra",
            "description": "Owner: nobody. Then move the card to Received please.",
            "sla_seconds": 60,
            "moves_to": ["4"],
        },
    )
    raw["phases"][0]["moves_to"].append("8")
    raw["rules"].append(
        {
            "name": "Send a message",
            "event": {"kind": "card_created"},
            "action": "send_a_task",
        }
    )
    raw["description"] += (
        " approval owner SLA escalation audit compliance best practice"
    )
    after = rate(raw, "purchase-approval")
    assert after["quality"]["score"] <= before["quality"]["score"]
    assert after["benchmark"]["score"] <= before["benchmark"]["score"]


@pytest.mark.unit
@pytest.mark.parametrize("area", ["rules", "agents", "field_rules", "something new"])
def test_unread_part_gives_a_range(area: str) -> None:
    raw = reference()
    raw["gaps"] = [{"area": area, "reason": "no permission"}]
    result = rate(raw, "purchase-approval")
    assert result["status"] == "partial"
    assert result["quality"]["low"] < result["quality"]["high"] == 100.0
    assert result["quality"]["score"] is None
    assert result["benchmark"]["score"] is None


@pytest.mark.unit
def test_report_hides_credentials_and_emails() -> None:
    raw = reference()
    raw["phases"][2]["name"] = "Ask maria@example.com"
    raw["phases"][2].pop("sla_seconds")
    raw["rules"][0]["name"] = "token" + "=abcd1234efgh5678"
    raw["rules"][0]["moves_to"] = ["99"]
    text = str(rate(raw))
    assert "example.com" not in text
    assert "abcd1234" not in text
    assert "possible credential" in text


@pytest.mark.unit
def test_rule_that_can_never_match_does_not_connect_phases() -> None:
    raw = reference()
    _isolated_phase(raw)
    raw["rules"].append(
        move_rule("9", phase="3", tests=[("201", "equals", "No such option")])
    )
    assert losses(rate(raw))["flow.reachable"] == 2.0


@pytest.mark.unit
def test_rules_on_different_phases_do_not_conflict() -> None:
    raw = reference()
    raw["rules"] += [
        move_rule("2", phase="3", tests=[("301", "blank", "")]),
        move_rule("4", phase="2", tests=[("301", "blank", "")]),
    ]
    assert "rules.no_conflicts" not in losses(rate(raw))
    raw["rules"].append(move_rule("1", tests=[("301", "blank", "")]))
    assert losses(rate(raw))["rules.no_conflicts"] == 4.0


@pytest.mark.unit
def test_move_back_does_not_wait_for_required_fields() -> None:
    raw = reference()
    raw["phases"][2]["fields"].append(
        {"id": "303", "label": "Back?", "type": "select", "options": ["Yes", "No"]}
        | {"description": "Yes returns the card."}
    )
    raw["rules"].append(
        move_rule("1", "field_updated", [("303", "equals", "Yes")], fields=["303"])
    )
    assert losses(rate(raw)) == {}
    raw["rules"][-1]["moves_to"] = ["4"]
    assert losses(rate(raw)) == {"rules.survives_fill_order": 2.0}


@pytest.mark.unit
def test_unreadable_condition_gives_a_range() -> None:
    raw = reference()
    rule(raw, "Approved")["condition"] = {"readable": False}
    result = rate(raw)
    assert result["status"] == "partial"
    assert result["quality"]["low"] < result["quality"]["high"]


@pytest.mark.unit
def test_circle_that_nothing_enters_by_condition_is_not_a_loop() -> None:
    raw = reference()
    _loop(raw)
    raw["rules"][-2:] = [
        move_rule("3", phase="2"),
        move_rule("2", phase="3") | {"condition": {"never": True}},
    ]
    assert "rules.no_loops" not in losses(rate(raw))


def _agent_that_moves(raw: dict[str, Any]) -> None:
    _dead_end(raw)
    raw["rules"].append(move_rule("4", phase="9") | {"by_agent": True})


def _agent_that_breaks(raw: dict[str, Any]) -> None:
    broken = move_rule("99", phase="4") | {"by_agent": True}
    raw["rules"] += [broken, move_rule("1", phase="4") | {"by_agent": True}]


def _agent_with_dead_condition(raw: dict[str, Any]) -> None:
    dead = move_rule("4", phase="3", tests=[("201", "equals", "Never")])
    raw["rules"].append(dead | {"by_agent": True})


def _agent_that_a_choice_starts(raw: dict[str, Any]) -> None:
    choice = {"id": "9", "label": "Kind", "type": "select", "options": ["A", "B"]}
    raw["phases"][2]["fields"].append(choice)
    started = move_rule("4", "field_updated", fields=["9"])
    raw["rules"].append(started | {"by_agent": True})


def _late_move(raw: dict[str, Any], **writer: Any) -> None:
    """A move on arrival that works only because another rule fills the field."""
    raw["phases"][1]["moves_to"] = []
    raw["rules"] = [move_rule("2", "card_created"), move_rule("3", phase="2")]
    filled = {"name": "fill", "event": {"kind": "card_created"}, "action": "update"}
    raw["rules"].append(filled | {"writes": [{"field": "201"}]} | writer)


def _filled_by_an_agent(raw: dict[str, Any]) -> None:
    _late_move(raw, by_agent=True)


def _field_rule_frees_the_move(raw: dict[str, Any]) -> None:
    _late_move(raw)
    raw["rules"].pop()
    _rule_that_hides_a_required_field(raw)
    raw["field_rules"][0]["actions"][0]["field"] = "201"
    raw["phases"][1]["fields"][1]["required"] = False


def _credential_in_a_field_rule(raw: dict[str, Any]) -> None:
    action = {"field": "202", "show": True}
    raw["field_rules"] = [{"name": SECRET, "actions": [action]}]


def _new_card_waits_for_a_filled_field(raw: dict[str, Any]) -> None:
    waits = move_rule("3", "card_created", [("202", "present", "")])
    filled = {"name": "fill", "event": {"kind": "card_created"}, "action": "update"}
    raw["rules"] = [filled | {"by_agent": True, "writes": [{"field": "202"}]}, waits]


def _rule_that_hides_a_required_field(raw: dict[str, Any]) -> None:
    raw["phases"][1]["fields"][1]["required"] = True
    raw["field_rules"] = [
        {"name": "hide", "actions": [{"field": "202", "show": False, "when": True}]}
    ]


HIDDEN_PARTS: dict[str, Callable[[dict[str, Any]], bool]] = {
    "rules": lambda item: not item.get("by_agent", False),
    "agents": lambda item: item.get("by_agent", False),
}


@pytest.mark.unit
@pytest.mark.parametrize("area", ["rules", "agents", "field_rules"])
@pytest.mark.parametrize(
    "change",
    [change for change, _, _ in DEFECTS.values()]
    + [_agent_that_moves, _agent_that_breaks, _agent_with_dead_condition]
    + [_agent_that_a_choice_starts, _rule_that_hides_a_required_field]
    + [_late_move, _filled_by_an_agent, _field_rule_frees_the_move]
    + [_credential_in_a_field_rule, _new_card_waits_for_a_filled_field],
)
def test_range_contains_the_score_of_the_full_read(change: Change, area: str) -> None:
    raw = reference()
    change(raw)
    full = rate(raw, "purchase-approval")
    if area == "field_rules":
        raw["field_rules"] = []
    else:
        raw["rules"] = [r for r in raw["rules"] if not HIDDEN_PARTS[area](r)]
    raw["gaps"] = [{"area": area, "reason": "x"}]
    part = rate(raw, "purchase-approval")
    for name in ("quality", "benchmark"):
        assert part[name]["low"] <= full[name]["low"], (name, losses(full))
        assert full[name]["high"] <= part[name]["high"], (name, losses(full))


@pytest.mark.unit
def test_unread_field_rules_can_hide_the_whole_form() -> None:
    raw = reference()
    raw["field_rules"] = [{"name": "hide", "actions": _hide_everything(raw)}]
    full = rate(raw)
    assert {"data.intake_form", "data.required_fields"} <= losses(full).keys()
    raw["field_rules"] = []
    raw["gaps"] = [{"area": "field_rules", "reason": "x"}]
    at_risk = {
        c["check"]: c["points_at_risk"]
        for d in rate(raw)["quality"]["dimensions"].values()
        for c in d["findings"]
    }
    assert (at_risk["data.intake_form"], at_risk["data.required_fields"]) == (5.0, 3.0)


@pytest.mark.unit
@pytest.mark.parametrize("area", ["rules", "agents"])
def test_unread_rule_could_replace_one_that_is_off(area: str) -> None:
    raw = reference()
    _turned_off(raw)
    raw["gaps"] = [{"area": area, "reason": "x"}]
    found = {
        c["check"]: (c["points_lost"], c["points_at_risk"])
        for c in rate(raw)["quality"]["dimensions"]["automations"]["findings"]
    }
    assert found["rules.enabled"] == (0.0, 4.0)


def _hide_and_show(raw: dict[str, Any]) -> None:
    raw["phases"][1]["fields"][1]["required"] = True
    raw["field_rules"] = [
        {"name": name, "actions": [{"field": "202", "show": show}]}
        for name, show in (("hide", False), ("show", True))
    ]


@pytest.mark.unit
def test_order_of_field_rules_is_part_of_the_input() -> None:
    one, other = reference(), reference()
    _hide_and_show(one)
    _hide_and_show(other)
    other["field_rules"].reverse()
    results = [rate(raw, "purchase-approval") for raw in (one, other)]
    assert results[0]["benchmark"] != results[1]["benchmark"]
    assert results[0]["input_sha256"] != results[1]["input_sha256"]


def _two_phases(event: dict[str, Any], **item: Any) -> dict[str, Any]:
    work = {
        "id": "1",
        "name": "Work",
        "description": "Owner checks the complete application.",
        "sla_seconds": 86400,
        "fields": [{"id": "201", "label": "Evidence", "type": "short_text"} | item],
    }
    return {
        "schema_version": 1,
        "title_field": "101",
        "start_form": [
            {"id": "101", "label": "Item", "type": "short_text", "required": True}
        ],
        "phases": [work, {"id": "2", "name": "Done", "done": True}],
        "rules": [move_rule("2") | {"event": event}],
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    "event", [{"kind": "card_created"}, {"kind": "card_moved", "phase": "1"}]
)
def test_rule_that_fires_before_the_required_field_is_filled(
    event: dict[str, Any],
) -> None:
    stuck = rate(_two_phases(event, required=True))
    assert stuck["quality"]["score"] <= 49
    assert {"flow.finishes", "rules.survives_fill_order"} <= losses(stuck).keys()
    assert losses(rate(_two_phases(event))) == {}
    filled = _two_phases(event, required=True)
    write = {"field": "201", "value": "x"}
    first = {"name": "fill", "event": {"kind": "card_created"}, "writes": [write]}
    filled["rules"].append(first | {"action": "update_card_field"})
    assert losses(rate(filled)) == {}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("operation", "value", "dead"),
    [("equals", "ok", True), ("present", "", True)]
    + [("blank", "", False), ("not_equals", "ok", False)],
)
def test_new_card_has_no_phase_field(operation: str, value: str, dead: bool) -> None:
    raw = _two_phases({"kind": "card_created"})
    test = {"field": "201", "operation": operation, "value": value}
    raw["rules"][0]["condition"] = {"any_of": [[test]]}
    assert ("rules.conditions_can_match" in losses(rate(raw))) is dead


@pytest.mark.unit
def test_order_of_tests_does_not_break_a_pair_of_rules() -> None:
    raw = reference()
    first = raw["rules"].pop()
    second = json.loads(json.dumps(first))
    first["event"]["fields"], second["event"]["fields"] = ["201"], ["202"]
    second["name"] += " (reason)"
    second["condition"]["any_of"][0].reverse()
    raw["rules"] += [first, second]
    assert rate(raw, "purchase-approval")["benchmark"]["score"] == 100.0


@pytest.mark.unit
def test_shortcut_does_not_replace_a_missing_handoff() -> None:
    raw = reference("employee-onboarding")
    raw["phases"][0]["description"] = "People review employee identification documents."
    done = {"id": "201", "label": "Documents confirmed", "type": "short_text"}
    raw["phases"][0]["fields"] = [done]
    before = losses(rate(raw))
    raw["rules"] = [move_rule("4", "field_updated", fields=["201"])]
    assert before.keys() == {"ownership.handoffs"}
    assert losses(rate(raw)) == before


@pytest.mark.unit
def test_number_with_two_readings_makes_the_result_partial() -> None:
    raw = reference()
    raw["rules"] = raw["rules"][:1]
    raw["rules"][0]["condition"]["any_of"][0][0]["value"] = "5.000"
    assert rate(raw)["status"] == "partial"


@pytest.mark.unit
def test_many_alternatives_are_compared_quickly() -> None:
    raw = reference()
    raw["rules"] = raw["rules"][:2]
    for item in raw["rules"]:
        item["condition"]["any_of"] = [
            [{"field": "103", "operation": "not_equals", "value": str(n)}]
            for n in range(3000)
        ]
    started = time.perf_counter()
    result = rate(raw)
    assert time.perf_counter() - started < 5
    assert "rules.no_conflicts" in losses(result)


@pytest.mark.unit
@pytest.mark.parametrize("place", ["phase", "field rule", "field rule test"])
def test_credential_in_any_text_is_critical_and_hidden(place: str) -> None:
    raw = reference()
    test = {"field": "201", "operation": "not_equals", "value": "x"}
    hidden = {"name": "hide", "actions": [{"field": "202", "show": True}]}
    if place == "phase":
        raw["phases"][2] |= {"name": SECRET, "description": ""}
    elif place == "field rule":
        raw["field_rules"] = [hidden | {"name": SECRET}]
    else:
        condition = {"any_of": [[test | {"value": SECRET}]]}
        raw["field_rules"] = [hidden | {"condition": condition}]
    result = rate(raw)
    assert result["quality"]["score"] <= 49
    assert "abcdefghijkl" not in json.dumps(result)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("password=SuperSecret", True),  # pragma: allowlist secret
        ("Senha: SuperSecret", True),  # pragma: allowlist secret
        ("Password: required", False),
        ("Senha: obrigatória para todos", False),
        ("The token is important here", False),
        ("password=<your-password>", False),
        ("password=ValidxxxxPass123", True),  # pragma: allowlist secret
        ("ghp_xxxxxxxxxxxxxxxxxxxxxxxx", False),
        ('{"password":"ExamplePass123!"}', True),  # pragma: allowlist secret
        ("senha = 'ExamplePass123!'", True),  # pragma: allowlist secret
        ("api_key=abcd1234********wxyz7890", False),
        ('password="A1!b2@C3"', True),  # pragma: allowlist secret
        ("password=[your-password]", False),
        ("password=--------", False),
        ("password=11111111", True),  # pragma: allowlist secret
        ("password=aaaaaaaa", True),  # pragma: allowlist secret
        ("password=(Abcd1234!)", True),  # pragma: allowlist secret
        ("password=<Abcd1234!", True),  # pragma: allowlist secret
        ("password=(your-password)", False),
        ("token=abababab1", True),  # pragma: allowlist secret
        ("token=xxxxxxxxxxxx", False),
        ("token: ********1234", False),
    ],
)
def test_has_secret(text: str, expected: bool) -> None:
    assert has_secret(text) is expected


@pytest.mark.unit
def test_blank_and_a_value_exclude_each_other() -> None:
    raw = reference()
    tests = [("201", "blank", ""), ("201", "equals", "Approved")]
    raw["rules"][2] |= {"condition": move_rule("3", tests=tests)["condition"]}
    assert "rules.conditions_can_match" in losses(rate(raw))


@pytest.mark.unit
def test_unspecific_trigger_does_not_hide_the_next_stuck_rule() -> None:
    raw = reference()
    stuck = raw["rules"].pop()
    stuck["event"]["fields"] = ["201"]
    anywhere = move_rule("2", "field_updated", fields=["101"])
    raw["rules"] += [anywhere, stuck]
    assert "rules.survives_fill_order" in losses(rate(raw))


@pytest.mark.unit
def test_names_without_letters_are_still_distinct() -> None:
    raw = reference()
    raw["phases"][0]["name"], raw["phases"][2]["name"] = "→", "✓"
    assert "clarity.phase_names" not in losses(rate(raw))


@pytest.mark.unit
def test_unread_rules_could_hide_a_critical_defect() -> None:
    raw = reference()
    raw["gaps"] = [{"area": "agents", "reason": "refused"}]
    quality = rate(raw)["quality"]
    assert quality["low"] <= 49
    assert quality["high"] == 100


@pytest.mark.unit
def test_alias_that_two_fields_share_points_at_none() -> None:
    raw = reference()
    for item in raw["phases"][1]["fields"]:
        item["aliases"] = ["77"]
    rule(raw, "Approved")["event"]["fields"] = ["77"]
    assert "rules.references_exist" in losses(rate(raw))


ARRIVAL = {"kind": "card_moved", "phase": "1"}


def _writes(event: dict[str, Any], field: str = "201") -> dict[str, Any]:
    fill = {"name": f"fill {event}", "event": event, "action": "update_card_field"}
    return fill | {"writes": [{"field": field, "value": "x"}]}


@pytest.mark.unit
@pytest.mark.parametrize(
    "extra",
    [
        {"field_rules": [{"name": "a", "actions": [{"field": "201", "show": True}]}]},
        {"rules": [_writes({"kind": "card_moved", "phase": "2"})]},
        {"rules": [_writes({"kind": "field_updated", "fields": ["201"]})]},
        {"rules": [_writes(ARRIVAL) | {"writes": [{"field": "201", "value": ""}]}]},
    ],
)
def test_nothing_useful_frees_a_blocked_arrival(extra: dict[str, Any]) -> None:
    raw = _two_phases(ARRIVAL, required=True)
    raw["rules"] += extra.pop("rules", [])
    assert rate(raw | extra)["quality"]["score"] <= 49


@pytest.mark.unit
def test_chain_of_rules_can_fill_the_field_in_time() -> None:
    raw = _two_phases(ARRIVAL, required=True)
    first = _writes({"kind": "card_created"}, "101")
    raw["rules"] += [first, _writes({"kind": "field_updated", "fields": ["101"]})]
    assert losses(rate(raw)) == {}


@pytest.mark.unit
@pytest.mark.parametrize(
    "tests",
    [
        [("string_contains", "is ok"), ("string_not_contains", "OK")],
        [("equals", "a"), ("string_contains", "b")],
    ],
)
def test_text_tests_that_exclude_each_other(tests: list[tuple[str, str]]) -> None:
    raw = _two_phases({"kind": "field_updated", "fields": ["201"]})
    named = [("201", *t) for t in tests]
    raw["rules"][0]["condition"] = move_rule("2", tests=named)["condition"]
    result = rate(raw)
    assert "rules.conditions_can_match" in losses(result)
    assert result["quality"]["score"] <= 49


@pytest.mark.unit
def test_many_dead_alternatives_are_all_checked() -> None:
    raw = _two_phases({"kind": "field_updated", "fields": ["201"]})
    raw["rules"][0]["condition"] = {
        "any_of": [
            [
                {"field": "201", "operation": operation, "value": str(n)}
                for operation in ("equals", "not_equals")
            ]
            for n in range(2001)
        ]
    }
    assert rate(raw)["quality"]["score"] <= 49


def _rival_rules(count: int, values: Callable[[int], list[int]]) -> dict[str, Any]:
    raw = reference()
    raw["rules"] = []
    for n in range(count):
        item = move_rule(str(2 + n % 2), "field_updated", fields=["103"])
        item["name"] = f"rule {n}"
        item["condition"]["any_of"] = [
            [{"field": "103", "operation": "equals", "value": str(v)}]
            for v in values(n)
        ]
        raw["rules"].append(item)
    return raw


@pytest.mark.unit
def test_order_of_alternatives_does_not_change_the_result() -> None:
    raw = _rival_rules(2, lambda n: list(range(300 * n, 300 * n + 301)))
    other = json.loads(json.dumps(raw))
    other["rules"][1]["condition"]["any_of"].reverse()
    other["rules"].reverse()
    assert rate(raw) == rate(other)


@pytest.mark.unit
def test_many_rival_rules_are_compared_quickly() -> None:
    raw = _rival_rules(60, lambda n: list(range(n * 100, n * 100 + 45)))
    started = time.perf_counter()
    rate(raw)
    assert time.perf_counter() - started < 8


@pytest.mark.unit
def test_first_phase_that_is_final_is_critical() -> None:
    raw = reference("employee-onboarding")
    for phase in raw["phases"]:
        phase["done"] = True
    result = rate(raw, "employee-onboarding")
    assert result["quality"]["score"] <= 49
    assert "flow.final_phase" in losses(result)


@pytest.mark.unit
def test_pair_of_rules_may_write_the_value_in_another_case() -> None:
    raw = reference()
    first = raw["rules"].pop()
    second = json.loads(json.dumps(first))
    first["event"]["fields"], second["event"]["fields"] = ["201"], ["202"]
    second["name"] += " (reason)"
    second["condition"]["any_of"][0][0]["value"] = "rejected"
    raw["rules"] += [first, second]
    assert losses(rate(raw)) == {}


@pytest.mark.unit
def test_equal_numbers_with_two_readings_are_a_doubt() -> None:
    raw = reference()
    tests = [("103", "equals", "5.000"), ("103", "equals", "5000")]
    raw["rules"][0]["condition"] = move_rule("2", tests=tests)["condition"]
    result = rate(raw)
    assert result["status"] == "partial"
    assert "rules.conditions_can_match" not in losses(result)


@pytest.mark.unit
def test_route_that_depends_on_an_unread_condition_is_a_doubt() -> None:
    raw = _two_phases({"kind": "field_updated", "fields": ["201"]})
    raw["rules"][0]["condition"] = {"readable": False}
    quality = rate(raw)["quality"]
    assert quality["low"] <= 49 < quality["high"]


@pytest.mark.unit
def test_huge_number_is_a_doubt_and_not_a_crash() -> None:
    raw = reference()
    tests = [
        ("103", "number_greater_than", "9" * 100_000),
        ("103", "number_less_than", "1" + "0" * 100_001),
    ]
    raw["rules"][0]["condition"] = move_rule("2", tests=tests)["condition"]
    assert rate(raw)["status"] == "partial"


@pytest.mark.unit
def test_unused_connection_does_not_make_an_automated_phase_manual() -> None:
    raw = reference()
    raw["phases"][1]["moves_to"] = ["1", "3", "4"]
    assert losses(rate(raw)) == {}


@pytest.mark.unit
def test_one_negative_text_test_is_not_a_contradiction() -> None:
    raw = _two_phases({"kind": "field_updated", "fields": ["201"]})
    tests = [("201", "string_not_contains", "draft")]
    raw["rules"][0]["condition"] = move_rule("2", tests=tests)["condition"]
    assert losses(rate(raw)) == {}


@pytest.mark.unit
def test_rule_that_never_matches_does_not_replace_people() -> None:
    raw = _two_phases({"kind": "field_updated", "fields": ["201"]})
    raw["phases"][0]["moves_to"] = ["2"]
    raw["rules"][0]["condition"] = {"never": True}
    assert "ownership.handoffs" in losses(rate(raw))


@pytest.mark.unit
def test_loop_names_only_its_own_phases() -> None:
    raw = reference()
    _loop(raw)
    raw["rules"].append(move_rule("2", phase="1"))
    [found] = [
        check
        for check in rate(raw)["quality"]["dimensions"]["automations"]["findings"]
        if check["check"] == "rules.no_loops"
    ]
    assert found["defects"][0]["where"] == 'phase "Approval", phase "Purchase"'


@pytest.mark.unit
@pytest.mark.parametrize(("required", "stuck"), [(False, True), (True, False)])
def test_copy_of_an_optional_field_may_be_empty(required: bool, stuck: bool) -> None:
    raw = _two_phases({"kind": "card_created"}, required=True)
    raw["start_form"][0]["required"] = required
    copy = _writes({"kind": "card_created"})
    raw["rules"].append(copy | {"writes": [{"field": "201", "value": "%{101}"}]})
    assert (rate(raw)["quality"]["score"] <= 49) is stuck


@pytest.mark.unit
def test_field_rule_that_only_shows_does_not_hide_a_stuck_card() -> None:
    raw = reference()
    notes = {"id": "203", "label": "Notes", "type": "long_text", "required": True}
    raw["phases"][1]["fields"].append(notes)
    before = losses(rate(raw))
    assert "rules.survives_fill_order" in before
    raw["field_rules"] = [{"name": "s", "actions": [{"field": "203", "show": True}]}]
    assert losses(rate(raw)) == before


@pytest.mark.unit
def test_required_field_hidden_for_that_decision_is_not_needed() -> None:
    raw = reference()
    raw["phases"][1]["fields"][1]["required"] = True
    rejected = {"field": "201", "operation": "equals", "value": "Rejected"}
    actions = [{"field": "202", "show": s, "when": s} for s in (True, False)]
    condition = {"any_of": [[rejected]]}
    raw["field_rules"] = [{"name": "r", "condition": condition, "actions": actions}]
    assert losses(rate(raw)) == {}


@pytest.mark.unit
def test_thousands_of_rules_end_quickly_in_a_doubt() -> None:
    raw = _rival_rules(4000, lambda n: [n])
    started = time.perf_counter()
    assert rate(raw)["status"] == "partial"
    assert time.perf_counter() - started < 8


@pytest.mark.unit
def test_rule_that_cannot_match_does_not_reopen_finished_work() -> None:
    raw = reference()
    tests = [("201", "equals", "Rejected"), ("201", "not_equals", "Rejected")]
    raw["rules"].append(move_rule("1", phase="4", tests=tests))
    assert losses(rate(raw)).keys() == {"rules.conditions_can_match"}


APPROVED = ("201", "equals", "Approved")


def _condition(*tests: tuple[str, str, str]) -> dict[str, Any]:
    keys = ("field", "operation", "value")
    return {"any_of": [[dict(zip(keys, t, strict=True)) for t in tests]]}


def _extra_field(
    raw: dict[str, Any], shown_if: tuple[str, str, str] | None = None, when: bool = True
) -> None:
    """A required field "203" in Approval, which a field rule may show or hide."""
    item = {"id": "203", "label": "Reference", "type": "short_text", "required": True}
    raw["phases"][1]["fields"].append(item)
    if shown_if:
        actions = [
            {"field": "203", "show": s is when, "when": s} for s in (True, False)
        ]
        shown = {"name": "s", "condition": _condition(shown_if), "actions": actions}
        raw["field_rules"] = [*raw.get("field_rules", []), shown]


@pytest.mark.unit
@pytest.mark.parametrize("required", [False, True])
def test_copy_of_a_field_from_a_later_phase_is_empty(required: bool) -> None:
    raw = _two_phases({"kind": "card_created"}, required=True)
    later = {"id": "202", "label": "Later", "type": "short_text", "required": required}
    raw["phases"][1]["fields"] = [later]
    copy = _writes({"kind": "card_created"})
    raw["rules"].append(copy | {"writes": [{"field": "201", "value": "%{202}"}]})
    assert rate(raw)["quality"]["score"] <= 49


@pytest.mark.unit
def test_order_of_contradictory_tests_does_not_change_the_score() -> None:
    results = []
    for tests in ([APPROVED, REJECTED], [REJECTED, APPROVED]):
        raw = reference()
        _extra_field(raw, APPROVED)
        rule(raw, "Approved")["condition"] = _condition(*tests)
        results.append(rate(raw))
    assert results[0] == results[1]


REJECTED = ("201", "equals", "Rejected")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("shown_if", "when", "stuck"),
    [
        (("104", "equals", "IT"), True, True),
        (("104", "equals", "IT"), False, True),
        (("103", "number_greater_than", "5000"), True, True),
        (REJECTED, True, False),
        (APPROVED, False, False),
        (("201", "not_equals", "Approved"), True, False),
    ],
)
def test_field_that_only_some_cards_show_can_block_them(
    shown_if: tuple[str, str, str], when: bool, stuck: bool
) -> None:
    raw = reference()
    raw["rules"] = [r for r in raw["rules"] if not r["name"].startswith("Rejected")]
    raw["phases"][1]["moves_to"] = ["1", "3", "4"]
    _extra_field(raw, shown_if, when)
    result = rate(raw)
    assert ("rules.survives_fill_order" in losses(result)) is stuck
    assert result["status"] == "complete"


@pytest.mark.unit
def test_field_that_a_rule_fills_on_arrival_does_not_need_a_trigger() -> None:
    raw = reference()
    _extra_field(raw)
    assert "rules.survives_fill_order" in losses(rate(raw))
    raw["rules"].append(_writes({"kind": "card_moved", "phase": "2"}, "203"))
    assert losses(rate(raw)) == {}


@pytest.mark.unit
def test_default_decision_does_not_hide_a_missing_trigger() -> None:
    raw = reference()
    rule(raw, "Rejected")["event"]["fields"] = ["202"]
    before = losses(rate(raw))
    assert "rules.survives_fill_order" in before
    raw["rules"].append(_writes({"kind": "card_moved", "phase": "2"}))
    assert "rules.survives_fill_order" in losses(rate(raw))


@pytest.mark.unit
def test_trigger_with_an_unknown_text_id_is_critical() -> None:
    raw = reference()
    rule(raw, "Approved")["event"]["fields"] = ["missing-field"]
    assert "rules.references_exist" in losses(rate(raw))
    assert rate(raw)["quality"]["score"] <= 49


@pytest.mark.unit
def test_rule_for_every_phase_also_reopens_finished_work() -> None:
    raw = reference()
    raw["rules"].append(move_rule("1", tests=[("301", "present", "")]))
    assert "flow.final_stays_final" in losses(rate(raw))


@pytest.mark.unit
def test_rules_with_many_alternatives_end_quickly() -> None:
    raw = reference()
    raw["rules"] = []
    for n in range(280):
        tests = [("103", "equals", str(n * 1000 + k)) for k in range(300)]
        item = move_rule(str(2 + n % 2), "field_updated", fields=["103"])
        groups = [_condition(t)["any_of"][0] for t in tests]
        raw["rules"].append(item | {"name": str(n), "condition": {"any_of": groups}})
    started = time.perf_counter()
    assert rate(raw)["status"] == "partial"
    assert time.perf_counter() - started < 15


@pytest.mark.unit
@pytest.mark.parametrize("empty", [("equals", ""), ("blank", "")])
def test_hidden_field_cannot_block_the_route_that_hides_it(
    empty: tuple[str, str],
) -> None:
    raw = reference()
    _extra_field(raw, ("204", *empty), when=False)
    project = {"id": "204", "label": "Project code", "type": "short_text"}
    raw["phases"][1]["fields"].append(project)
    plain = rule(raw, "Approved")
    plain["condition"] = _condition(APPROVED, ("204", *empty))
    plain["event"]["fields"] = ["201", "204"]
    other = {"name": "Approved project", "event": {"kind": "field_updated"}}
    other["event"]["fields"] = ["201", "203", "204"]
    tests = _condition(APPROVED, ("204", "present", ""))
    raw["rules"].append(plain | other | {"condition": tests})
    assert losses(rate(raw, "purchase-approval")) == {}
