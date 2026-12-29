from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from process_benchmark import capture as module
from process_benchmark.capture import CaptureError, capture, cli_query, read_pipe
from process_benchmark.snapshot import parse_snapshot

BLANK = {
    "expressions_structure": [["0"]],
    "expressions": [
        {"structure_id": "0", "field_address": "", "operation": "", "value": ""}
    ],
}


def _field(number: int, label: str, kind: str = "short_text") -> dict[str, Any]:
    return {
        "id": label.lower(),
        "internal_id": str(number),
        "uuid": f"uuid-{number}",
        "label": label,
        "type": kind,
        "required": True,
        "options": None,
        "description": None,
    }


def _phase(number: int, name: str, targets: list[int]) -> dict[str, Any]:
    return {
        "id": str(number),
        "name": name,
        "index": float(number),
        "done": number == 2,
        "description": None,
        "lateness_time": 0,
        "cards_can_be_moved_to_phases": [{"id": str(t)} for t in targets],
        "fields": [],
        "fieldConditions": [],
    }


def _automation(number: int, **changes: Any) -> dict[str, Any]:
    base = {
        "id": str(number),
        "name": f"rule {number}",
        "active": True,
        "actionEnabled": True,
        "action_id": "move_single_card",
        "event_id": "card_moved",
        "event_repo": {"id": "10"},
        "action_repo_v2": {"id": "10"},
        "event_params": {"to_phase_id": "1", "triggerFieldIds": None},
        "action_params": {"to_phase_id": "2", "card_id": None, "field_map": None},
        "condition": BLANK,
    }
    return base | changes


class FakeApi:
    """Answers the four queries of a capture."""

    def __init__(self) -> None:
        self.pipe = {
            "id": "10",
            "uuid": "pipe-uuid",
            "name": "Requests",
            "description": None,
            "organizationId": "5",
            "startFormPhaseId": "9",
            "title_field": {"id": "item", "internal_id": "100"},
            "start_form_fields": [_field(100, "Item")],
            "phases": [_phase(2, "Done", []), _phase(1, "Doing", [2])],
        }
        self.pages = [[_automation(1)], [_automation(2)]]
        self.start_form_rules: list[dict[str, Any]] = []
        self.agents: list[dict[str, Any]] = []
        self.refuse = ""
        self.calls = 0

    def __call__(self, document: str, variables: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        if self.refuse and self.refuse in document:
            raise CaptureError("the API refused part of the query")
        if "automations(" in document:
            index = int(variables["after"] or 0)
            more = index + 1 < len(self.pages)
            info = {"hasNextPage": more, "endCursor": str(index + 1)}
            return {"automations": {"nodes": self.pages[index], "pageInfo": info}}
        if "aiAgents(" in document:
            edges = [{"node": a} for a in self.agents]
            return {"aiAgents": {"edges": edges, "pageInfo": {"hasNextPage": False}}}
        if "phase(id" in document:
            return {"phase": {"fieldConditions": self.start_form_rules}}
        return {"pipe": copy.deepcopy(self.pipe)}


@pytest.mark.unit
def test_capture_reads_every_page_and_orders_phases() -> None:
    snapshot = parse_snapshot(capture(FakeApi(), "10"))
    assert [p.name for p in snapshot.phases] == ["Doing", "Done"]
    assert [r.name for r in snapshot.rules] == ["rule 1", "rule 2"]
    assert snapshot.rules[0].condition.groups == ()
    assert snapshot.title_field == "100"
    assert snapshot.gaps == ()


@pytest.mark.unit
def test_field_rules_come_from_the_start_form_too() -> None:
    api = FakeApi()
    found = {
        "id": "1",
        "name": "Hide",
        "condition": None,
        "actions": [{"actionId": "hide", "phaseFieldId": "100", "whenEvaluator": True}],
    }
    api.start_form_rules = [found]
    api.pipe["phases"][1]["fieldConditions"] = [found]
    [rule] = parse_snapshot(capture(api, "10")).field_rules
    assert rule.actions[0].show is False


@pytest.mark.unit
@pytest.mark.parametrize(
    ("marker", "area"),
    [("automations(", "rules"), ("aiAgents(", "agents"), ("phase(id", "field_rules")],
)
def test_refused_part_becomes_a_gap(marker: str, area: str) -> None:
    api = FakeApi()
    api.refuse = marker
    assert [g["area"] for g in capture(api, "10")["gaps"]] == [area]


@pytest.mark.unit
def test_list_without_an_end_is_a_gap() -> None:
    api = FakeApi()

    def stuck(document: str, variables: dict[str, Any]) -> dict[str, Any]:
        data = api(document, variables | {"after": None})
        if "automations" in data:
            data["automations"]["pageInfo"] = {"hasNextPage": True, "endCursor": "1"}
        return data

    assert [g["area"] for g in read_pipe(stuck, "10")["gaps"]] == ["rules"]


@pytest.mark.unit
def test_pipe_that_changes_during_the_read_is_refused() -> None:
    api = FakeApi()

    def moving(document: str, variables: dict[str, Any]) -> dict[str, Any]:
        api.pipe["name"] = f"Requests {api.calls}"
        return api(document, variables)

    with pytest.raises(CaptureError, match="changed"):
        capture(moving, "10")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"active": False}, {"active": False}),
        ({"actionEnabled": False}, {"active": False}),
        ({"action_repo_v2": {"id": "77"}}, {"external": True}),
        ({"event_repo": {"id": "77"}}, {"external": True}),
        (
            {"action_params": {"to_phase_id": "2", "card_id": "%{parent}"}},
            {"external": True},
        ),
        ({"condition": None}, {"condition": {}}),
        (
            {"condition": {"expressions": [], "expressions_structure": [["0"], ["0"]]}},
            {"condition": {"never": True}},
        ),
        (
            {
                "condition": {
                    "expressions_structure": [["3"]],
                    "expressions": [
                        {
                            "structure_id": "0",
                            "field_address": "1",
                            "operation": "present",
                        }
                    ],
                }
            },
            {"condition": {"readable": False}},
        ),
    ],
)
def test_automation_details(changes: dict[str, Any], expected: dict[str, Any]) -> None:
    api = FakeApi()
    api.pages = [[_automation(1, **changes)]]
    [found] = capture(api, "10")["rules"]
    assert {key: found[key] for key in expected} == expected


@pytest.mark.unit
def test_agent_behavior_becomes_a_rule() -> None:
    api = FakeApi()
    action = {"actionType": "move_card", "metadata": {"destinationPhaseId": "2"}}
    params = {"instruction": "Read it", "actionsAttributes": [action]}
    behavior = {
        "name": "Sort",
        "active": True,
        "event_id": "card_created",
        "event_params": None,
        "condition": None,
        "action_params": {"aiBehaviorParams": params},
    }
    api.agents = [
        {"uuid": "u", "name": "Helper", "instruction": "Help", "behaviors": [behavior]}
    ]
    found = parse_snapshot(capture(api, "10")).rules[-1]
    assert (found.by_agent, found.moves_to, found.active) == (True, ("2",), True)


@pytest.mark.unit
def test_missing_pipe_and_wrong_id_are_refused() -> None:
    api = FakeApi()
    api.pipe = None  # type: ignore[assignment]
    with pytest.raises(CaptureError, match="cannot see it"):
        capture(api, "10")
    with pytest.raises(CaptureError, match="number"):
        capture(api, "10; drop")


@pytest.mark.unit
def test_queries_are_read_only() -> None:
    documents = [v for k, v in vars(module).items() if k.endswith("_QUERY")]
    assert len(documents) == 4
    assert all(d.startswith("query") and "mutation" not in d for d in documents)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("import sys; sys.stderr.write('internal detail'); sys.exit(1)", "exit code 1"),
        ("print('internal detail')", "did not return JSON"),
        ('print(\'{"errors": ["internal detail"]}\')', "refused"),
    ],
)
def test_cli_failure_never_repeats_the_server(
    tmp_path: Path, body: str, message: str
) -> None:
    script = tmp_path / "fake.py"
    script.write_text(body, encoding="utf-8")
    with pytest.raises(CaptureError, match=message) as caught:
        cli_query([sys.executable, str(script)])("query { me { id } }", {})
    assert "internal detail" not in str(caught.value)


@pytest.mark.unit
def test_cli_receives_the_query_and_variables(tmp_path: Path) -> None:
    script = tmp_path / "fake.py"
    script.write_text(
        "import json, sys; print(json.dumps({'args': sys.argv[1:]}))", encoding="utf-8"
    )
    data = cli_query([sys.executable, str(script)])("query {\n  me }", {"id": "é"})
    assert data["args"][:4] == ["graphql", "exec", "--json", "-q"]
    assert data["args"][4] == "query { me }"
    assert json.loads(data["args"][6]) == {"id": "é"}


@pytest.mark.unit
def test_missing_cli_is_explained() -> None:
    with pytest.raises(CaptureError, match="install the CLI"):
        cli_query(["pipefy-that-does-not-exist"])
