"""Follow one card through the process, offline.

The rules of movement were checked against live pipes (see "Platform behavior" in
RUBRIC.md):

- A new card fires ``card_created`` and ``card_moved`` for the first phase, and no
  ``field_updated``.
- A move forward needs every visible required field of the current phase. A move back
  does not.
- A rule that cannot move the card does not try again later.
- A rule moves the card even when the phases have no connection. A person cannot.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from enum import Enum

from process_benchmark.conditions import UNKNOWN, Value, evaluate
from process_benchmark.model import ProcessModel
from process_benchmark.snapshot import Event, Rule
from process_benchmark.visibility import missing_required

MAX_EVENTS = 60
_TOKEN = re.compile(r"%\{([^{}]+)\}")
_WHOLE_TOKEN = re.compile(r"%\{([^{}]+)\}\Z")


class Status(Enum):
    OK = "ok"
    REFUSED = "refused"
    AMBIGUOUS = "two rules move the same card to different phases"
    ENDLESS = "the rules never stop firing"
    UNKNOWN = "the result depends on something that a static read cannot show"


def event_matches(rule: Rule, event: Event, model: ProcessModel) -> bool:
    if rule.event.kind != event.kind:
        return False
    if event.kind == "field_updated":
        watched = {f.id for f in map(model.field, rule.event.fields) if f}
        return bool(watched & set(event.fields))
    return rule.event.phase is None or rule.event.phase == event.phase


@dataclass
class CardRun:
    """One card. After a status other than OK or REFUSED, the run is over."""

    model: ProcessModel
    phase: str = ""
    values: dict[str, Value] = field(default_factory=dict)
    visited: list[str] = field(default_factory=list)
    status: Status = Status.OK
    fired: list[Rule] = field(default_factory=list)

    @property
    def stopped(self) -> bool:
        return self.status not in {Status.OK, Status.REFUSED}

    def create(self, values: dict[str, str]) -> Status:
        entry = self.model.entry
        if entry is None:
            self.status = Status.REFUSED
            return self.status
        self.values.update(values)
        self.phase = entry.id
        self.visited.append(entry.id)
        return self._settle(
            [Event("card_created"), Event("card_moved", phase=entry.id)]
        )

    def fill(self, field_id: str, value: str) -> Status:
        if self.stopped:
            return self.status
        self.values[field_id] = value
        return self._settle([Event("field_updated", (field_id,))])

    def move(self, phase_id: str) -> Status:
        """A person moves the card."""
        if self.stopped:
            return self.status
        if phase_id == self.phase:
            self.status = Status.OK
            return self.status
        if phase_id not in self.model.phases[self.phase].moves_to:
            self.status = Status.REFUSED
            return self.status
        allowed = self._may_leave_to(phase_id)
        if allowed is None:
            self.status = Status.UNKNOWN
        elif not allowed:
            self.status = Status.REFUSED
        else:
            self._settle(self._enter(phase_id))
        return self.status

    def _may_leave_to(self, phase_id: str) -> bool | None:
        if self.model.order[phase_id] < self.model.order[self.phase]:
            return True
        missing, certain = missing_required(self.phase, self.model, self.values)
        if missing:
            return False
        return True if certain else None

    def _enter(self, phase_id: str) -> list[Event]:
        left, self.phase = self.phase, phase_id
        self.visited.append(phase_id)
        return [
            Event("card_left_phase", phase=left),
            Event("card_moved", phase=phase_id),
        ]

    def _settle(self, events: list[Event]) -> Status:
        self.status = Status.OK
        queue = deque([events])
        steps = 0
        while queue:
            steps += 1
            if steps > MAX_EVENTS:
                self.status = Status.ENDLESS
                return self.status
            following = self._fire(queue.popleft())
            if self.stopped:
                return self.status
            queue.extend(following)
        return self.status

    def _fire(self, events: list[Event]) -> list[list[Event]]:
        due: list[Rule] = []
        for rule in self.model.active_rules:
            if rule.external or not any(
                event_matches(rule, e, self.model) for e in events
            ):
                continue
            outcome = evaluate(rule.condition, self.model, self.values)
            changes_card = bool(rule.moves_to or rule.writes)
            if outcome is None and changes_card:
                self.status = Status.UNKNOWN
                return []
            if outcome:
                due.append(rule)
        self.fired.extend(due)
        if any(r.by_agent and (r.moves_to or r.writes) for r in due):
            self.status = Status.UNKNOWN
            return []
        return self._write(due) + self._move(due)

    def _write(self, due: list[Rule]) -> list[list[Event]]:
        changed: dict[str, Value] = {}
        for rule in due:
            for write in rule.writes:
                target = self.model.field(write.field)
                if target is None:
                    continue
                value = self._resolve(write.value)
                if target.id in changed and changed[target.id] != value:
                    value = UNKNOWN
                changed[target.id] = value
        self.values.update(changed)
        # In the order of the form, because an order by id would change with the ids.
        return [
            [Event("field_updated", (i,))] for i in self.model.fields if i in changed
        ]

    def _resolve(self, template: str | None) -> Value:
        if template is None:
            return UNKNOWN
        whole = _WHOLE_TOKEN.match(template)
        if whole:
            source = self.model.field(whole.group(1))
            return self.values.get(source.id) if source else UNKNOWN
        return UNKNOWN if _TOKEN.search(template) else template

    def _move(self, due: list[Rule]) -> list[list[Event]]:
        targets = {t for r in due for t in r.moves_to}
        targets &= set(self.model.phases)
        targets.discard(self.phase)
        if not targets:
            return []
        if len(targets) > 1:
            self.status = Status.AMBIGUOUS
            return []
        target = targets.pop()
        allowed = self._may_leave_to(target)
        if allowed is None:
            self.status = Status.UNKNOWN
        return [self._enter(target)] if allowed else []
