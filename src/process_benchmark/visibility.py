"""Which required fields a person must fill before a card can move forward."""

from __future__ import annotations

from collections.abc import Mapping

from process_benchmark.conditions import UNKNOWN, Value, evaluate
from process_benchmark.model import ProcessModel
from process_benchmark.snapshot import Field


def is_visible(
    field: Field, model: ProcessModel, values: Mapping[str, Value]
) -> bool | None:
    """Apply the field rules in order. The last rule that names the field wins."""
    visible: bool | None = True
    for rule in model.snapshot.field_rules:
        actions = [a for a in rule.actions if model.field(a.field) is field]
        if not actions:
            continue
        outcome = evaluate(rule.condition, model, values)
        after = set()
        for result in (True, False) if outcome is None else (outcome,):
            shown = visible
            for action in actions:
                if action.when == result:
                    shown = action.show
            after.add(shown)
        visible = after.pop() if len(after) == 1 else None
    return visible


def missing_required(
    place: str, model: ProcessModel, values: Mapping[str, Value]
) -> tuple[list[Field], bool]:
    """Blank required fields of a phase or form, and whether that list is certain."""
    missing, certain = [], True
    for field in model.fields_at(place):
        if not field.required or values.get(field.id):
            continue
        visible = is_visible(field, model, values)
        if visible is None:
            certain = False
        elif visible:
            missing.append(field)
    return missing, certain


def is_always_hidden(field: Field, model: ProcessModel) -> bool:
    values = dict.fromkeys(model.fields, UNKNOWN)
    return is_visible(field, model, values) is False
