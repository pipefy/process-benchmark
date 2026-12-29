from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from process_benchmark_support import (
    SCENARIOS,
    losses,
    move_rule,
    rate,
    reference,
    rule,
    verdicts,
)

from process_benchmark.model import ProcessModel
from process_benchmark.resources import load_scenario, scenario_text
from process_benchmark.scenario import TEST_KINDS, ScenarioError
from process_benchmark.simulator import CardRun, Status
from process_benchmark.snapshot import parse_snapshot

PURCHASE = "purchase-approval"
Change = Callable[[dict[str, Any]], None]


def _at_limit_goes_to_approval(raw: dict[str, Any]) -> None:
    rule(raw, "New request above")["condition"]["any_of"][0][0]["value"] = "4999.99"
    rule(raw, "New request up")["condition"]["any_of"][0][0]["value"] = "5000"


def _reject_without_reason(raw: dict[str, Any]) -> None:
    rule(raw, "Rejected")["condition"]["any_of"][0].pop()


def _decision_only_trigger(raw: dict[str, Any]) -> None:
    rule(raw, "Rejected")["event"]["fields"] = ["201"]


def _inactive(raw: dict[str, Any]) -> None:
    rule(raw, "Approved")["active"] = False


def _agent(raw: dict[str, Any]) -> None:
    raw["rules"].append(
        {
            "name": "Helper / Summarize",
            "event": {"kind": "card_moved", "phase": "4"},
            "action": "ai_agent",
            "by_agent": True,
        }
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("change", "failed", "capped"),
    [
        (_at_limit_goes_to_approval, {"at-limit"}, True),
        (_reject_without_reason, {"rejected-no-reason"}, False),
        (_decision_only_trigger, {"rejected-reason-last"}, False),
        (_inactive, {"approved"}, True),
        (_agent, {"only-asked-actions"}, False),
    ],
)
def test_defect_fails_its_acceptance_test(
    change: Callable[[dict[str, Any]], None], failed: set[str], capped: bool
) -> None:
    raw = reference()
    change(raw)
    result = rate(raw, PURCHASE)
    assert verdicts(result) == dict.fromkeys(failed, "fail")
    assert result["benchmark"]["capped"] is capped
    assert (result["benchmark"]["score"] <= 59) is capped


@pytest.mark.unit
def test_required_reason_blocks_the_approval_and_is_reported() -> None:
    raw = reference()
    raw["phases"][1]["fields"][1]["required"] = True
    assert verdicts(rate(raw, PURCHASE)) == {"approved": "fail"}


@pytest.mark.unit
def test_required_reason_that_only_a_rejection_shows_is_accepted() -> None:
    raw = reference()
    raw["phases"][1]["fields"][1]["required"] = True
    test = {"field": "201", "operation": "equals", "value": "Rejected"}
    raw["field_rules"] = [
        {
            "name": "Reason only for a rejection",
            "condition": {"any_of": [[test]]},
            "actions": [
                {"field": "202", "show": True, "when": True},
                {"field": "202", "show": False, "when": False},
            ],
        }
    ]
    result = rate(raw, PURCHASE)
    assert verdicts(result) == {}
    assert result["benchmark"]["score"] == 100.0


@pytest.mark.unit
def test_names_in_portuguese_bind_to_the_same_roles() -> None:
    raw = reference()
    names = ("Solicitação", "Aprovação", "Compra", "Recebido")
    for phase, name in zip(raw["phases"], names, strict=True):
        phase["name"] = name
    raw["start_form"][2]["label"] = "Valor da compra"
    decision, reason = raw["phases"][1]["fields"]
    decision.update(label="Decisão do diretor", options=["Aprovado", "Reprovado"])
    reason["label"] = "Motivo da reprovação"
    rule(raw, "Approved")["condition"]["any_of"][0][0]["value"] = "Aprovado"
    rule(raw, "Rejected")["condition"]["any_of"][0][0]["value"] = "Reprovado"
    assert verdicts(rate(raw, PURCHASE)) == {}


@pytest.mark.unit
def test_phase_with_an_unknown_name_fails_until_bindings_name_it() -> None:
    raw = reference()
    raw["phases"][3]["name"] = "Finished"
    result = rate(raw, PURCHASE)
    assert result["status"] == "complete"
    failed = {"received-by-hand", "final-phases", "phases-in-order"}
    assert set(verdicts(result)) == failed
    bound = rate(raw, PURCHASE, {"phases": {"received": "3"}})
    assert verdicts(bound) == {}


@pytest.mark.unit
def test_two_equal_candidates_need_a_bindings_file() -> None:
    raw = reference()
    raw["phases"][1]["fields"][1]["label"] = "Text A"
    raw["phases"][1]["fields"].append(
        {"id": "203", "label": "Text B", "type": "long_text"}
    )
    unclear = rate(raw, PURCHASE)
    assert unclear["status"] == "partial"
    assert unclear["benchmark"]["low"] < unclear["benchmark"]["high"]
    bound = rate(raw, PURCHASE, {"fields": {"reason": "1"}})
    assert bound["benchmark"]["score"] == 100.0
    assert bound["input_sha256"] != unclear["input_sha256"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "bindings",
    [
        [],
        {"phases": []},
        {"other": {}},
        {"phases": {"approval": "77"}},
        {"phases": {"approval": 1}},
        {"phases": {"approval": "\u0662"}},
        {"phases": {"nobody": "1"}},
        {"options": {"reason": {"approve": "0"}}},
        {"options": {"decision": {"maybe": "0"}}},
        {"options": {"decision": {"reject": "9"}}},
        {"fields": {"reason": "77"}},
        {"fields": {"nobody": "0"}},
    ],
)
def test_wrong_bindings_are_refused(bindings: dict[str, Any]) -> None:
    with pytest.raises(ScenarioError):
        rate(reference(), PURCHASE, bindings)


@pytest.mark.unit
@pytest.mark.parametrize("name", SCENARIOS)
def test_scenario_is_complete(name: str) -> None:
    scenario = load_scenario(name)
    assert sum(t["points"] for t in scenario["tests"]) == 100
    assert {t["kind"] for t in scenario["tests"]} <= TEST_KINDS
    assert len({t["id"] for t in scenario["tests"]}) == len(scenario["tests"])
    for lang in ("en", "pt-BR"):
        assert scenario_text(name, f"request.{lang}.md").startswith("# ")


def _run(raw: dict[str, Any]) -> CardRun:
    return CardRun(ProcessModel(parse_snapshot(raw)))


@pytest.mark.unit
def test_new_card_enters_the_first_phase_without_a_field_update() -> None:
    raw = reference()
    raw["rules"] = [
        move_rule("2", phase="1"),
        move_rule("4", "field_updated", fields=["103"]),
    ]
    run = _run(raw)
    run.create({"103": "1.00"})
    assert run.visited == ["1", "2"]


@pytest.mark.unit
def test_blocked_rule_does_not_try_again() -> None:
    raw = reference()
    run = _run(raw)
    raw["phases"][1]["fields"].append(
        {"id": "203", "label": "Budget", "type": "short_text", "required": True}
    )
    run = _run(raw)
    run.create({"103": "6000.00"})
    run.fill("201", "Approved")
    run.fill("203", "ok")
    assert run.phase == "2"
    assert run.move("3") is Status.OK


@pytest.mark.unit
def test_move_back_ignores_required_fields_and_people_need_a_connection() -> None:
    raw = reference()
    run = _run(raw)
    run.create({"103": "6000.00"})
    assert run.move("3") is Status.REFUSED
    assert run.move("4") is Status.REFUSED
    assert run.move("1") is Status.OK


@pytest.mark.unit
def test_rule_writes_trigger_other_rules() -> None:
    raw = reference()
    raw["rules"].append(
        {
            "name": "Approve cheap ones",
            "event": {"kind": "card_moved", "phase": "2"},
            "action": "update_card_field",
            "writes": [{"field": "201", "value": "approved"}],
        }
    )
    run = _run(raw)
    run.create({"103": "6000.00"})
    assert run.visited == ["1", "2", "3"]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("rules", "status"),
    [
        ([move_rule("2", phase="1"), move_rule("3", phase="1")], Status.AMBIGUOUS),
        ([move_rule("2", phase="1"), move_rule("1", phase="2")], Status.ENDLESS),
        ([move_rule("2", phase="1") | {"by_agent": True}], Status.UNKNOWN),
        ([move_rule("2", tests=[("created_at", "present", "")])], Status.UNKNOWN),
        ([move_rule("2") | {"external": True}], Status.OK),
    ],
)
def test_simulator_says_when_the_result_is_not_one_phase(
    rules: list[dict[str, Any]], status: Status
) -> None:
    raw = reference()
    raw["rules"] = rules
    assert _run(raw).create({}) is status


@pytest.mark.unit
def test_two_different_writes_leave_the_field_unknown() -> None:
    raw = reference()
    raw["rules"] = [
        {
            "name": value,
            "event": {"kind": "card_created"},
            "action": "update_card_field",
            "writes": [{"field": "202", "value": value}],
        }
        for value in ("one", "two")
    ]
    raw["rules"].append(
        move_rule("2", "field_updated", [("202", "equals", "one")], fields=["202"])
    )
    assert _run(raw).create({}) is Status.UNKNOWN
    raw["rules"][1]["writes"][0]["value"] = "one"
    run = _run(raw)
    assert (run.create({}), run.phase) == (Status.OK, "2")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("options", "clear"),
    [
        (["Approved", "Rejected"], True),
        (["Approved", "Send back"], True),
        (["Yes", "No"], True),
        (["Path A", "Path B"], False),
        (["Approved", "Send back", "Hold"], False),
        (["Approved", "Approve with changes", "Rejected"], True),
    ],
)
def test_option_roles(options: list[str], clear: bool) -> None:
    raw = reference()
    raw["phases"][1]["fields"][0]["options"] = options
    reject = next((o for o in options if o in {"Rejected", "No"}), options[1])
    rule(raw, "Approved")["condition"]["any_of"][0][0]["value"] = options[0]
    rule(raw, "Rejected")["condition"]["any_of"][0][0]["value"] = reject
    assert (rate(raw, PURCHASE)["status"] == "complete") is clear


@pytest.mark.unit
def test_bindings_can_name_an_option() -> None:
    raw = reference()
    raw["phases"][1]["fields"][0]["options"] = ["Path A", "Path B"]
    rule(raw, "Approved")["condition"]["any_of"][0][0]["value"] = "Path B"
    rule(raw, "Rejected")["condition"]["any_of"][0][0]["value"] = "Path A"
    names = {"options": {"decision": {"approve": "1", "reject": "0"}}}
    assert rate(raw, PURCHASE)["status"] == "partial"
    assert rate(raw, PURCHASE, names)["benchmark"]["score"] == 100.0


@pytest.mark.unit
def test_required_choice_is_filled_with_an_option() -> None:
    raw = reference()
    raw["start_form"].append(
        {"id": "106", "label": "Area", "type": "select", "required": True}
        | {"options": ["Sales", "Support"]}
    )
    raw["rules"][1]["condition"]["any_of"][0].append(
        {"field": "106", "operation": "equals", "value": "Sales"}
    )
    assert verdicts(rate(raw, PURCHASE)) == {}


def _minimal_purchase(raw: dict[str, Any]) -> None:
    raw["start_form"] = [f for f in raw["start_form"] if f["id"] == "103"]
    raw["title_field"] = "103"
    raw["phases"][2]["fields"] = []
    raw["phases"][0]["moves_to"] = []


def _optional_form_field(raw: dict[str, Any]) -> None:
    raw["start_form"][3]["required"] = False


def _phases_out_of_order(raw: dict[str, Any]) -> None:
    raw["phases"][2], raw["phases"][3] = raw["phases"][3], raw["phases"][2]


def _action(name: str) -> Change:
    def change(raw: dict[str, Any]) -> None:
        event = {"kind": "card_moved", "phase": "4"}
        raw["rules"].append({"name": "extra", "event": event, "action": name})

    return change


@pytest.mark.unit
@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (
            _minimal_purchase,
            dict.fromkeys(
                ("corrected-by-hand", "form-fields", "purchase-fields"), "fail"
            ),
        ),
        (_optional_form_field, {"form-fields": "fail"}),
        (_phases_out_of_order, {"phases-in-order": "fail"}),
        (_action("send_inbox_email"), {"only-asked-actions": "fail"}),
        (_action("generate_with_ai"), {"only-asked-actions": "fail"}),
        (_action("create_connected_card"), {}),
        (_action("brand_new_action"), {"only-asked-actions": "unknown"}),
    ],
)
def test_each_requirement_of_the_purchase_request_counts(
    change: Change, expected: dict[str, str]
) -> None:
    raw = reference()
    change(raw)
    assert verdicts(rate(raw, PURCHASE)) == expected


@pytest.mark.unit
def test_onboarding_forbids_automatic_moves_and_missing_fields() -> None:
    raw = reference("employee-onboarding")
    raw["start_form"] = [f for f in raw["start_form"] if f["label"] == "Start date"]
    raw["title_field"] = raw["start_form"][0]["id"]
    raw["rules"] = [move_rule("4", phase="3")]
    failed = verdicts(rate(raw, "employee-onboarding"))
    assert {"form-fields", "only-asked-actions"} <= failed.keys()


@pytest.mark.unit
def test_bindings_can_say_that_a_part_is_missing() -> None:
    raw = reference()
    raw["phases"][2]["fields"][0]["label"] = "Company"
    name = "purchase-fields"
    assert verdicts(rate(raw, PURCHASE)) == {name: "unknown"}
    assert verdicts(rate(raw, PURCHASE, {"fields": {"supplier": "0"}})) == {}
    gone = rate(raw, PURCHASE, {"fields": {"supplier": None}})
    assert verdicts(gone) == {name: "fail"}


@pytest.mark.unit
def test_two_fields_that_fit_the_same_question_are_not_a_doubt() -> None:
    raw = reference("expense-reimbursement")
    raw["start_form"][0]["label"] = "Categoria da despesa"
    extra = {"id": "106", "label": "Descrição", "type": "long_text"}
    raw["start_form"].insert(0, extra)
    assert verdicts(rate(raw, "expense-reimbursement")) == {}


@pytest.mark.unit
def test_two_phases_that_fit_a_role_equally_are_a_doubt() -> None:
    raw = reference()
    raw["phases"][1]["name"] = "Approval A"
    raw["phases"][3]["name"] = "Approval B"
    result = rate(raw, PURCHASE)
    assert verdicts(result)["above-limit"] == "unknown"
    assert verdicts(result)["final-phases"] == "fail"


@pytest.mark.unit
@pytest.mark.parametrize(
    "bindings",
    [
        {"fields": dict.fromkeys(("employee", "job", "manager_email"), "0")},
        {"phases": {"documents": "1", "it": "1"}},
    ],
)
def test_bindings_cannot_reuse_or_misuse_a_part(bindings: dict[str, Any]) -> None:
    name = "employee-onboarding"
    with pytest.raises(ScenarioError):
        rate(reference(name), name, bindings)


@pytest.mark.unit
def test_bindings_refuse_a_field_that_cannot_hold_the_value() -> None:
    with pytest.raises(ScenarioError):
        rate(reference(), PURCHASE, {"fields": {"amount": "0"}})


@pytest.mark.unit
def test_work_phase_that_is_final_fails() -> None:
    raw = reference("employee-onboarding")
    raw["phases"][2]["done"] = True
    result = verdicts(rate(raw, "employee-onboarding"))
    assert result == {"final-phases": "fail"}


@pytest.mark.unit
def test_hidden_form_does_not_ask_for_anything() -> None:
    raw = reference("employee-onboarding")
    hide = [{"field": f["id"], "show": False} for f in raw["start_form"]]
    raw["field_rules"] = [{"name": "hide", "actions": hide}]
    result = rate(raw, "employee-onboarding")
    assert verdicts(result)["form-fields"] == "fail"
    assert "data.intake_form" in losses(result)


@pytest.mark.unit
def test_reason_that_shows_only_after_a_rejection_is_fine() -> None:
    raw = reference()
    rejected = {"field": "201", "operation": "equals", "value": "Rejected"}
    actions = [{"field": "202", "show": s, "when": s} for s in (True, False)]
    condition = {"any_of": [[rejected]]}
    raw["field_rules"] = [{"name": "r", "condition": condition, "actions": actions}]
    raw["phases"][1]["fields"][1]["required"] = True
    assert verdicts(rate(raw, PURCHASE)) == {}


@pytest.mark.unit
@pytest.mark.parametrize(("area", "doubt"), [("rules", False), ("field_rules", True)])
def test_gap_affects_only_the_tests_that_read_it(area: str, doubt: bool) -> None:
    raw = reference() | {"gaps": [{"area": area, "reason": "x"}]}
    result = verdicts(rate(raw, PURCHASE))
    assert ("form-fields" in result) is doubt
    assert "final-phases" not in result
    assert result["above-limit"] == "unknown"


@pytest.mark.unit
def test_field_that_an_answer_reveals_is_filled_too() -> None:
    raw = reference("employee-onboarding")
    checked = {"id": "201", "label": "Document checked", "type": "select"}
    number = {"id": "202", "label": "Document number", "type": "short_text"}
    raw["phases"][0]["fields"] = [
        checked | {"options": ["Yes"], "required": True},
        number | {"required": True},
    ]
    yes = {"any_of": [[{"field": "201", "operation": "equals", "value": "Yes"}]]}
    actions = [{"field": "202", "show": s, "when": s} for s in (True, False)]
    raw["field_rules"] = [{"name": "r", "condition": yes, "actions": actions}]
    assert verdicts(rate(raw, "employee-onboarding")) == {}


@pytest.mark.unit
def test_form_that_hides_a_needed_field_for_some_requests_fails() -> None:
    raw = reference()
    big = {"field": "103", "operation": "number_greater_than", "value": "5000"}
    hide = {"name": "h", "actions": [{"field": "104", "show": False}]}
    raw["field_rules"] = [hide | {"condition": {"any_of": [[big]]}}]
    assert verdicts(rate(raw, PURCHASE)) == {"form-fields": "fail"}


def _shown(field: str, test: tuple[str, str, str], show: bool = True) -> dict[str, Any]:
    keys = ("field", "operation", "value")
    condition = {"any_of": [[dict(zip(keys, test, strict=True))]]}
    actions = [{"field": field, "show": s is show, "when": s} for s in (True, False)]
    return {"name": f"show {field}", "condition": condition, "actions": actions}


@pytest.mark.unit
def test_decision_that_reveals_a_required_field_still_passes() -> None:
    raw = reference()
    item = {"id": "203", "label": "Budget code", "type": "short_text"}
    raw["phases"][1]["fields"].append(item | {"required": True})
    raw["field_rules"] = [_shown("203", ("201", "equals", "Approved"))]
    rule(raw, "Approved")["event"]["fields"].append("203")
    assert verdicts(rate(raw, PURCHASE)) == {}


@pytest.mark.unit
def test_revealed_reason_stays_empty_when_the_test_leaves_it_out() -> None:
    raw = reference()
    raw["phases"][1]["fields"][1]["required"] = True
    raw["field_rules"] = [_shown("202", ("201", "equals", "Rejected"))]
    assert verdicts(rate(raw, PURCHASE)) == {}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("test", "show", "fails"),
    [
        (("104", "equals", "IT"), False, True),
        (("104", "equals", "IT"), True, True),
        (("104", "present", ""), True, False),
        (("104", "blank", ""), False, False),
    ],
)
def test_needed_field_that_the_form_hides(
    test: tuple[str, str, str], show: bool, fails: bool
) -> None:
    """A field that appears after another required answer is still always asked."""
    raw = reference()
    raw["field_rules"] = [_shown("101", test, show)]
    expected = {"form-fields": "fail"} if fails else {}
    assert verdicts(rate(raw, PURCHASE)) == expected


@pytest.mark.unit
@pytest.mark.parametrize("revealed", [True, False])
def test_rule_that_clears_a_required_field_does_not_run_forever(revealed: bool) -> None:
    raw = reference()
    item = {"id": "203", "label": "Budget code", "type": "short_text"}
    raw["phases"][1]["fields"].append(item | {"required": True})
    if revealed:
        raw["field_rules"] = [_shown("203", ("201", "equals", "Approved"))]
    rule(raw, "Approved")["event"]["fields"].append("203")
    clear = move_rule("1", "field_updated", [("203", "present", "")], fields=["203"])
    clear |= {"moves_to": [], "writes": [{"field": "203", "value": ""}]}
    raw["rules"].append(clear | {"action": "update_card_field"})
    assert verdicts(rate(raw, PURCHASE))["approved"] in {"fail", "unknown"}


@pytest.mark.unit
@pytest.mark.parametrize("revealed", [True, False])
def test_person_fills_again_what_another_answer_cleared(revealed: bool) -> None:
    raw = reference()
    for key, label in (("203", "Budget code"), ("204", "Project")):
        item = {"id": key, "label": label, "type": "short_text", "required": True}
        raw["phases"][1]["fields"].append(item)
        rule(raw, "Approved")["event"]["fields"].append(key)
    if revealed:
        raw["field_rules"] = [
            _shown(key, ("201", "equals", "Approved")) for key in ("203", "204")
        ]
    clear = move_rule("1", "field_updated", fields=["204"])
    clear |= {"moves_to": [], "writes": [{"field": "203", "value": ""}]}
    raw["rules"].append(clear | {"action": "update_card_field"})
    assert "approved" not in verdicts(rate(raw, PURCHASE))
