"""Read a live pipe through ``pipefy graphql exec`` and build a snapshot. Read only."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from typing import Any

from process_benchmark.model import ProcessModel, canonical, digest
from process_benchmark.snapshot import SCHEMA_VERSION, parse_snapshot

Query = Callable[[str, dict[str, Any]], dict[str, Any]]
TIMEOUT_SECONDS = 120
MAX_PAGES = 100
_SAME_CARD = {None, "", "%{id}"}

_FIELDS = "id internal_id uuid label type required options description help"
_CONDITION = (
    "condition { expressions_structure "
    "expressions { structure_id field_address operation value } }"
)
_FIELD_RULES = (
    f"fieldConditions {{ id name {_CONDITION} "
    "actions { actionId phaseFieldId whenEvaluator } }"
)
_EVENT = "event_params { fromPhaseId inPhaseId to_phase_id triggerFieldIds }"
PIPE_QUERY = f"""query($id: ID!) {{ pipe(id: $id) {{
  id uuid name description organizationId startFormPhaseId
  title_field {{ id internal_id }}
  start_form_fields {{ {_FIELDS} }}
  phases {{ id name index done description lateness_time
    cards_can_be_moved_to_phases {{ id }} fields {{ {_FIELDS} }} {_FIELD_RULES} }}
}} }}"""
START_FORM_QUERY = f"query($id: ID!) {{ phase(id: $id) {{ {_FIELD_RULES} }} }}"
RULES_QUERY = f"""query($org: ID!, $pipe: ID!, $after: String) {{
  automations(organizationId: $org, repoId: $pipe, first: 50, after: $after) {{
    pageInfo {{ hasNextPage endCursor }}
    nodes {{ id name active actionEnabled action_id event_id event_repo {{ id }}
      action_repo_v2 {{ ... on Pipe {{ id }} ... on Table {{ id }} }} {_EVENT}
      action_params {{ to_phase_id card_id field_map {{ fieldId inputMode value }}
        aiParams {{ value fieldIds }} }} {_CONDITION} }} }} }}"""
AGENTS_QUERY = f"""query($pipe: ID!, $after: String) {{
  aiAgents(repoUuid: $pipe, after: $after) {{
    pageInfo {{ hasNextPage endCursor }}
    edges {{ node {{ uuid name instruction disabledAt
      behaviors {{ id name active event_id {_EVENT} {_CONDITION}
        action_params {{ aiBehaviorParams {{ instruction
          actionsAttributes {{ actionType metadata {{ destinationPhaseId
            fieldsAttributes {{ fieldId }} }} }} }} }} }} }} }} }} }}"""


class CaptureError(RuntimeError):
    """The pipe could not be read. The message never repeats what the server said."""


def cli_query(command: Sequence[str]) -> Query:
    """Run queries with the Pipefy CLI, which owns the credentials."""
    program = shutil.which(command[0]) if command else None
    if program is None:
        raise CaptureError("the pipefy command was not found; install the CLI first")

    def run(document: str, variables: dict[str, Any]) -> dict[str, Any]:
        arguments = [program, *command[1:], "graphql", "exec", "--json"]
        arguments += ["-q", " ".join(document.split()), "--vars", json.dumps(variables)]
        try:
            done = subprocess.run(
                arguments,
                capture_output=True,
                timeout=TIMEOUT_SECONDS,
                check=False,
                env=os.environ | {"NO_COLOR": "1", "PYTHONIOENCODING": "utf-8"},
            )
        except (OSError, subprocess.TimeoutExpired):
            raise CaptureError("the pipefy command did not finish") from None
        if done.returncode != 0:
            raise CaptureError(
                f"the pipefy command failed with exit code {done.returncode}"
            )
        try:
            data = json.loads(done.stdout.decode("utf-8"))
        except ValueError:
            raise CaptureError("the pipefy command did not return JSON") from None
        if not isinstance(data, dict) or data.get("errors"):
            raise CaptureError("the API refused part of the query")
        return data

    return run


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _field(raw: dict[str, Any]) -> dict[str, Any]:
    aliases = [_text(raw.get("id")), _text(raw.get("uuid"))]
    return {
        "id": _text(raw.get("internal_id")) or _text(raw.get("id")),
        "label": _text(raw.get("label")),
        "type": _text(raw.get("type")),
        "required": bool(raw.get("required")),
        "options": [_text(o) for o in raw.get("options") or []],
        "description": "\n".join(
            _text(raw[k]) for k in ("description", "help") if raw.get(k)
        ),
        "aliases": [a for a in aliases if a],
    }


def _condition(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not raw:
        return {}
    structure = [g for g in raw.get("expressions_structure") or [] if g]
    tests = {_text(e.get("structure_id")): e for e in raw.get("expressions") or []}
    if not structure and not tests:
        return {}
    if not tests:
        return {"never": True}
    if not structure or any(_text(i) not in tests for g in structure for i in g):
        return {"readable": False}
    if any(
        not t.get("field_address") or not t.get("operation") for t in tests.values()
    ):
        # The editor saves one empty test when a rule has no condition.
        blank = all(
            not t.get("field_address") and not t.get("value") for t in tests.values()
        )
        return {} if blank else {"readable": False}
    return {
        "any_of": [
            [
                {
                    "field": _text(tests[_text(i)]["field_address"]),
                    "operation": _text(tests[_text(i)]["operation"]),
                    "value": _text(tests[_text(i)].get("value")),
                }
                for i in group
            ]
            for group in structure
        ]
    }


def _field_rule(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": _text(raw.get("name")),
        "condition": _condition(raw.get("condition")),
        "actions": [
            {
                "field": _text(a.get("phaseFieldId")),
                "show": _text(a.get("actionId")).casefold() == "show",
                "when": bool(a.get("whenEvaluator")),
            }
            for a in raw.get("actions") or []
        ],
    }


_EVENT_PHASE = {
    "card_moved": "to_phase_id",
    "card_left_phase": "fromPhaseId",
    "card_inbox_received_email": "inPhaseId",
}


def _event(raw: dict[str, Any], pipe_id: str) -> dict[str, Any]:
    params = raw.get("event_params") or {}
    kind = _text(raw.get("event_id")) or "unknown"
    where = _text((raw.get("event_repo") or {}).get("id"))
    if where and where != pipe_id:
        return {"kind": f"other_pipe:{kind}"}
    event: dict[str, Any] = {"kind": kind}
    if kind == "field_updated":
        event["fields"] = [_text(f) for f in params.get("triggerFieldIds") or []]
    phase = _text(params.get(_EVENT_PHASE.get(kind, "")))
    return event | ({"phase": phase} if phase else {})


def _automation(raw: dict[str, Any], pipe_id: str) -> dict[str, Any]:
    params = raw.get("action_params") or {}
    action = _text(raw.get("action_id")) or "unknown"
    target = _text((raw.get("action_repo_v2") or {}).get("id"))
    event = _event(raw, pipe_id)
    external = (bool(target) and target != pipe_id) or ":" in event["kind"]
    external |= params.get("card_id") not in _SAME_CARD
    external |= action in {"move_parent_card", "create_card", "create_connected_card"}
    writes = [
        {
            "field": _text(item.get("fieldId")),
            "value": item.get("value") if item.get("value") else None,
        }
        for item in params.get("field_map") or []
    ]
    ai = params.get("aiParams") or {}
    writes += [{"field": _text(f), "value": None} for f in ai.get("fieldIds") or []]
    moves = action.startswith("move_") and params.get("to_phase_id")
    return {
        "name": _text(raw.get("name")),
        "event": event,
        "action": action,
        "condition": _condition(raw.get("condition")),
        "active": bool(raw.get("active")) and raw.get("actionEnabled") is not False,
        "moves_to": [_text(moves)] if moves else [],
        "writes": writes,
        "external": external,
        "text": _text(ai.get("value")),
    }


def _behavior(
    raw: dict[str, Any], agent: dict[str, Any], pipe_id: str
) -> dict[str, Any]:
    params = (raw.get("action_params") or {}).get("aiBehaviorParams") or {}
    moves, writes = [], []
    for action in params.get("actionsAttributes") or []:
        metadata = action.get("metadata") or {}
        if action.get("actionType") == "move_card" and metadata.get(
            "destinationPhaseId"
        ):
            moves.append(_text(metadata["destinationPhaseId"]))
        if action.get("actionType") == "update_card":
            writes += [
                {"field": _text(f.get("fieldId")), "value": None}
                for f in metadata.get("fieldsAttributes") or []
            ]
    active = raw.get("active") is not False and not agent.get("disabledAt")
    return {
        "name": f"{_text(agent.get('name'))} / {_text(raw.get('name'))}",
        "event": _event(raw, pipe_id),
        "action": "ai_agent",
        "condition": _condition(raw.get("condition")),
        "active": active,
        "moves_to": moves,
        "writes": writes,
        "by_agent": True,
        "text": f"{_text(agent.get('instruction'))}\n{_text(params.get('instruction'))}",
    }


def _pages(
    query: Query, document: str, variables: dict[str, Any], key: str
) -> list[Any]:
    items: list[Any] = []
    after = None
    seen = set()
    for _ in range(MAX_PAGES):
        page = query(document, variables | {"after": after}).get(key)
        if not isinstance(page, dict):
            raise CaptureError(f"the API returned no {key}")
        found = page.get("nodes") or [
            e.get("node") if isinstance(e, dict) else None
            for e in page.get("edges") or []
        ]
        if any(
            not isinstance(i, dict) or not (i.get("id") or i.get("uuid")) for i in found
        ):
            raise CaptureError(f"the API returned an empty item in {key}")
        items += found
        info = page.get("pageInfo") or {}
        after = info.get("endCursor")
        if not info.get("hasNextPage"):
            return items
        if not after or after in seen:
            break
        seen.add(after)
    raise CaptureError(f"the API never finished the list of {key}")


def read_pipe(query: Query, pipe_id: str) -> dict[str, Any]:
    """One read. A part that cannot be read becomes a gap, never an empty list."""
    pipe = query(PIPE_QUERY, {"id": pipe_id}).get("pipe")
    if not isinstance(pipe, dict):
        raise CaptureError("the pipe does not exist, or this account cannot see it")
    phases = sorted(pipe.get("phases") or [], key=lambda p: p.get("index") or 0)
    gaps: list[dict[str, str]] = []

    def attempt(area: str, read: Callable[[], list[Any]]) -> list[Any]:
        try:
            return read()
        except CaptureError as exc:
            gaps.append({"area": area, "reason": str(exc)})
            return []

    def start_form_rules() -> list[Any]:
        phase = query(START_FORM_QUERY, {"id": pipe.get("startFormPhaseId")}).get(
            "phase"
        )
        if not isinstance(phase, dict):
            raise CaptureError("the API returned no start form")
        return phase.get("fieldConditions") or []

    # The API can list the rule of a phase field under the start form.
    field_rules = {
        r["id"]: r
        for r in attempt("field_rules", start_form_rules)
        + [r for p in phases for r in p.get("fieldConditions") or []]
    }
    ids = {"org": pipe.get("organizationId"), "pipe": pipe_id}
    rules = attempt("rules", lambda: _pages(query, RULES_QUERY, ids, "automations"))
    agents = attempt(
        "agents",
        lambda: _pages(query, AGENTS_QUERY, {"pipe": pipe.get("uuid")}, "aiAgents"),
    )
    title = pipe.get("title_field") or {}
    return {
        "schema_version": SCHEMA_VERSION,
        "name": _text(pipe.get("name")),
        "description": _text(pipe.get("description")),
        "title_field": _text(title.get("internal_id") or title.get("id")) or None,
        "start_form": [_field(f) for f in pipe.get("start_form_fields") or []],
        "phases": [
            {
                "id": _text(p.get("id")),
                "name": _text(p.get("name")),
                "done": bool(p.get("done")),
                "description": _text(p.get("description")),
                "sla_seconds": int(p.get("lateness_time") or 0),
                "moves_to": [
                    _text(t.get("id"))
                    for t in p.get("cards_can_be_moved_to_phases") or []
                ],
                "fields": [_field(f) for f in p.get("fields") or []],
            }
            for p in phases
        ],
        "field_rules": [_field_rule(r) for r in field_rules.values()],
        "rules": [_automation(r, pipe_id) for r in rules]
        + [_behavior(b, a, pipe_id) for a in agents for b in a.get("behaviors") or []],
        "gaps": gaps,
    }


def capture(query: Query, pipe_id: str) -> dict[str, Any]:
    """Read twice and refuse a pipe that changed in between."""
    if not pipe_id.isdigit():
        raise CaptureError("the pipe id must be a number")
    first, second = read_pipe(query, pipe_id), read_pipe(query, pipe_id)
    hashes = {
        digest(canonical(ProcessModel(parse_snapshot(s)))) for s in (first, second)
    }
    if len(hashes) > 1:
        raise CaptureError("the pipe changed during the read; capture it again")
    return second
