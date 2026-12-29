from __future__ import annotations

from typing import Any

import pytest
from process_benchmark_support import losses, move_rule, rate, reference, verdicts

from process_benchmark.conditions import evaluate, opposite
from process_benchmark.model import ProcessModel
from process_benchmark.snapshot import Condition, Expression, parse_snapshot
from process_benchmark.visibility import when_visible

BLANK = Condition(groups=((Expression("104", "blank", ""),),))


def _hide(field: str, operation: str, when: bool = True) -> dict[str, Any]:
    test = {"field": "104", "operation": operation, "value": ""}
    action = {"field": field, "show": False, "when": when}
    return {"name": "h", "condition": {"any_of": [[test]]}, "actions": [action]}


@pytest.mark.unit
@pytest.mark.parametrize("operation", ["equals", "not_equals", "blank", "present"])
@pytest.mark.parametrize("value", [None, "", "IT"])
def test_condition_and_its_opposite_never_agree(
    operation: str, value: str | None
) -> None:
    model = ProcessModel(parse_snapshot(reference()))
    condition = Condition(groups=((Expression("104", operation, ""),),))
    other = opposite(condition)
    assert other is not None
    result = evaluate(condition, model, {"104": value})
    assert result is (bool(value) is (operation in ("not_equals", "present")))
    assert evaluate(other, model, {"104": value}) is not result


@pytest.mark.unit
@pytest.mark.parametrize("when", [True, False])
def test_field_stays_visible_when_no_action_covers_the_result(when: bool) -> None:
    raw = reference()
    raw["field_rules"] = [_hide("105", "blank", when)]
    model = ProcessModel(parse_snapshot(raw))
    field = model.fields["105"]
    hidden = BLANK if when else opposite(BLANK)
    assert when_visible(field, model, False) == hidden
    assert when_visible(field, model, True) == opposite(hidden)


@pytest.mark.unit
def test_form_that_hides_a_field_while_an_optional_one_is_empty_fails() -> None:
    raw = reference()
    raw["start_form"].append({"id": "106", "label": "Notes", "type": "short_text"})
    hide = _hide("104", "blank")
    hide["condition"]["any_of"] = [
        [
            {"field": "106", "operation": "blank", "value": ""},
            {"field": "102", "operation": "equals", "value": "7"},
        ]
    ]
    raw["field_rules"] = [hide]
    assert verdicts(rate(raw, "purchase-approval")) == {"form-fields": "fail"}


@pytest.mark.unit
@pytest.mark.parametrize(("source", "filled"), [("title", True), ("999", False)])
def test_copy_of_a_card_attribute_fills_the_field(source: str, filled: bool) -> None:
    raw = reference()
    raw["phases"][1]["fields"][1]["required"] = True
    raw["rules"] = [r for r in raw["rules"] if not r["name"].startswith("Rejected")]
    writer = move_rule("2", phase="2") | {"action": "update_card_field"}
    writer["moves_to"] = []
    writer["writes"] = [{"field": "202", "value": f"%{{{source}}}"}]
    raw["rules"].append(writer)
    assert ("rules.survives_fill_order" not in losses(rate(raw))) is filled


@pytest.mark.unit
@pytest.mark.parametrize("external", [True, False])
def test_field_of_another_pipe_is_not_a_missing_field(external: bool) -> None:
    raw = reference()
    writer = move_rule("4", phase="4") | {"action": "update_card_field"}
    writer |= {"moves_to": [], "external": external}
    writer["writes"] = [{"field": "999", "value": "x"}]
    raw["rules"].append(writer)
    assert ("rules.references_exist" not in losses(rate(raw))) is external
