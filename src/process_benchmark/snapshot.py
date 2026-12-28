"""The snapshot: the neutral description of a process that the scorer reads.

``parse_snapshot`` is the only entry point. It accepts the JSON format documented in the
README and returns frozen values that need no further checks.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, TypeVar

from process_benchmark.text import clean

SCHEMA_VERSION = 1
MAX_BYTES = 20 * 1024 * 1024
CHOICE_TYPES = frozenset(
    {"select", "radio_vertical", "radio_horizontal", "checklist_vertical"}
    | {"checklist_horizontal"}
)
MULTI_VALUE_TYPES = frozenset(
    {"checklist_vertical", "checklist_horizontal", "label_select", "assignee_select"}
    | {"connector", "attachment"}
)

T = TypeVar("T")


class SnapshotError(ValueError):
    """The input is not a valid snapshot. The message never quotes input values."""


@dataclass(frozen=True, slots=True)
class Field:
    id: str
    label: str
    type: str
    required: bool = False
    options: tuple[str, ...] = ()
    description: str = ""
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Expression:
    field: str
    operation: str
    value: str = ""


@dataclass(frozen=True, slots=True)
class Condition:
    """An OR of AND groups. No groups means that the rule always applies."""

    groups: tuple[tuple[Expression, ...], ...] = ()
    never: bool = False
    readable: bool = True

    @property
    def expressions(self) -> tuple[Expression, ...]:
        return tuple(e for group in self.groups for e in group)


@dataclass(frozen=True, slots=True)
class Phase:
    id: str
    name: str
    done: bool = False
    description: str = ""
    sla_seconds: int = 0
    moves_to: tuple[str, ...] = ()
    fields: tuple[Field, ...] = ()


@dataclass(frozen=True, slots=True)
class VisibilityAction:
    field: str
    show: bool
    when: bool


@dataclass(frozen=True, slots=True)
class FieldRule:
    name: str
    condition: Condition
    actions: tuple[VisibilityAction, ...]


@dataclass(frozen=True, slots=True)
class Event:
    kind: str
    fields: tuple[str, ...] = ()
    phase: str | None = None


@dataclass(frozen=True, slots=True)
class Write:
    field: str
    value: str | None


@dataclass(frozen=True, slots=True)
class Rule:
    """A traditional automation, or one behavior of an AI agent when ``by_agent``."""

    name: str
    event: Event
    action: str
    condition: Condition = Condition()
    active: bool = True
    moves_to: tuple[str, ...] = ()
    writes: tuple[Write, ...] = ()
    external: bool = False
    by_agent: bool = False
    text: str = ""


@dataclass(frozen=True, slots=True)
class Gap:
    area: str
    reason: str


@dataclass(frozen=True, slots=True)
class Snapshot:
    name: str
    description: str
    title_field: str | None
    start_form: tuple[Field, ...]
    phases: tuple[Phase, ...]
    field_rules: tuple[FieldRule, ...]
    rules: tuple[Rule, ...]
    gaps: tuple[Gap, ...]


def _checked(value: str, path: str) -> str:
    if any("\ud800" <= ch <= "\udfff" for ch in value):
        raise SnapshotError(f"{path} has a character that is not valid text")
    return clean(value)


class _Reader:
    """Typed access to one JSON object, with the path for error messages."""

    def __init__(self, raw: Any, path: str, allowed: frozenset[str]) -> None:
        if not isinstance(raw, Mapping):
            raise SnapshotError(f"{path} must be an object")
        extra = len(set(raw) - allowed)
        if extra:
            raise SnapshotError(f"{path} has {extra} unknown key(s)")
        self._raw = raw
        self.path = path

    def text(self, key: str, default: str | None = "") -> str:
        value = self._raw.get(key)
        if value is None:
            if default is None:
                raise SnapshotError(f"{self.path}.{key} is missing")
            return default
        if not isinstance(value, str):
            raise SnapshotError(f"{self.path}.{key} must be text")
        return _checked(value, f"{self.path}.{key}")

    def optional(self, key: str) -> str | None:
        return self.text(key) or None

    def flag(self, key: str, default: bool = False) -> bool:
        value = self._raw.get(key)
        if value is None:
            return default
        if not isinstance(value, bool):
            raise SnapshotError(f"{self.path}.{key} must be true or false")
        return value

    def count(self, key: str) -> int:
        value = self._raw.get(key)
        if value is None:
            return 0
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SnapshotError(f"{self.path}.{key} must be a whole number")
        return value

    def items(self, key: str, parse: Callable[[Any, str], T]) -> tuple[T, ...]:
        value = self._raw.get(key)
        if value is None:
            return ()
        if not isinstance(value, list):
            raise SnapshotError(f"{self.path}.{key} must be a list")
        return tuple(
            parse(item, f"{self.path}.{key}[{i}]") for i, item in enumerate(value)
        )

    def child(self, key: str, parse: Callable[[Any, str], T], default: T) -> T:
        value = self._raw.get(key)
        return default if value is None else parse(value, f"{self.path}.{key}")


def _keys(*names: str) -> frozenset[str]:
    return frozenset(names)


def _text_item(raw: Any, path: str) -> str:
    if not isinstance(raw, str):
        raise SnapshotError(f"{path} must be text")
    return _checked(raw, path)


def _field(raw: Any, path: str) -> Field:
    r = _Reader(
        raw,
        path,
        _keys("id", "label", "type", "required", "options", "description", "aliases"),
    )
    return Field(
        id=r.text("id", None),
        label=r.text("label"),
        type=r.text("type", None),
        required=r.flag("required"),
        options=r.items("options", _text_item),
        description=r.text("description"),
        aliases=r.items("aliases", _text_item),
    )


def _expression(raw: Any, path: str) -> Expression:
    r = _Reader(raw, path, _keys("field", "operation", "value"))
    return Expression(r.text("field", None), r.text("operation", None), r.text("value"))


def _group(raw: Any, path: str) -> tuple[Expression, ...]:
    if not isinstance(raw, list) or not raw:
        raise SnapshotError(f"{path} must be a list with at least one test")
    return tuple(_expression(item, f"{path}[{i}]") for i, item in enumerate(raw))


def _condition(raw: Any, path: str) -> Condition:
    r = _Reader(raw, path, _keys("any_of", "never", "readable"))
    return Condition(
        groups=r.items("any_of", _group),
        never=r.flag("never"),
        readable=r.flag("readable", True),
    )


def _phase(raw: Any, path: str) -> Phase:
    r = _Reader(
        raw,
        path,
        _keys("id", "name", "done", "description", "sla_seconds", "moves_to", "fields"),
    )
    return Phase(
        id=r.text("id", None),
        name=r.text("name"),
        done=r.flag("done"),
        description=r.text("description"),
        sla_seconds=r.count("sla_seconds"),
        moves_to=r.items("moves_to", _text_item),
        fields=r.items("fields", _field),
    )


def _visibility(raw: Any, path: str) -> VisibilityAction:
    r = _Reader(raw, path, _keys("field", "show", "when"))
    return VisibilityAction(r.text("field", None), r.flag("show"), r.flag("when", True))


def _field_rule(raw: Any, path: str) -> FieldRule:
    r = _Reader(raw, path, _keys("name", "condition", "actions"))
    return FieldRule(
        name=r.text("name"),
        condition=r.child("condition", _condition, Condition()),
        actions=r.items("actions", _visibility),
    )


def _event(raw: Any, path: str) -> Event:
    r = _Reader(raw, path, _keys("kind", "fields", "phase"))
    return Event(
        r.text("kind", None), r.items("fields", _text_item), r.optional("phase")
    )


def _write(raw: Any, path: str) -> Write:
    r = _Reader(raw, path, _keys("field", "value"))
    known = isinstance(raw, dict) and raw.get("value") is not None
    return Write(r.text("field", None), r.text("value") if known else None)


def _rule(raw: Any, path: str) -> Rule:
    r = _Reader(
        raw,
        path,
        _keys("name", "event", "action", "condition", "active", "moves_to", "writes")
        | _keys("external", "by_agent", "text"),
    )
    event = r.child("event", _event, None)
    if event is None:
        raise SnapshotError(f"{path}.event is missing")
    return Rule(
        name=r.text("name"),
        event=event,
        action=r.text("action", None),
        condition=r.child("condition", _condition, Condition()),
        active=r.flag("active", True),
        moves_to=r.items("moves_to", _text_item),
        writes=r.items("writes", _write),
        external=r.flag("external"),
        by_agent=r.flag("by_agent"),
        text=r.text("text"),
    )


def _gap(raw: Any, path: str) -> Gap:
    r = _Reader(raw, path, _keys("area", "reason"))
    return Gap(r.text("area", None), r.text("reason"))


def _reject_constant(_: str) -> Any:
    raise SnapshotError("the snapshot has a number that JSON does not define")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise SnapshotError("the snapshot repeats a key inside one object")
    return result


def load_json(data: bytes) -> Any:
    """Decode strict JSON: UTF-8, no repeated keys, no NaN, bounded size and depth."""
    if len(data) > MAX_BYTES:
        raise SnapshotError(f"the file is larger than {MAX_BYTES // 1024 // 1024} MiB")
    try:
        return json.loads(
            data.decode("utf-8-sig"),
            object_pairs_hook=_unique_keys,
            parse_constant=_reject_constant,
        )
    except SnapshotError:
        raise
    except (UnicodeDecodeError, ValueError):
        raise SnapshotError("the file is not valid UTF-8 JSON") from None
    except RecursionError:
        raise SnapshotError("the file is nested too deeply") from None


def parse_snapshot(raw: Any) -> Snapshot:
    r = _Reader(
        raw,
        "snapshot",
        _keys("schema_version", "name", "description", "title_field", "start_form")
        | _keys("phases", "field_rules", "rules", "gaps"),
    )
    if r.count("schema_version") != SCHEMA_VERSION:
        raise SnapshotError(f"snapshot.schema_version must be {SCHEMA_VERSION}")
    snapshot = Snapshot(
        name=r.text("name"),
        description=r.text("description"),
        title_field=r.optional("title_field"),
        start_form=r.items("start_form", _field),
        phases=r.items("phases", _phase),
        field_rules=r.items("field_rules", _field_rule),
        rules=r.items("rules", _rule),
        gaps=r.items("gaps", _gap),
    )
    phase_ids = [p.id for p in snapshot.phases]
    if len(set(phase_ids)) != len(phase_ids):
        raise SnapshotError("snapshot.phases repeats an id")
    field_ids = [f.id for f in snapshot.start_form]
    field_ids += [f.id for p in snapshot.phases for f in p.fields]
    if len(set(field_ids)) != len(field_ids):
        raise SnapshotError("the snapshot repeats a field id")
    return snapshot
