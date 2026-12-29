"""Benchmark scenarios: find the parts that the request names, then test the behavior."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from process_benchmark.conditions import UNKNOWN, Value, can_overlap
from process_benchmark.model import START, ProcessModel
from process_benchmark.simulator import CardRun, Status
from process_benchmark.snapshot import CHOICE_TYPES, Condition, Expression, Field
from process_benchmark.text import contains_phrase, fold
from process_benchmark.visibility import (
    is_always_hidden,
    is_visible,
    missing_required,
    when_visible,
)

_DEFAULTS = {
    "currency": "1.00",
    "number": "1",
    "date": "2030-01-01",
    "due_date": "2030-01-01",
    "datetime": "2030-01-01T12:00:00Z",
    "time": "12:00",
    "email": "person@example.com",
}


_FORBIDDEN = re.compile(r"^send_|^generate_|^ai_|http|webhook|integration")
_PLAIN_ACTIONS = frozenset(
    {"move_single_card", "move_parent_card", "update_card_field"}
    | {"create_card", "create_connected_card"}
)


# The "place" of a role whose field is in the start form.
_FORM = "start"


class ScenarioError(ValueError):
    """The scenario or the bindings file is not usable."""


class Verdict(Enum):
    PASS = "pass"
    FAIL = "fail"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class TestResult:
    __test__ = False

    id: str
    title: str
    points: int
    critical: bool
    verdict: Verdict
    detail: str = ""


class _Absent(Exception):
    """The process does not have a part that the test needs."""


class _Unclear(Exception):
    """More than one part of the process could be the one that the test needs."""


@dataclass
class Bindings:
    """Which phase, field and option plays each role of the scenario."""

    phases: dict[str, str] = field(default_factory=dict)
    fields: dict[str, str] = field(default_factory=dict)
    options: dict[str, dict[str, str]] = field(default_factory=dict)
    absent: set[str] = field(default_factory=set)
    unclear: set[str] = field(default_factory=set)

    def _get(self, table: Mapping[str, str], role: str) -> str:
        if role in table:
            return table[role]
        if role in self.absent:
            raise _Absent(role)
        raise _Unclear(role)

    def phase(self, role: str) -> str:
        return self._get(self.phases, role)

    def field(self, role: str) -> str:
        return self._get(self.fields, role)

    def option(self, role: str, option: str) -> str:
        self.field(role)
        chosen = self.options.get(role, {})
        if option in chosen:
            return chosen[option]
        raise _Unclear(f"{role}.{option}")


def _name_score(name: str, wanted: Iterable[str]) -> int:
    """Longer matches win, and an exact match beats any partial one."""
    best = 0
    for phrase in wanted:
        if fold(name) == fold(phrase):
            best = max(best, 1000 + len(fold(phrase)))
        elif contains_phrase(name, phrase):
            best = max(best, len(fold(phrase)))
    return best


def _assign(
    names: Mapping[str, str],
    roles: Mapping[str, list[str]],
    fits: Callable[[str, str], bool] = lambda role, key: True,
) -> dict[str, str]:
    """Pair each role with one name. A tie leaves the role out."""
    scores = {
        (role, key): score
        for role, wanted in roles.items()
        for key, name in names.items()
        if fits(role, key) and (score := _name_score(name, wanted))
    }
    pairs: dict[str, str] = {}
    while scores:
        best = max(scores.values())
        top = [pair for pair, score in scores.items() if score == best]
        clean = [
            pair
            for pair in top
            if sum(p[0] == pair[0] for p in top) == 1
            and sum(p[1] == pair[1] for p in top) == 1
        ]
        for role, key in clean:
            pairs[role] = key
        roles_done = {p[0] for p in top}
        keys_done = {p[1] for p in clean}
        scores = {
            pair: score
            for pair, score in scores.items()
            if pair[0] not in roles_done and pair[1] not in keys_done
        }
    return pairs


def _bind_options(item: Field, roles: Mapping[str, list[str]]) -> dict[str, str]:
    options = {o: o for o in item.options}
    chosen: dict[str, str] = {}
    for option in item.options:
        scores = {r: _name_score(option, wanted) for r, wanted in roles.items()}
        best = max(scores.values(), default=0)
        owners = [r for r, score in scores.items() if score == best]
        if best and len(owners) == 1 and owners[0] not in chosen:
            chosen[owners[0]] = option
            options.pop(option)
    missing = [r for r in roles if r not in chosen]
    if len(missing) == 1 and len(options) == 1:
        chosen[missing[0]] = next(iter(options))
    return chosen


def _index(value: Any, size: int) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit():
        raise ScenarioError('a position in the bindings file is a text such as "0"')
    if len(value) > 6 or int(value) >= size:
        raise ScenarioError("the bindings file names a part that does not exist")
    return int(value)


def _check_bindings(scenario: Mapping[str, Any], given: Any) -> None:
    """Accept only known roles. Positions are checked where they are used."""
    if not isinstance(given, Mapping) or given.keys() - {"phases", "fields", "options"}:
        raise ScenarioError("the bindings file takes only phases, fields and options")
    known = {
        "phases": scenario["phases"],
        "fields": scenario["fields"],
        "options": {r: s for r, s in scenario["fields"].items() if "options" in s},
    }
    for part, roles in given.items():
        if not isinstance(roles, Mapping) or roles.keys() - known[part].keys():
            raise ScenarioError(f"the {part} of the bindings file have an unknown role")
    for role, options in given.get("options", {}).items():
        allowed = known["options"][role]["options"].keys()
        if not isinstance(options, Mapping) or options.keys() - allowed:
            raise ScenarioError("the bindings file has an unknown option role")


def _check_distinct(found: Iterable[str], part: str) -> None:
    seen = list(found)
    if len(set(seen)) != len(seen):
        raise ScenarioError(f"the bindings file uses one {part} for two roles")


def bind(
    scenario: Mapping[str, Any], model: ProcessModel, given: Mapping[str, Any]
) -> Bindings:
    """Resolve the roles. ``given`` (a bindings file) always wins."""
    _check_bindings(scenario, given)
    result = Bindings()
    names = {p.id: p.name for p in model.snapshot.phases}
    roles = {r: spec["names"] for r, spec in scenario["phases"].items()}
    phases = model.snapshot.phases
    for role, position in given.get("phases", {}).items():
        result.phases[role] = phases[_index(position, len(phases))].id
    _check_distinct(result.phases.values(), "phase")
    open_roles = {r: n for r, n in roles.items() if r not in result.phases}
    taken = set(result.phases.values())
    result.phases |= _assign(
        {k: n for k, n in names.items() if k not in taken}, open_roles
    )
    # The request gives the phase names, so a name that matches nothing is a miss.
    for role in open_roles.keys() - result.phases.keys():
        matches = sum(_name_score(n, open_roles[role]) > 0 for n in names.values())
        (result.unclear if matches > 1 else result.absent).add(role)

    specs: Mapping[str, Mapping[str, Any]] = scenario["fields"]
    for place in dict.fromkeys(spec["place"] for spec in specs.values()):
        here = {r: spec for r, spec in specs.items() if spec["place"] == place}
        if place != _FORM and place not in result.phases:
            (result.absent if place in result.absent else result.unclear).update(here)
        else:
            fields = model.fields_at(START if place == _FORM else result.phases[place])
            _bind_fields(here, fields, given.get("fields", {}), result)
    for role, item_id in result.fields.items():
        if "options" not in specs[role]:
            continue
        item = model.fields[item_id]
        result.options[role] = _bind_options(item, specs[role]["options"])
        for option, position in given.get("options", {}).get(role, {}).items():
            result.options[role][option] = item.options[
                _index(position, len(item.options))
            ]
        _check_distinct(result.options[role].values(), "option")
    return result


def _bind_fields(
    specs: Mapping[str, Mapping[str, Any]],
    fields: tuple[Field, ...],
    given: Mapping[str, Any],
    result: Bindings,
) -> None:
    """Pair the roles of one place with its fields. One field plays one role."""
    named = specs.keys() & given.keys()
    for role in named:
        if given[role] is None:
            result.absent.add(role)
        else:
            item = fields[_index(given[role], len(fields))]
            if item.type not in specs[role]["types"] and not specs[role].get("any"):
                raise ScenarioError(
                    f"the field for {role} has a type that cannot be it"
                )
            result.fields[role] = item.id
    _check_distinct(result.fields.values(), "field")
    taken = set(result.fields.values())
    free = {f.id: f for f in fields if f.id not in taken}

    names = {r: spec["names"] for r, spec in specs.items() if r not in named}

    def alike(role: str) -> list[str]:
        """Fields that could play the role. For an "any" role, required ones first."""
        fit = [i for i, f in free.items() if f.type in specs[role]["types"]]
        fit = [i for i in fit if _name_score(free[i].label, names[role])]
        demanded = [i for i in fit if free[i].required]
        return demanded if demanded and specs[role].get("any") else fit

    likely = {r: alike(r) for r in names}
    found = _assign(
        {i: f.label for i, f in free.items()}, names, lambda r, i: i in likely[r]
    )
    result.fields |= found
    for role in [r for r in names if r not in found]:
        types, used = specs[role]["types"], result.fields.values()
        left = [i for i, f in free.items() if f.type in types and i not in used]
        same = [i for i in likely[role] if i in left]
        if len(left) == 1 and specs[role].get("by_type"):
            result.fields[role] = left[0]
        elif same and specs[role].get("any"):
            # The tests only ask whether the field exists, so any of them will do.
            result.fields[role] = same[0]
        else:
            (result.unclear if left else result.absent).add(role)


def _default_value(item: Field) -> str:
    if item.type in CHOICE_TYPES and item.options:
        return item.options[0]
    return _DEFAULTS.get(item.type, "text")


class _Runner:
    def __init__(
        self,
        model: ProcessModel,
        bindings: Bindings,
        forms: Iterable[Mapping[str, str]] = (),
    ) -> None:
        self.model = model
        self.forms = list(forms)
        self.bindings = bindings

    def value(self, role: str, raw: str) -> str:
        if raw.startswith("option:"):
            return self.bindings.option(role, raw.removeprefix("option:"))
        return raw

    def path(self, spec: Mapping[str, Any]) -> tuple[Verdict, str]:
        run = CardRun(self.model)
        waiting: dict[str, str] = {}
        for step in spec["steps"]:
            [(kind, body)] = step.items()
            getattr(self, f"_step_{kind}")(run, body, waiting)
            if run.stopped:
                break
        if run.status is Status.UNKNOWN:
            return Verdict.UNKNOWN, run.status.value
        if run.stopped:
            return Verdict.FAIL, run.status.value
        reached = self.model.phases[run.phase].name if run.phase else "nowhere"
        expected = {self.bindings.phase(r) for r in spec["expect"]}
        if run.phase in expected:
            return Verdict.PASS, ""
        return Verdict.FAIL, f'the card is in "{reached}"'

    def _hidden(self, item_id: str, values: Mapping[str, Value]) -> bool:
        return is_visible(self.model.fields[item_id], self.model, values) is False

    def _form(self, body: Mapping[str, str]) -> dict[str, str]:
        """The start form as a person fills it: only the fields that it shows."""
        values: dict[str, str] = {}
        given = {self.bindings.field(r): self.value(r, raw) for r, raw in body.items()}
        for _ in range(len(self.model.snapshot.start_form) + 1):
            shown = {
                f.id: given.get(f.id, _default_value(f))
                for f in self.model.snapshot.start_form
                if (f.required or f.id in given) and not self._hidden(f.id, values)
            }
            if shown == values:
                break
            values = shown
        return values

    def _step_create(
        self, run: CardRun, body: Mapping[str, str], _: dict[str, str]
    ) -> None:
        run.create(self._form(body))

    def _step_fill(
        self, run: CardRun, body: Mapping[str, str], waiting: dict[str, str]
    ) -> None:
        """A person fills a hidden field as soon as the form shows it."""
        for role, raw in body.items():
            waiting[self.bindings.field(role)] = self.value(role, raw)
        phase, asked = run.phase, self._asked(run)
        seen: set[frozenset[Any]] = set()
        while not run.stopped:
            here = self.model.phases[run.phase].fields if run.phase else ()
            shown = [
                f.id
                for f in (*self.model.snapshot.start_form, *here)
                if f.id in waiting and not self._hidden(f.id, run.values)
            ]
            if shown:
                run.fill(shown[0], waiting.pop(shown[0]))
                continue
            # The answer can show another required field. The scenario decides about its
            # own fields, and the person fills the others.
            new = self._asked(run) - asked - set(self.bindings.fields.values())
            if run.phase != phase or not new or self._repeats(run, seen):
                return
            item = next(f for f in self.model.phases[phase].fields if f.id in new)
            run.fill(item.id, _default_value(item))

    def _repeats(self, run: CardRun, seen: set[frozenset[Any]]) -> bool:
        """Whether the answers go in a circle, because a rule clears them again."""
        state = frozenset(run.values.items())
        if state in seen or len(seen) > 4 * len(self.model.fields):
            return True
        seen.add(state)
        return False

    def _asked(self, run: CardRun) -> set[str]:
        """Blank required fields that the current phase shows."""
        if not run.phase:
            return set()
        return {f.id for f in missing_required(run.phase, self.model, run.values)[0]}

    def _step_complete(
        self, run: CardRun, body: Mapping[str, Any], _: dict[str, str]
    ) -> None:
        """Fill what the current phase demands, except the roles listed."""
        skip = {
            self.bindings.fields[r] for r in body["except"] if r in self.bindings.fields
        }
        phase, seen = run.phase, set[frozenset[Any]]()
        # An answer can show another required field, so look again after each one.
        while phase and run.phase == phase and not run.stopped:
            missing, _certain = missing_required(phase, self.model, run.values)
            item = next((f for f in missing if f.id not in skip), None)
            if item is None or self._repeats(run, seen):
                return
            run.fill(item.id, _default_value(item))

    def _step_move(self, run: CardRun, body: str, _: dict[str, str]) -> None:
        run.move(self.bindings.phase(body))

    def time_limit(self, spec: Mapping[str, Any]) -> tuple[Verdict, str]:
        phase = self.model.phases[self.bindings.phase(spec["phase"])]
        ok = phase.sla_seconds == spec["seconds"]
        return _verdict(ok, "the phase has another time limit, or none")

    def asks_for(self, spec: Mapping[str, Any]) -> tuple[Verdict, str]:
        roles = spec["fields"]
        absent = [r for r in roles if r in self.bindings.absent]
        if absent:
            raise _Absent(", ".join(absent))
        found = [
            self.model.fields[i] for r, i in self.bindings.fields.items() if r in roles
        ]
        if spec["required"] and not all(f.required for f in found):
            return Verdict.FAIL, "a field that the request needs is not required"
        if any(is_always_hidden(f, self.model) for f in found):
            return Verdict.FAIL, "a field that the request needs is always hidden"
        in_form = [f for f in found if self.model.place[f.id] == START]
        for body in self.forms if self.model.snapshot.field_rules and in_form else ():
            values = self._form(body)
            if any(self._hidden(f.id, values) for f in in_form):
                return Verdict.FAIL, "the form hides a needed field for some requests"
        for role in roles:
            self.bindings.field(role)
        if spec["required"]:
            hides = [self._can_hide(f) for f in in_form]
            if True in hides:
                return Verdict.FAIL, "the form hides a needed field for some requests"
            if None in hides:
                return Verdict.UNKNOWN, "could not tell when the form hides a field"
        return Verdict.PASS, ""

    def _can_hide(self, item: Field) -> bool | None:
        """Whether a complete form can still hide the field."""
        if is_visible(item, self.model, dict.fromkeys(self.model.fields, UNKNOWN)):
            return False
        hidden = when_visible(item, self.model, False)
        if hidden is None:
            return None
        # People answer the other required fields, so those are not blank.
        answers = tuple(
            Expression(f.id, "present", "")
            for f in self.model.snapshot.start_form
            if f.required and f is not item
        )
        full = Condition(groups=(answers,) if answers else ())
        return can_overlap((hidden, full), self.model)

    def in_order(self, spec: Mapping[str, Any]) -> tuple[Verdict, str]:
        places = [self.model.order[self.bindings.phase(r)] for r in spec["phases"]]
        return _verdict(places == sorted(places), "the phases have another order")

    def only_final(self, spec: Mapping[str, Any]) -> tuple[Verdict, str]:
        done = {
            r: self.model.phases[self.bindings.phase(r)].done for r in spec["final"]
        }
        if not all(done.values()):
            return Verdict.FAIL, "a phase that must be final is not"
        work = [self.bindings.phases.get(r) for r in spec["work"]]
        ok = not any(self.model.phases[p].done for p in work if p)
        return _verdict(ok, "a phase where people still work is final")

    def names_next(self, spec: Mapping[str, Any]) -> tuple[Verdict, str]:
        phase = self.model.phases[self.bindings.phase(spec["phase"])]
        target = self.model.phases[self.bindings.phase(spec["next"])]
        ok = contains_phrase(phase.description, target.name)
        return _verdict(ok, "the phase does not name the next one")

    def only_phases(self, spec: Mapping[str, Any]) -> tuple[Verdict, str]:
        ok = len(self.model.phases) == spec["count"]
        return _verdict(ok, "the pipe has other phases than the request")

    def only_asked_actions(self, spec: Mapping[str, Any]) -> tuple[Verdict, str]:
        """The request forbids agents, integrations and e-mails."""
        rules = self.model.active_rules
        if any(r.by_agent or _FORBIDDEN.search(r.action) for r in rules):
            return Verdict.FAIL, "it uses an agent, an integration or an e-mail"
        if spec.get("moves") is False and any(r.moves_to for r in rules):
            return Verdict.FAIL, "an automation moves the card"
        if any(r.action not in _PLAIN_ACTIONS for r in rules):
            return Verdict.UNKNOWN, "it has an action that this version does not know"
        return Verdict.PASS, ""


def _verdict(ok: bool, problem: str) -> tuple[Verdict, str]:
    return (Verdict.PASS, "") if ok else (Verdict.FAIL, problem)


TEST_KINDS = frozenset(
    {"path", "time_limit", "asks_for", "only_final", "names_next", "only_phases"}
    | {"in_order", "only_asked_actions"}
)
_RULES = frozenset({"rules", "agents"})
# Unread parts that do not affect each kind of test. A path depends on all of them.
_SAFE_GAPS = dict.fromkeys(TEST_KINDS, _RULES | {"field_rules"})
_SAFE_GAPS |= {"path": frozenset(), "asks_for": _RULES}
_SAFE_GAPS["only_asked_actions"] = frozenset({"field_rules"})


def run_tests(
    scenario: Mapping[str, Any], model: ProcessModel, bindings: Bindings
) -> list[TestResult]:
    steps = [s for t in scenario["tests"] for s in t.get("steps", [])]
    runner = _Runner(model, bindings, [s["create"] for s in steps if "create" in s])
    results = []
    for test in scenario["tests"]:
        kind = test["kind"]
        try:
            if any(g.area not in _SAFE_GAPS[kind] for g in model.snapshot.gaps):
                verdict, detail = Verdict.UNKNOWN, "part of the process was not read"
            else:
                verdict, detail = getattr(runner, kind)(test)
        except _Absent as exc:
            verdict, detail = Verdict.FAIL, f"nothing in the process is {exc}"
        except _Unclear as exc:
            verdict = Verdict.UNKNOWN
            detail = f"could not tell which part is {exc}; use a bindings file"
        results.append(
            TestResult(
                id=test["id"],
                title=test["title"],
                points=test["points"],
                critical=test["critical"],
                verdict=verdict,
                detail=detail,
            )
        )
    return results
