from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from process_benchmark_support import SCENARIOS, rate, reference

from process_benchmark.conditions import can_match, evaluate
from process_benchmark.model import ProcessModel
from process_benchmark.snapshot import (
    Condition,
    Expression,
    SnapshotError,
    load_json,
    parse_snapshot,
)
from process_benchmark.text import parse_number

SOURCE = Path(__file__).parents[1] / "src"


def _renumber(raw: dict[str, Any]) -> dict[str, Any]:
    text = json.dumps(raw)
    ids = [f["id"] for f in raw["start_form"]]
    ids += [f["id"] for p in raw["phases"] for f in p.get("fields", [])]
    ids += [p["id"] for p in raw["phases"]]
    for item in ids:
        text = text.replace(f'"{item}"', f'"7{item}7"')
    return json.loads(text)


def _shuffle(raw: dict[str, Any]) -> dict[str, Any]:
    order = random.Random(7)
    order.shuffle(raw["rules"])
    for phase in raw["phases"]:
        order.shuffle(phase["moves_to"])
    for item in raw["rules"]:
        for group in item["condition"].get("any_of", []):
            order.shuffle(group)
    return raw


@pytest.mark.unit
@pytest.mark.parametrize("name", SCENARIOS)
@pytest.mark.parametrize("change", [_renumber, _shuffle])
def test_ids_and_list_order_do_not_change_the_result(
    name: str, change: Callable[[dict[str, Any]], dict[str, Any]]
) -> None:
    assert rate(change(reference(name)), name) == rate(reference(name), name)


@pytest.mark.unit
def test_phase_order_and_content_change_the_hash() -> None:
    first = rate(reference())["input_sha256"]
    swapped, renamed = reference(), reference()
    swapped["phases"][1:3] = reversed(swapped["phases"][1:3])
    renamed["phases"][0]["name"] = "Intake"
    hashes = {first, rate(swapped)["input_sha256"], rate(renamed)["input_sha256"]}
    assert len(hashes) == 3


@pytest.mark.unit
def test_line_ends_and_composed_accents_are_equal() -> None:
    left, right = reference(), reference()
    left["description"] = "Solicita\u00e7\u00e3o de compra\ncom aprova\u00e7\u00e3o"
    right["description"] = (
        "Solicitac\u0327a\u0303o de compra\r\ncom aprovac\u0327a\u0303o "
    )
    assert rate(left) == rate(right)


@pytest.mark.unit
def test_output_is_byte_identical_across_processes(tmp_path: Path) -> None:
    raw = reference()
    raw["rules"][0]["moves_to"] = ["99"]
    raw["phases"][2].pop("description")
    file = tmp_path / "snapshot.json"
    file.write_text(json.dumps(raw), encoding="utf-8")
    command = [sys.executable, "-m", "process_benchmark", "score", str(file), "--json"]
    command += ["--scenario", "purchase-approval"]
    outputs = {
        subprocess.run(
            command,
            capture_output=True,
            check=True,
            env=os.environ | {"PYTHONHASHSEED": seed, "PYTHONPATH": str(SOURCE)},
        ).stdout
        for seed in ("0", "1", "4242")
    }
    assert len(outputs) == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("5000.00", "5000"),
        ("5.000,00", "5000"),
        ("5,000.01", "5000.01"),
        ("R$ 1.234.567,89", "1234567.89"),
        ("1.234.567", "1234567"),
        ("0.125", "0.125"),
        ("-3,5", "-3.5"),
        ("5.000", None),
        ("5,000", None),
        ("10 or 20", None),
        ("", None),
        ("many", None),
    ],
)
def test_parse_number(text: str, value: str | None) -> None:
    assert parse_number(text) == (None if value is None else Decimal(value))


def _tests(*tests: tuple[str, str, str]) -> Condition:
    return Condition(groups=(tuple(Expression(*t) for t in tests),))


@pytest.mark.unit
@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        (_tests(("103", "number_greater_than", "5000")), True),
        (
            _tests(
                ("103", "number_greater_than", "5000"),
                ("103", "number_less_than", "5000.01"),
            ),
            False,
        ),
        (_tests(("201", "equals", "Approved"), ("201", "equals", "Rejected")), False),
        (_tests(("201", "equals", "approved ")), True),
        (_tests(("201", "equals", "Maybe")), False),
        (_tests(("202", "present", ""), ("202", "blank", "")), False),
        (_tests(("103", "equals", "10"), ("103", "number_less_than", "5")), False),
        (_tests(("103", "date_is_today", "")), None),
        (_tests(("103", "new_operator", "")), None),
        (_tests(("103", "number_less_than", "5.000")), None),
        (_tests(("999", "present", "")), False),
        (_tests(("301.302", "present", "")), None),
        # Nothing is left to choose once every option is excluded.
        (
            _tests(
                ("201", "not_equals", "Approved"),
                ("201", "not_equals", "Rejected"),
                ("201", "present", ""),
            ),
            False,
        ),
        (_tests(("201", "not_equals", "Approved"), ("201", "present", "")), True),
        # 5000.01 is the only currency value between these two.
        (
            _tests(
                ("103", "number_greater_than", "5000"),
                ("103", "number_less_than", "5000.02"),
            ),
            True,
        ),
        (
            _tests(
                ("102", "number_greater_than", "5"), ("102", "number_less_than", "5")
            ),
            False,
        ),
        (_tests(("104", "equals", "10"), ("104", "equals", "10.0")), False),
        (_tests(("103", "equals", "10"), ("103", "equals", "10.0")), True),
        (Condition(readable=False), None),
        (Condition(never=True), False),
        (Condition(), True),
    ],
)
def test_can_match(condition: Condition, expected: bool | None) -> None:
    model = ProcessModel(parse_snapshot(reference()))
    assert can_match(condition, model) is expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("test", "value", "expected"),
    [
        (("201", "equals", "Approved"), "APPROVED", True),
        (("201", "not_equals", "Approved"), None, True),
        (("202", "string_contains", "late"), "Too LATE", True),
        (("202", "blank", ""), " ", True),
        (("103", "number_less_than", "5000.01"), "5000.00", True),
        (("103", "number_greater_than", "5000"), "5000.00", False),
        (("103", "equals", "5000"), "5.000,00", True),
        (("103", "date_is_before", "2030-01-01"), "2029-01-01", None),
    ],
)
def test_evaluate(test: tuple[str, str, str], value: str | None, expected: Any) -> None:
    model = ProcessModel(parse_snapshot(reference()))
    assert evaluate(_tests(test), model, {test[0]: value}) is expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "data",
    [
        b"{",
        b"\xff\xfe",
        b'{"schema_version": 1, "schema_version": 1}',
        b'{"schema_version": NaN}',
        pytest.param(b"[" * 200_000, id="deep"),
        b"[]",
        b'{"schema_version": 1, "name": "\\ud800"}',
        b"{}",
        b'{"schema_version": 2}',
        b'{"schema_version": 1, "surprise": 1}',
        b'{"schema_version": 1, "phases": {}}',
        b'{"schema_version": 1, "phases": [{"id": "1"}, {"id": "1"}]}',
        b'{"schema_version": 1, "phases": [{"id": 1}]}',
        b'{"schema_version": 1, "phases": [{"id": "1", "sla_seconds": -1}]}',
        b'{"schema_version": 1, "rules": [{"name": "x", "action": "y"}]}',
    ],
)
def test_bad_input_is_refused(data: bytes) -> None:
    with pytest.raises(SnapshotError):
        parse_snapshot(load_json(data))


@pytest.mark.unit
def test_token_is_replaced_once_in_the_hash() -> None:
    def rated(template: str) -> str:
        raw = reference()
        raw["start_form"][3]["id"] = "start/2"
        writes = [{"field": "103", "value": template}]
        event = {"kind": "card_created"}
        raw["rules"].append({"name": "w", "event": event, "action": "x"})
        raw["rules"][-1]["writes"] = writes
        return rate(raw)["input_sha256"]

    assert rated("%{103}") != rated("%{start/2}")


@pytest.mark.unit
@pytest.mark.parametrize("name", ["start", "start form", "missing", "phase-1"])
def test_id_of_a_phase_can_be_any_text(name: str) -> None:
    raw = json.loads(json.dumps(reference()).replace('"1"', json.dumps(name)))
    assert rate(raw, "purchase-approval") == rate(reference(), "purchase-approval")
