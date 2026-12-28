"""Conditions: evaluate one, and decide whether two can hold at the same time.

The contract (operators, OR of AND groups) is the one in
``docs/mcp/tools/automations-and-ai.md`` of the Pipefy AI toolkit. Every answer has
three values: True, False, or None when the static data cannot tell.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from itertools import product
from typing import Any

from process_benchmark.model import ProcessModel
from process_benchmark.snapshot import (
    CHOICE_TYPES,
    MULTI_VALUE_TYPES,
    Condition,
    Expression,
    Field,
)
from process_benchmark.text import clean, parse_number

NUMBER_TYPES = frozenset({"currency", "number"})
_NUMERIC = frozenset({"number_greater_than", "number_less_than"})
_KNOWN = _NUMERIC | {"equals", "not_equals", "present", "blank"}
_KNOWN |= {"string_contains", "string_not_contains"}
DATE_OPERATIONS = frozenset(
    {"date_is_today", "date_is_yesterday", "date_in_current_week", "date_in_last_week"}
    | {"date_in_current_month", "date_in_last_month", "date_in_current_year"}
    | {"date_in_last_year", "date_is", "date_is_after", "date_is_before"}
)
OPERATIONS = _KNOWN | DATE_OPERATIONS
MAX_COMBINATIONS = 50_000


class Unknown:
    """A field value that something outside the static model wrote."""


UNKNOWN = Unknown()
Value = str | Unknown | None


def same_text(left: str, right: str) -> bool:
    return clean(left).casefold() == clean(right).casefold()


def _equals(field: Field | None, value: str, expected: str) -> bool | None:
    if not expected:
        return False  # The value is not blank here.
    if field is not None and field.type in NUMBER_TYPES:
        left, right = parse_number(value), parse_number(expected)
        if left is not None and right is not None:
            return left == right
        return True if same_text(value, expected) else None
    return same_text(value, expected)


def _test(expression: Expression, field: Field | None, value: Value) -> bool | None:
    operation, expected = expression.operation, expression.value
    if operation not in OPERATIONS or isinstance(value, Unknown):
        return None
    blank = value is None or not value.strip()
    if operation == "blank":
        return blank
    if operation == "present":
        return not blank
    if value is None or blank:
        if operation == "equals":
            return not expected
        if operation == "not_equals":
            return bool(expected)
        return operation == "string_not_contains"
    if operation in DATE_OPERATIONS:
        return None
    if operation in _NUMERIC:
        left, right = parse_number(value), parse_number(expected)
        if left is None or right is None:
            return None
        return left > right if operation == "number_greater_than" else left < right
    if operation in {"equals", "not_equals"}:
        equal = _equals(field, value, expected)
        return None if equal is None else equal == (operation == "equals")
    found = clean(expected).casefold() in clean(value).casefold()
    return found == (operation == "string_contains")


def _all(results: Iterable[bool | None]) -> bool | None:
    seen = list(results)
    if False in seen:
        return False
    return None if None in seen else True


def evaluate(
    condition: Condition, model: ProcessModel, values: Mapping[str, Value]
) -> bool | None:
    if condition.never:
        return False
    if not condition.readable:
        return None
    if not condition.groups:
        return True
    outcomes = []
    for group in condition.groups:
        results: list[bool | None] = []
        for expression in group:
            field = model.field(expression.field)
            if field is None:
                results.append(False if model.is_dangling(expression.field) else None)
            else:
                results.append(_test(expression, field, values.get(field.id)))
        outcomes.append(_all(results))
    if True in outcomes:
        return True
    return None if None in outcomes else False


def _numeric_range_is_empty(
    field: Field, lows: list[Decimal], highs: list[Decimal]
) -> bool:
    if not lows or not highs:
        return False
    low, high = max(lows), min(highs)
    if field.type != "currency":
        return low >= high
    # A currency value has cents, so nothing lies between 5000.00 and 5000.01.
    first = (low * 100).to_integral_value(ROUND_FLOOR) + 1
    last = (high * 100).to_integral_value(ROUND_CEILING) - 1
    return first > last


def _field_can_match(field: Field, tests: list[Expression]) -> bool | None:
    operations = {t.operation for t in tests}
    equal = [t.value for t in tests if t.operation == "equals"]
    if ("blank" in operations or "" in equal) and any(map(needs_content, tests)):
        return False
    absent = [t.value for t in tests if t.operation == "string_not_contains"]
    for test in tests:
        if test.operation == "string_contains" and any(
            clean(a).casefold() in clean(test.value).casefold() for a in absent
        ):
            return False
    if field.type in MULTI_VALUE_TYPES:
        return True if operations <= _KNOWN else None
    chosen = [v for v in equal if v]
    same = [_equals(field, chosen[0], v) for v in chosen[1:]]
    if False in same:
        return False
    if field.type in CHOICE_TYPES and any(
        not any(same_text(option, value) for option in field.options)
        for value in chosen
    ):
        return False
    bounds: dict[str, list[Decimal]] = {op: [] for op in _NUMERIC}
    readable = operations <= _KNOWN and None not in same
    for test in tests:
        if test.operation in _NUMERIC:
            limit = parse_number(test.value)
            if limit is None:
                readable = False
            else:
                bounds[test.operation].append(limit)
    if _numeric_range_is_empty(
        field, bounds["number_greater_than"], bounds["number_less_than"]
    ):
        return False
    if chosen:
        others = [t for t in tests if t.operation != "equals"]
        if any(_test(t, field, chosen[0]) is False for t in others):
            return False
    if field.type in CHOICE_TYPES and not chosen and field.options:
        possible = any(
            all(_test(t, field, option) is not False for t in tests)
            for option in field.options
        )
        if not possible and any(needs_content(t) for t in tests):
            return False
    return True if readable else None


def group_can_match(group: Iterable[Expression], model: ProcessModel) -> bool | None:
    """Whether some card satisfies every test in ``group``."""
    by_field: dict[str, list[Expression]] = {}
    unresolved = False
    for expression in group:
        field = model.field(expression.field)
        if field is not None:
            by_field.setdefault(field.id, []).append(expression)
        elif model.is_dangling(expression.field):
            return False
        else:
            unresolved = True
    outcome = _all(
        _field_can_match(model.fields[field_id], tests)
        for field_id, tests in by_field.items()
    )
    return None if outcome is True and unresolved else outcome


def _test_key(test: Expression, model: ProcessModel) -> tuple[str, str, str]:
    """Equal for two tests that have the same meaning."""
    field = model.field(test.field)
    value = clean(test.value).casefold()
    if test.operation in _NUMERIC or (field and field.type in NUMBER_TYPES):
        number = parse_number(test.value)
        if number is not None:
            value = str(number.normalize() + 0)
    return model.reference(test.field), test.operation, value


def _cached(name: str, find: Callable[[Condition, ProcessModel], Any]) -> Any:
    def wrapper(condition: Condition, model: ProcessModel) -> Any:
        key = (name, id(condition))
        if key not in model.cache:
            model.cache[key] = (condition, find(condition, model))
        return model.cache[key][1]

    return wrapper


def _find_groups(
    condition: Condition, model: ProcessModel
) -> dict[Any, list[Expression]]:
    """The distinct groups, in an order that depends on their meaning only."""
    groups: dict[Any, list[Expression]] = {}
    for group in condition.groups:
        tests = {_test_key(t, model): t for t in group}
        groups[tuple(sorted(tests))] = [tests[k] for k in sorted(tests)]
    return {key: groups[key] for key in sorted(groups)}


_groups = _cached("groups", _find_groups)


def condition_key(condition: Condition, model: ProcessModel) -> object:
    """Equal for two conditions that have the same meaning."""
    return condition.never, condition.readable, tuple(_groups(condition, model))


def has_unclear_number(condition: Condition, model: ProcessModel) -> bool:
    """Whether a numeric test compares with a text that has no single reading."""
    for test in condition.expressions:
        field = model.field(test.field)
        numeric = test.operation in _NUMERIC or (
            field is not None
            and field.type in NUMBER_TYPES
            and test.operation in {"equals", "not_equals"}
            and bool(test.value)
        )
        if numeric and parse_number(test.value) is None:
            return True
    return False


def needs_content(test: Expression) -> bool:
    """Whether the test is false for a blank field."""
    if test.operation == "equals":
        return bool(test.value)
    if test.operation == "not_equals":
        return not test.value
    return test.operation in OPERATIONS - {"blank", "string_not_contains"}


def _find_match(condition: Condition, model: ProcessModel) -> bool | None:
    return can_overlap((condition,), model, max(1, len(condition.groups)))


can_match = _cached("match", _find_match)

_OPPOSITES = {"equals": "not_equals", "present": "blank"}
_OPPOSITES |= {"string_contains": "string_not_contains"}
_OPPOSITES |= {b: a for a, b in _OPPOSITES.items()}
MAX_OPPOSITE_GROUPS = 64


def opposite(condition: Condition) -> Condition | None:
    """A condition that holds when this one does not, or None if it has no short form."""
    if not condition.readable:
        return None
    if condition.never:
        return Condition()
    if any(e.operation not in _OPPOSITES for e in condition.expressions):
        return None
    if math.prod(len(g) for g in condition.groups) > MAX_OPPOSITE_GROUPS:
        return None
    if not all(condition.groups or [()]):
        return Condition(never=True)
    turned = [
        [replace(e, operation=_OPPOSITES[e.operation]) for e in group]
        for group in condition.groups
    ]
    return Condition(groups=tuple(product(*turned)))


def can_overlap(
    conditions: Iterable[Condition], model: ProcessModel, limit: int = MAX_COMBINATIONS
) -> bool | None:
    """Whether one card can satisfy all the conditions at once.

    None also when ``limit`` combinations do not settle it.
    """
    conditions = tuple(conditions)
    if any(c.never for c in conditions):
        return False
    if any(not c.readable for c in conditions):
        return None
    # With a limit, the order of the search matters. It must not come from the input.
    parts = sorted((_groups(c, model) for c in conditions), key=list)
    choices = [list(groups.values()) or [[]] for groups in parts]
    unknown = False
    for tried, combo in enumerate(product(*choices)):
        if tried == limit:
            return None
        outcome = group_can_match([e for group in combo for e in group], model)
        if outcome:
            return True
        unknown |= outcome is None
    return None if unknown else False
