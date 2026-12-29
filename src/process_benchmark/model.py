"""Lookups over a snapshot, and the canonical form that the input hash uses."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from typing import Any

from process_benchmark.snapshot import Condition, Field, Phase, Rule, Snapshot

# Ids have no blank at the start, so this one can never be the id of a phase.
START = " start form"


class ProcessModel:
    """A snapshot with its references resolved."""

    def __init__(self, snapshot: Snapshot) -> None:
        self.snapshot = snapshot
        self.filled_before: dict[str, set[str]] = {}
        # Work that is slow to repeat for one condition. The entry keeps the condition,
        # so its id() stays unique.
        self.cache: dict[tuple[str, int], tuple[Condition, Any]] = {}
        self.phases: dict[str, Phase] = {p.id: p for p in snapshot.phases}
        self.order: dict[str, int] = {p.id: i for i, p in enumerate(snapshot.phases)}
        self.fields: dict[str, Field] = {}
        self.place: dict[str, str] = {}
        aliases: dict[str, set[str]] = {}
        groups = [(START, snapshot.start_form)]
        groups += [(p.id, p.fields) for p in snapshot.phases]
        for place, fields in groups:
            for field in fields:
                self.fields[field.id] = field
                self.place[field.id] = place
                for alias in field.aliases:
                    aliases.setdefault(alias, set()).add(field.id)
        self._refs = _refs(snapshot)
        self._aliases = {
            a: next(iter(ids)) for a, ids in aliases.items() if len(ids) == 1
        }

    @property
    def entry(self) -> Phase | None:
        return self.snapshot.phases[0] if self.snapshot.phases else None

    @property
    def work_phases(self) -> tuple[Phase, ...]:
        return tuple(p for p in self.snapshot.phases if not p.done)

    @property
    def final_phases(self) -> tuple[Phase, ...]:
        return tuple(p for p in self.snapshot.phases if p.done)

    @property
    def active_rules(self) -> tuple[Rule, ...]:
        return tuple(r for r in self.snapshot.rules if r.active)

    def field(self, reference: str) -> Field | None:
        return self.fields.get(reference) or self.fields.get(
            self._aliases.get(reference, "")
        )

    def is_dangling(self, reference: str) -> bool:
        """True for a field id that no field has. Card attributes are not field ids."""
        return self.field(reference) is None and reference.isdigit()

    def is_missing(self, reference: str) -> bool:
        """True when no field has the reference, in a place that allows fields only."""
        return self.field(reference) is None

    def reference(self, reference: str) -> str:
        """The place of a field, which stays the same when the ids change."""
        field = self.field(reference)
        if field is not None:
            return self._refs[field.id]
        # "101.7" is field 7 of the card that field 101 connects.
        head, dot, tail = reference.partition(".")
        if dot and (field := self.field(head)) is not None:
            return f"{self._refs[field.id]}.{tail}"
        return "missing" if self.is_dangling(reference) else f"attribute:{reference}"

    def fields_at(self, place: str) -> tuple[Field, ...]:
        return self.snapshot.start_form if place == START else self.phases[place].fields


TOKEN = re.compile(r"%\{([^{}]+)\}")
_ID = re.compile(r"[\da-fA-F-]+")


def _refs(snapshot: Snapshot) -> dict[str, str]:
    refs: dict[str, str] = {}
    for f_index, field in enumerate(snapshot.start_form):
        refs[field.id] = f"start/{f_index}"
    for p_index, phase in enumerate(snapshot.phases):
        for f_index, field in enumerate(phase.fields):
            refs[field.id] = f"phase-{p_index}/{f_index}"
    return refs


def canonical(model: ProcessModel) -> dict[str, Any]:
    """The same process gives the same value, whatever its ids or list order.

    Phases, fields, options and field rules keep their order because it has meaning. The
    other rules, the tests and the move targets do not.
    """
    snap = model.snapshot
    field_ref = model.reference

    def phase_ref(reference: str) -> str:
        index = model.order.get(reference)
        return "missing" if index is None else f"phase-{index}"

    def in_order(items: list[Any]) -> list[Any]:
        return sorted(items, key=lambda x: json.dumps(x, sort_keys=True))

    def field_value(field: Field) -> list[Any]:
        return [field.label, field.type, field.required, list(field.options)] + [
            field.description
        ]

    def token_ref(token: str) -> str:
        # The text of an agent names its parts as "field:101" and "action:<id>".
        kind, colon, target = token.partition(":")
        if kind == "action" and _ID.fullmatch(target):
            return "action"
        return field_ref(target if kind == "field" and colon else token)

    def value_text(
        text: str | None, ref: Callable[[str], str] = field_ref
    ) -> list[Any] | None:
        if text is None:
            return None
        # Odd parts are the tokens. A list keeps them apart from equal plain text.
        parts = TOKEN.split(text)
        return [ref(x) if i % 2 else x for i, x in enumerate(parts)]

    def condition(value: Condition) -> list[Any]:
        groups = [
            in_order([[field_ref(e.field), e.operation, e.value] for e in group])
            for group in value.groups
        ]
        return [value.never, value.readable, in_order(groups)]

    def rule(value: Rule) -> list[Any]:
        event = value.event
        return [
            value.name,
            [event.kind, sorted(field_ref(f) for f in event.fields)]
            + [phase_ref(event.phase) if event.phase else None],
            value.action,
            condition(value.condition),
            [value.active, value.external, value.by_agent],
            in_order(
                ["external" if value.external else phase_ref(p) for p in value.moves_to]
            ),
            in_order([[field_ref(w.field), value_text(w.value)] for w in value.writes]),
            value_text(value.text, token_ref),
        ]

    return {
        "schema_version": 1,
        "name": snap.name,
        "description": snap.description,
        "title": field_ref(snap.title_field) if snap.title_field else None,
        "start_form": [field_value(f) for f in snap.start_form],
        "phases": [
            [p.name, p.done, p.description, p.sla_seconds]
            + [sorted(phase_ref(t) for t in p.moves_to)]
            + [[field_value(f) for f in p.fields]]
            for p in snap.phases
        ],
        "field_rules": [
            [r.name, condition(r.condition)]
            + [[[field_ref(a.field), a.show, a.when] for a in r.actions]]
            for r in snap.field_rules
        ],
        "rules": in_order([rule(r) for r in snap.rules]),
        "gaps": in_order([[g.area, g.reason] for g in snap.gaps]),
    }


def digest(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
