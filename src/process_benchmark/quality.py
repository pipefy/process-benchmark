"""The Quality checks. Each one lists defects. None of them awards points.

A check never sees the weights. The rubric file holds those.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import combinations, islice
from typing import Any

from process_benchmark.conditions import (
    MAX_COMBINATIONS,
    OPERATIONS,
    UNKNOWN,
    Value,
    can_match,
    can_overlap,
    condition_key,
    has_unclear_number,
    needs_content,
)
from process_benchmark.model import START, TOKEN, ProcessModel
from process_benchmark.snapshot import (
    CHOICE_TYPES,
    Condition,
    Event,
    Field,
    Phase,
    Rule,
)
from process_benchmark.text import contains_phrase, fold, words
from process_benchmark.visibility import is_always_hidden, is_visible, when_visible

MIN_INSTRUCTION_WORDS = 4
MAX_MOVES = 600
MAX_PAIRS = 20_000
MIN_COMBINATIONS = 16
MAX_DEMAND_COMBINATIONS = 500_000


@dataclass(frozen=True, slots=True)
class Finding:
    where: str
    problem: str
    fix: str


@dataclass(slots=True)
class CheckResult:
    defects: list[Finding] = field(default_factory=list)
    unknowns: list[Finding] = field(default_factory=list)
    inspected: int = 0
    critical: bool = False
    critical_unknown: bool = False
    # The check gave up, so it can have any number of defects.
    unresolved: bool = False


Check = Callable[[ProcessModel], CheckResult]


def _phase(phase: Phase) -> str:
    return f'phase "{phase.name}"'


def _rule(rule: Rule) -> str:
    kind = "agent behavior" if rule.by_agent else "automation"
    return f'{kind} "{rule.name}"'


def _internal_moves(model: ProcessModel) -> list[tuple[Rule, str]]:
    return [
        (rule, target)
        for rule in model.active_rules
        if not rule.external
        for target in rule.moves_to
        if target in model.phases
    ]


def source_phases(rule: Rule, model: ProcessModel) -> tuple[set[str], bool]:
    """Phases where the rule can catch a card, and whether that is specific."""
    entry = model.entry
    if rule.event.kind == "field_updated":
        places = {model.place[f.id] for f in map(model.field, rule.event.fields) if f}
        if places and START not in places:
            return places, True
    elif rule.event.kind == "card_created" and entry is not None:
        return {entry.id}, True
    elif rule.event.phase in model.phases:
        return {str(rule.event.phase)}, True
    return {p.id for p in model.work_phases}, False


def _has_content(
    value: str | None, model: ProcessModel, filled: set[str], earlier: set[str]
) -> bool:
    """Whether a write leaves the field filled. A copy of an empty field does not.

    People filled the required fields of the form and of the ``earlier`` phases only.
    """
    if value is None:
        return True
    parts = TOKEN.split(value)
    if any(text.strip() for text in parts[::2]):
        return True

    def has(reference: str) -> bool:
        item = model.field(reference)
        if item is None:
            return not model.is_dangling(reference)
        asked = item.required and model.place[item.id] in earlier | {START}
        return item.id in filled or (asked and not is_always_hidden(item, model))

    return any(has(reference) for reference in parts[1::2])


def _filled_before(source: str, model: ProcessModel) -> set[str]:
    if source not in model.filled_before:
        model.filled_before[source] = _find_filled(source, model)
    return model.filled_before[source]


def _find_filled(source: str, model: ProcessModel) -> set[str]:
    """Fields that a rule can fill before the rules of an arrival move the card."""
    entry = model.entry
    writers = [r for r in model.active_rules if r.writes and not r.external]
    ways = {p.id: set(p.moves_to) for p in model.snapshot.phases if p.id != source}
    for rule, target in _internal_moves(model):
        for place in source_phases(rule, model)[0] - {source}:
            ways[place].add(target)
    earlier = _reach([entry.id], ways) - {source} if entry else set()
    if entry and entry.id == source:
        earlier = set()
    filled: set[str] = set()

    def in_time(rule: Rule) -> bool:
        event = rule.event
        if event.kind == "field_updated":
            watched = {f.id for f in map(model.field, event.fields) if f}
            places = {model.place[i] for i in watched}
            by_person = places & earlier or (START in places and earlier)
            return bool(watched & filled or by_person)
        if event.kind == "card_moved":
            return event.phase in {None, source} | earlier
        return event.phase is None or event.phase in earlier

    while True:
        found = {
            f.id
            for r in writers
            if can_match(r.condition, model) is not False and in_time(r)
            for w in r.writes
            if _has_content(w.value, model, filled, earlier)
            for f in [model.field(w.field)]
            if f
        }
        if found <= filled:
            return filled
        filled |= found


def _never_matches(rule: Rule, model: ProcessModel) -> bool:
    """Whether no card can satisfy the condition when the rule fires."""
    if can_match(rule.condition, model) is False:
        return True
    if rule.event.kind != "card_created" or not rule.condition.groups:
        return False
    # A new card has the start form only.
    later = {i for i, place in model.place.items() if place != START}
    if model.entry:
        later -= _filled_before(model.entry.id, model)

    def is_blank(reference: str) -> bool:
        item = model.field(reference)
        return item is not None and item.id in later

    return all(
        any(needs_content(e) and is_blank(e.field) for e in group)
        for group in rule.condition.groups
    )


def _blocked_on_arrival(
    rule: Rule, source: str, target: str, model: ProcessModel
) -> list[str]:
    """Required fields that nobody could fill before the rule fires."""
    if rule.event.kind not in {"card_created", "card_moved"}:
        return []
    if model.order[target] <= model.order[source]:
        return []
    required = [f for f in model.phases[source].fields if f.required]
    if not required:
        return []
    filled = _filled_before(source, model)
    here = {f.id for f in model.phases[source].fields} - filled
    values: dict[str, Value] = {i: None if i in here else UNKNOWN for i in model.fields}
    blank = [f for f in required if f.id in here]
    return sorted(f.label for f in blank if is_visible(f, model, values))


def _edges(model: ProcessModel, doubtful: bool = True) -> dict[str, set[str]]:
    """Ways between phases. ``doubtful`` keeps the rules that could not be read."""
    edges = {p.id: set(p.moves_to) & set(model.phases) for p in model.snapshot.phases}
    for rule, target in _internal_moves(model):
        if _never_matches(rule, model):
            continue
        if not doubtful and _unreadable(rule.condition, model):
            continue
        for source in source_phases(rule, model)[0]:
            if not _blocked_on_arrival(rule, source, target, model):
                edges[source].add(target)
    return edges


def _reach(start: Iterable[str], edges: dict[str, set[str]]) -> set[str]:
    seen, todo = set(start), list(start)
    while todo:
        for target in edges.get(todo.pop(), ()):
            if target not in seen:
                seen.add(target)
                todo.append(target)
    return seen


def final_phase(model: ProcessModel) -> CheckResult:
    result = CheckResult(inspected=len(model.snapshot.phases))
    if not model.final_phases:
        result.critical = True
        result.defects.append(
            Finding("pipe", "no phase is final", "Mark the last phase as final.")
        )
    elif model.entry in model.final_phases:
        result.critical = True
        result.defects.append(
            Finding(
                _phase(model.final_phases[0]),
                "it is final, so a new card is already finished",
                "Mark only the phases where the work is over as final.",
            )
        )
    return result


def _split(
    phases: Iterable[Phase], sure: set[str], maybe: set[str], problem: str, fix: str
) -> tuple[list[Finding], list[Finding]]:
    """Defects for phases outside ``maybe``, and doubts for those outside ``sure``."""
    defects, unknowns = [], []
    for phase in phases:
        if phase.id not in sure:
            finding = Finding(_phase(phase), problem, fix)
            (unknowns if phase.id in maybe else defects).append(finding)
    return defects, unknowns


def reachable(model: ProcessModel) -> CheckResult:
    result = CheckResult(inspected=len(model.snapshot.phases))
    if model.entry is None:
        return result
    start = [model.entry.id]
    result.defects, result.unknowns = _split(
        model.snapshot.phases,
        _reach(start, _edges(model, doubtful=False)),
        _reach(start, _edges(model)),
        "no card can get here",
        "Connect a phase to it, or remove it.",
    )
    return result


def _can_finish(model: ProcessModel, doubtful: bool) -> set[str]:
    backwards: dict[str, set[str]] = {}
    for source, targets in _edges(model, doubtful).items():
        for target in targets:
            backwards.setdefault(target, set()).add(source)
    return _reach([p.id for p in model.final_phases], backwards)


def finishes(model: ProcessModel) -> CheckResult:
    result = CheckResult(inspected=len(model.work_phases))
    if not model.final_phases or model.entry is None:
        return result
    sure, maybe = _can_finish(model, False), _can_finish(model, True)
    result.critical = model.entry.id not in maybe
    result.critical_unknown = model.entry.id not in sure
    result.defects, result.unknowns = _split(
        model.work_phases,
        sure,
        maybe,
        "a card here can never finish",
        "Give the phase a way to a final phase.",
    )
    return result


def final_stays_final(model: ProcessModel) -> CheckResult:
    finals = {p.id for p in model.final_phases}
    result = CheckResult(inspected=len(finals))
    for rule, target in _internal_moves(model):
        sources, specific = source_phases(rule, model)
        # A rule for every phase also catches the cards that enter a final one.
        every = rule.event.kind == "card_moved" and rule.event.phase is None
        if target in finals or not (every or (specific and sources & finals)):
            continue
        if _never_matches(rule, model):
            continue
        finding = Finding(
            _rule(rule),
            "it takes cards out of a final phase",
            "Start the rule from a work phase, or make that phase not final.",
        )
        doubt = _unreadable(rule.condition, model)
        (result.unknowns if doubt else result.defects).append(finding)
    return result


def _bad_references(rule: Rule, model: ProcessModel) -> list[str]:
    problems = []
    fields = list(rule.event.fields)
    fields += [w.field for w in rule.writes if not rule.external]
    tested = [e.field for e in rule.condition.expressions]
    if any(map(model.is_missing, fields)) or any(map(model.is_dangling, tested)):
        problems.append("it uses a field that does not exist")
    phases = [rule.event.phase] if rule.event.phase else []
    if not rule.external:
        phases += list(rule.moves_to)
    if any(p not in model.phases for p in phases):
        problems.append("it uses a phase that does not exist")
    if rule.event.kind == "field_updated" and not rule.event.fields:
        problems.append("it waits for a field change and names no field")
    return problems


def references_exist(model: ProcessModel) -> CheckResult:
    result = CheckResult(inspected=len(model.active_rules))
    for rule in model.active_rules:
        for problem in _bad_references(rule, model):
            result.critical = True
            result.defects.append(
                Finding(_rule(rule), problem, "Choose one that exists in this pipe.")
            )
    return result


def _unreadable(condition: Condition, model: ProcessModel) -> bool:
    return (
        not condition.readable
        or any(e.operation not in OPERATIONS for e in condition.expressions)
        or has_unclear_number(condition, model)
    )


def conditions_can_match(model: ProcessModel) -> CheckResult:
    result = CheckResult(inspected=len(model.active_rules))
    for rule in model.active_rules:
        if _bad_references(rule, model):
            continue
        if _never_matches(rule, model):
            result.defects.append(
                Finding(
                    _rule(rule),
                    "no card can satisfy its condition when it fires",
                    "Compare with an option that exists, remove tests that contradict "
                    "each other, and wait for the fields that it reads.",
                )
            )
        elif _unreadable(rule.condition, model):
            result.unknowns.append(
                Finding(_rule(rule), "its condition could not be read", "")
            )
    return result


def enabled(model: ProcessModel) -> CheckResult:
    """A move that is off and that no active rule makes. Agents are optional.

    An active rule replaces it when some card satisfies both conditions.
    """
    moves = [
        r
        for r in model.snapshot.rules
        if not (r.by_agent or r.external) and set(r.moves_to) & set(model.phases)
    ]
    result = CheckResult(inspected=len(moves))
    off = [r for r in moves if not r.active]
    made: dict[tuple[str, str], list[Rule]] = {}
    for rule, target in _internal_moves(model) if off else []:
        if not _never_matches(rule, model):
            for source in source_phases(rule, model)[0]:
                made.setdefault((source, target), []).append(rule)
    ways = [
        [(s, t) for s in source_phases(r, model)[0] for t in r.moves_to if s != t]
        for r in off
    ]
    pairs = sum(len(made.get(way, ())) for each in ways for way in each)
    if pairs > MAX_PAIRS:
        result.unresolved = True
        result.unknowns.append(
            Finding("automations", "there are too many of them to compare", "")
        )
        return result
    limit = max(MIN_COMBINATIONS, MAX_COMBINATIONS // max(1, pairs))
    for rule, each in zip(off, ways, strict=True):
        found = [
            {
                can_overlap((rule.condition, other.condition), model, limit)
                for other in made.get(way, ())
            }
            for way in each
        ]
        open_ways = [overlaps for overlaps in found if True not in overlaps]
        if not open_ways:
            continue
        doubt = all(None in overlaps for overlaps in open_ways)
        (result.unknowns if doubt else result.defects).append(
            Finding(
                _rule(rule),
                "it should move the card and it is turned off",
                "Turn it on, or delete it if the process does not need it.",
            )
        )
    return result


def _arrival(event: Event, model: ProcessModel) -> Event:
    """A new card also enters the first phase, so both events come together."""
    if event.kind == "card_created" and model.entry:
        return Event("card_moved", phase=model.entry.id)
    return event


def _same_event(left: Rule, right: Rule, model: ProcessModel) -> bool:
    a, b = _arrival(left.event, model), _arrival(right.event, model)
    if a.kind != b.kind:
        return False
    if a.kind == "field_updated":
        ids = [{f.id for f in map(model.field, event.fields) if f} for event in (a, b)]
        return bool(ids[0] & ids[1])
    if a.kind in {"card_moved", "card_left_phase"}:
        return a.phase is None or b.phase is None or a.phase == b.phase
    return False


def no_conflicts(model: ProcessModel) -> CheckResult:
    moves = [(r, t) for r, t in _internal_moves(model) if not r.by_agent]
    result = CheckResult(inspected=len(moves))
    rivals = (
        (left, right)
        for (left, to_left), (right, to_right) in combinations(moves, 2)
        if to_left != to_right and _same_event(left, right, model)
    )
    pairs = list(islice(rivals, MAX_PAIRS + 1)) if len(moves) <= MAX_MOVES else []
    if len(moves) > MAX_MOVES or len(pairs) > MAX_PAIRS:
        result.unresolved = True
        result.unknowns.append(
            Finding("automations", "there are too many of them to compare", "")
        )
        return result
    # The same share for each pair, so the order of the rules does not matter.
    limit = max(MIN_COMBINATIONS, MAX_COMBINATIONS // max(1, len(pairs)))
    for left, right in pairs:
        overlap = can_overlap((left.condition, right.condition), model, limit)
        if overlap is False:
            continue
        where = " and ".join(sorted([_rule(left), _rule(right)]))
        finding = Finding(
            where,
            "both can move the same card to different phases",
            "Make the conditions exclude each other.",
        )
        (result.defects if overlap else result.unknowns).append(finding)
    return result


def _values_when(condition: Condition, model: ProcessModel) -> dict[str, Value]:
    """What is known about a card that satisfies the condition."""
    values: dict[str, Value] = dict.fromkeys(model.fields, UNKNOWN)
    if len(condition.groups) == 1:
        for test in sorted(condition.groups[0], key=lambda t: t.value):
            item = model.field(test.field)
            if item and test.operation == "equals" and test.value:
                values[item.id] = test.value
    return values


def _demanded(
    rule: Rule, source: str, model: ProcessModel, limit: int
) -> tuple[set[str], set[str]]:
    """Required fields that can hold back the rule, and those that perhaps can."""
    values = _values_when(rule.condition, model)
    sure, perhaps = set(), set()
    for item in model.phases[source].fields:
        if not item.required or item.id in _filled_before(source, model):
            continue
        visible = is_visible(item, model, values)
        if visible is None:
            shown = when_visible(item, model, True)
            if shown is not None:
                visible = can_overlap((rule.condition, shown), model, limit)
        if visible is not False:
            (perhaps if visible is None else sure).add(item.id)
    return sure, perhaps


def survives_fill_order(model: ProcessModel) -> CheckResult:
    """A rule that an empty field blocks must fire again when that field is filled."""
    moves = [
        (r, t)
        for r, t in _internal_moves(model)
        if r.event.kind == "field_updated" and not r.by_agent
    ]
    result = CheckResult(inspected=len(moves))
    # The same share for each pair of a rule and a field, whatever their order.
    required = sum(f.required for f in model.fields.values())
    share = MAX_DEMAND_COMBINATIONS // max(1, len(moves) * required)
    limit = min(MAX_COMBINATIONS, max(MIN_COMBINATIONS, share))
    # Rules with the same move and condition can cover the orders together.
    pairs: dict[Any, list[Rule]] = {}
    for rule, target in moves:
        key = (target, condition_key(rule.condition, model))
        pairs.setdefault(key, []).append(rule)
    for rule, target in moves:
        sources, specific = source_phases(rule, model)
        if not specific or len(sources) != 1 or _never_matches(rule, model):
            continue
        source = next(iter(sources))
        twins = pairs[target, condition_key(rule.condition, model)]
        watched = {f.id for r in twins for f in map(model.field, r.event.fields) if f}
        needed = {
            f.id
            for f in (model.field(e.field) for e in rule.condition.expressions)
            if f is not None and model.place[f.id] == source
        }
        perhaps: set[str] = set()
        if model.order[target] > model.order[source]:
            demanded, perhaps = _demanded(rule, source, model, limit)
            needed |= demanded
        late = needed - watched
        found = result.defects if late else result.unknowns
        labels = sorted(model.fields[i].label for i in late or perhaps - watched)
        if labels:
            names = ", ".join(f'"{label}"' for label in labels)
            found.append(
                Finding(
                    _rule(rule),
                    f"the card stays stuck when {names} is filled last",
                    "Add every field that the move needs to the trigger.",
                )
            )
    for rule, target in _internal_moves(model):
        sources, specific = source_phases(rule, model)
        if not specific or rule.by_agent or _never_matches(rule, model):
            continue
        for source in sorted(sources, key=model.order.__getitem__):
            blockers = _blocked_on_arrival(rule, source, target, model)
            if blockers:
                names = ", ".join(f'"{label}"' for label in blockers)
                result.inspected += 1
                result.defects.append(
                    Finding(
                        _rule(rule),
                        f"it fires before anyone can fill {names}, and does not retry",
                        "Start it when the required fields of the phase are filled.",
                    )
                )
    return result


def no_loops(model: ProcessModel) -> CheckResult:
    """Unconditional rules that move a card around a circle."""
    edges: dict[str, set[str]] = {}
    result = CheckResult()
    for rule, target in _internal_moves(model):
        if rule.event.kind != "card_moved" or rule.condition.groups or rule.by_agent:
            continue
        if rule.condition.never or not rule.condition.readable:
            continue
        result.inspected += 1
        sources = [rule.event.phase] if rule.event.phase else list(model.phases)
        for source in map(str, sources):
            if source not in model.phases:
                continue
            blocked = _blocked_on_arrival(rule, source, target, model)
            if source != target and not blocked:
                edges.setdefault(source, set()).add(target)
    looping = [p for p in edges if p in _reach(edges[p], edges)]
    if looping:
        names = ", ".join(_phase(model.phases[p]) for p in model.order if p in looping)
        result.defects.append(
            Finding(
                names,
                "automations move the card around without an end",
                "Remove one of the rules, or give it a condition.",
            )
        )
    return result


def _none_shown(fields: Iterable[Field], model: ProcessModel) -> bool | None:
    """Whether people see none of the fields. None if a field rule is not clear."""
    unclear = {
        item.id
        for rule in model.snapshot.field_rules
        if _unreadable(rule.condition, model)
        for item in (model.field(a.field) for a in rule.actions)
        if item is not None
    }
    shown = [f for f in fields if not is_always_hidden(f, model)]
    if not shown:
        return True
    values = dict.fromkeys(model.fields, UNKNOWN)
    doubtful = [f.id in unclear and not is_visible(f, model, values) for f in shown]
    return None if all(doubtful) else False


def intake_form(model: ProcessModel) -> CheckResult:
    form = model.snapshot.start_form
    result = CheckResult(inspected=len(form))
    empty = _none_shown(form, model)
    if empty is not False:
        (result.defects if empty else result.unknowns).append(
            Finding(
                "start form",
                "it asks for nothing",
                "Ask for the data that the first decision needs.",
            )
        )
    return result


def required_fields(model: ProcessModel) -> CheckResult:
    """The form or a work phase requires some field that a person can see."""
    fields = [*model.snapshot.start_form]
    fields += [f for p in model.work_phases for f in p.fields]
    result = CheckResult(inspected=len(fields))
    missing = _none_shown((f for f in fields if f.required), model)
    if missing is not False:
        (result.defects if missing else result.unknowns).append(
            Finding(
                "pipe",
                "no field is required, so an empty card can go to the end",
                "Require the data that the process cannot work without.",
            )
        )
    return result


def choice_options(model: ProcessModel) -> CheckResult:
    choices = [f for f in model.fields.values() if f.type in CHOICE_TYPES]
    result = CheckResult(inspected=len(choices))
    for item in choices:
        options = [fold(o) or o for o in item.options]
        if not options or len(set(options)) != len(options):
            result.defects.append(
                Finding(
                    f'field "{item.label}"',
                    "its options are missing or repeated",
                    "List distinct options.",
                )
            )
    return result


def field_rules_work(model: ProcessModel) -> CheckResult:
    result = CheckResult(inspected=len(model.snapshot.field_rules))
    for rule in model.snapshot.field_rules:
        references = [e.field for e in rule.condition.expressions]
        references += [a.field for a in rule.actions]
        broken = not rule.actions or any(model.is_dangling(r) for r in references)
        if broken or can_match(rule.condition, model) is False:
            result.defects.append(
                Finding(
                    f'field rule "{rule.name}"',
                    "it can never take effect",
                    "Point it at fields and options that exist.",
                )
            )
        elif _unreadable(rule.condition, model):
            result.unknowns.append(
                Finding(f'field rule "{rule.name}"', "it could not be read", "")
            )
    return result


def card_title(model: ProcessModel) -> CheckResult:
    title = model.snapshot.title_field
    result = CheckResult(inspected=1)
    if title is None or model.is_dangling(title):
        result.defects.append(
            Finding(
                "pipe",
                "no field gives the card its title",
                "Choose the field that identifies the case.",
            )
        )
    return result


def distinct_labels(model: ProcessModel) -> CheckResult:
    result = CheckResult(inspected=len(model.fields))
    places = [("start form", model.snapshot.start_form)]
    places += [(_phase(p), p.fields) for p in model.snapshot.phases]
    for where, fields in places:
        counts = Counter(fold(f.label) or f.label for f in fields)
        for label, count in sorted(counts.items()):
            if count > 1 or not label:
                result.defects.append(
                    Finding(
                        where,
                        "it has fields with the same label or no label",
                        "Give each field its own label.",
                    )
                )
    return result


def _per_work_phase(
    model: ProcessModel, passes: Callable[[Phase], bool], problem: str, fix: str
) -> CheckResult:
    result = CheckResult(inspected=len(model.work_phases))
    for phase in model.work_phases:
        if not passes(phase):
            result.defects.append(Finding(_phase(phase), problem, fix))
    return result


def time_limits(model: ProcessModel) -> CheckResult:
    return _per_work_phase(
        model,
        lambda phase: phase.sla_seconds > 0,
        "it has no time limit",
        "Set the time that a card may stay in the phase.",
    )


def instructions(model: ProcessModel) -> CheckResult:
    return _per_work_phase(
        model,
        lambda phase: len(set(words(phase.description))) >= MIN_INSTRUCTION_WORDS,
        "it does not say who does what",
        "Describe the owner and the work of the phase.",
    )


def _left_by_hand(phase: Phase, model: ProcessModel, goes: set[str]) -> bool:
    """Whether people move the card on. ``goes`` has the targets that rules reach.

    A rule that takes one of the ways that people have replaces them. A rule that jumps
    to another place does not.
    """
    here = model.order[phase.id]
    ahead = {t for t in phase.moves_to if model.order.get(t, here) > here}
    return not goes or bool(ahead) and not goes & set(phase.moves_to)


def handoffs(model: ProcessModel) -> CheckResult:
    """A phase that people leave by hand names a phase that the card can go to."""
    goes: dict[str, set[str]] = {}
    for rule, target in _internal_moves(model):
        sources, specific = source_phases(rule, model)
        if specific and not _never_matches(rule, model):
            for source in sources:
                if not _blocked_on_arrival(rule, source, target, model):
                    goes.setdefault(source, set()).add(target)
    manual = [
        p for p in model.work_phases if _left_by_hand(p, model, goes.get(p.id, set()))
    ]
    result = CheckResult(inspected=len(manual))
    for phase in manual:
        targets = [model.phases[t].name for t in phase.moves_to if t in model.phases]
        if not any(contains_phrase(phase.description, name) for name in targets):
            result.defects.append(
                Finding(
                    _phase(phase),
                    "people move the card by hand and nothing says where to",
                    "Name the next phase in the description.",
                )
            )
    return result


def _distinct_names(names: list[str], where: str) -> CheckResult:
    result = CheckResult(inspected=len(names))
    folded = [fold(n) or n for n in names]
    if any(not n for n in folded) or len(set(folded)) != len(folded):
        result.defects.append(
            Finding(where, "some names are empty or repeated", "Use distinct names.")
        )
    return result


def phase_names(model: ProcessModel) -> CheckResult:
    return _distinct_names([p.name for p in model.snapshot.phases], "phases")


def rule_names(model: ProcessModel) -> CheckResult:
    # fold() drops "->" and "<=", so compare the exact names.
    names = [r.name.casefold() for r in model.snapshot.rules if not r.by_agent]
    result = CheckResult(inspected=len(names))
    if "" in names or len(set(names)) != len(names):
        result.defects.append(
            Finding(
                "automations", "some names are empty or repeated", "Use distinct names."
            )
        )
    return result


def decision_help(model: ProcessModel) -> CheckResult:
    triggers = {
        f.id
        for rule, _ in _internal_moves(model)
        for f in map(model.field, rule.event.fields)
        if f is not None and f.type in CHOICE_TYPES
    }
    result = CheckResult(inspected=len(triggers))
    for item in model.fields.values():
        if item.id in triggers and not words(item.description):
            result.defects.append(
                Finding(
                    f'field "{item.label}"',
                    "it moves the card and does not say so",
                    "Say in the help text what each option does.",
                )
            )
    return result


# A template, a masked value or "<your token>" is not a credential.
_NAME = r"[^\W\d][^\W\d-]*(?:-[^\W\d]+)*"
_TEMPLATE = re.compile(
    rf"%\{{|\{{\{{|\$\{{|(?:<{_NAME}>?|\[{_NAME}\]|\({_NAME}\))[.,;:]*\Z"
)
_MASKED = re.compile(r"\*{3,}|•{3,}|\.{3,}|…")
_FILLER = re.compile(r"x{4,}", re.IGNORECASE)
# "8-character" and "8-16-characters" tell how long the value must be.
_UNIT = r"char(?:acter)?s?|caracter(?:es)?|d[ií]gitos?|digits?|letters?|letras?"
_LENGTH = re.compile(
    rf"\d+(?:[-\u2010-\u2014]\d+)?[-\u2010-\u2014](?:{_UNIT})(?:-long)?[.,;:)]*\Z",
    re.IGNORECASE,
)
_LABEL = r"\b(?i:password|passwd|senha|secret|token|api[ _-]?key|chave de api)\b"
_VALUE = r"[^\s\"']"
# These two look at the whole value first and at its content later, because a pattern
# that does both at once takes too long on a long text.
_TOKEN_LIKE = re.compile(r"(?<![\w-])(?=([\w-]{11,}\.[\w-]{8,}\.[\w-]{8,}))")
_JWT = re.compile(r"\beyJ[\w-]{8,}\.")
_LABELED = re.compile(
    rf"{_LABEL}[\"']?\s*(?:[:=]|\bis\b|\bé\b)\s*[\"']?({_VALUE}{{8,}})"
)
# A plain word after a colon can be help text ("Password: required"), so there the value
# needs a digit or a capital in the middle. The same goes for a space after an equals
# sign ("Senha = obrigatória").
_NOT_A_WORD = re.compile(r"\d|[a-z][A-Z]")
_SECRETS = (
    re.compile(r"(-----BEGIN [A-Z ]*PRIVATE KEY-----)"),
    re.compile(r"\b((?:AKIA|ASIA)[0-9A-Z]{16})\b"),
    re.compile(r"\b((?:sk|pk|ghp|gho|xoxb|xoxp|glpat)[-_][\w-]{16,})"),
    re.compile(r"\bbearer\s+([\w.~+/-]{20,})", re.IGNORECASE),
    re.compile(rf"{_LABEL}[\"']?=[\"']?({_VALUE}{{8,}})"),
)


def _is_placeholder(value: str) -> bool:
    if _TEMPLATE.match(value) or _MASKED.search(value) or _LENGTH.match(value):
        return True
    rest = _FILLER.sub("", value).rstrip(".,;:")
    # A row of one symbol is a mask. A row of one digit or letter can be a real password.
    return len(rest) < 8 or (len(set(rest)) == 1 and not rest[0].isalnum())


def _suspects(text: str) -> Iterator[str]:
    for pattern in _SECRETS:
        yield from (m.group(1) for m in pattern.finditer(text))
    for pattern, content in ((_TOKEN_LIKE, _JWT), (_LABELED, _NOT_A_WORD)):
        found = (m.group(1) for m in pattern.finditer(text))
        yield from (value for value in found if content.search(value))


def has_secret(text: str) -> bool:
    return any(not _is_placeholder(value) for value in _suspects(text))


def no_secrets(model: ProcessModel) -> CheckResult:
    snap = model.snapshot
    texts = [("pipe", f"{snap.name}\n{snap.description}")]
    texts += [("a phase", f"{p.name}\n{p.description}") for p in snap.phases]
    texts += [
        ("a field", "\n".join([f.label, f.description, *f.options]))
        for f in model.fields.values()
    ]
    for rule in snap.rules:
        parts = [rule.name, rule.text, *(w.value or "" for w in rule.writes)]
        parts += [e.value for e in rule.condition.expressions]
        texts.append(("an automation or agent", "\n".join(parts)))
    for shown in snap.field_rules:
        parts = [shown.name, *(e.value for e in shown.condition.expressions)]
        texts.append(("a field rule", "\n".join(parts)))
    result = CheckResult(inspected=len(texts))
    for where, text in texts:
        if has_secret(text):
            result.critical = True
            # The name could hold the credential, so the finding does not quote it.
            result.defects.append(
                Finding(
                    where,
                    "it shows a credential in plain text",
                    "Revoke the credential and store the new one in a connection.",
                )
            )
    return result


CHECKS: dict[str, Check] = {
    "flow.final_phase": final_phase,
    "flow.reachable": reachable,
    "flow.finishes": finishes,
    "flow.final_stays_final": final_stays_final,
    "rules.enabled": enabled,
    "rules.references_exist": references_exist,
    "rules.conditions_can_match": conditions_can_match,
    "rules.no_conflicts": no_conflicts,
    "rules.survives_fill_order": survives_fill_order,
    "rules.no_loops": no_loops,
    "data.intake_form": intake_form,
    "data.required_fields": required_fields,
    "data.choice_options": choice_options,
    "data.field_rules_work": field_rules_work,
    "data.card_title": card_title,
    "data.distinct_labels": distinct_labels,
    "ownership.time_limits": time_limits,
    "ownership.instructions": instructions,
    "ownership.handoffs": handoffs,
    "clarity.phase_names": phase_names,
    "clarity.rule_names": rule_names,
    "clarity.decision_help": decision_help,
    "safety.no_secrets": no_secrets,
}
