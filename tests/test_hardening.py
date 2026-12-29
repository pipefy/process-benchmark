"""Bad input ends in one line and exit code 2, and in a short time."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from process_benchmark_support import losses, move_rule, rate, reference
from test_capture import FakeApi

from process_benchmark.capture import CaptureError, capture
from process_benchmark.cli import main
from process_benchmark.quality import has_secret
from process_benchmark.snapshot import parse_snapshot

SCENARIO = "purchase-approval"
SHAPE: dict[str, Any] = {"ensure_ascii": False, "indent": 2, "sort_keys": True}


def _save(path: Path, value: Any) -> str:
    path.write_text(json.dumps(value), encoding="utf-8")
    return str(path)


@pytest.fixture
def snapshot(tmp_path: Path) -> str:
    return _save(tmp_path / "in.json", reference())


@pytest.mark.unit
@pytest.mark.parametrize("out", ["no/such/r.json", ".", "in.json"])
def test_bad_output_place_is_refused_and_keeps_the_input(
    out: str, snapshot: str, tmp_path: Path
) -> None:
    before = Path(snapshot).read_bytes()
    assert main(["score", snapshot, "--out", str(tmp_path / out)]) == 2
    assert Path(snapshot).read_bytes() == before


@pytest.mark.unit
@pytest.mark.parametrize("command", ["", '"x'])
def test_bad_command_is_an_error(command: str) -> None:
    assert main(["capture", "1", "--command", command]) == 2


@pytest.mark.unit
@pytest.mark.parametrize(
    "bindings",
    [{"phases": {"\ud800": "0"}}, {"fields": {"decision": "\ud800"}}, [], {"x": {}}],
)
def test_bad_bindings_are_an_error(
    bindings: Any, snapshot: str, tmp_path: Path
) -> None:
    path = _save(tmp_path / "b.json", bindings)
    assert main(["score", snapshot, "--scenario", SCENARIO, "--bindings", path]) == 2


@pytest.mark.unit
@pytest.mark.parametrize(
    ("run", "result"),
    [
        ({"cost_usd": 1e999}, None),
        ({"cost_usd": -1}, None),
        ({"cost_usd": 10**309}, None),
        ({"generator": "\ud800"}, None),
        ({}, rate(reference(), SCENARIO) | {"benchmark": {"score": True}}),
        ({}, []),
        ({}, {"status": "complete", "benchmark": {"score": 90}}),
        ({"scenario": "purchase-aproval", "delivered": False}, None),
    ],
)
def test_bad_run_is_an_error(run: Any, result: Any, tmp_path: Path) -> None:
    good = {"generator": "A", "scenario": SCENARIO, "delivered": True}
    _save(tmp_path / "run.json", good | run)
    made = rate(reference(), SCENARIO) if result is None else result
    _save(tmp_path / "result.json", made)
    assert main(["compare", str(tmp_path)]) == 2


@pytest.mark.unit
def test_json_output_does_not_control_the_terminal(
    snapshot: str, tmp_path: Path, capfdbinary: pytest.CaptureFixture[bytes]
) -> None:
    name = "a\x9b31m\u202eb\x1b[31m"
    run = {"generator": name, "scenario": SCENARIO, "delivered": True}
    _save(tmp_path / "run.json", run)
    _save(tmp_path / "result.json", rate(reference(), SCENARIO))
    assert main(["compare", str(tmp_path)]) == 0
    text = capfdbinary.readouterr().out.decode("utf-8")
    assert not set("\x9b\u202e\x1b") & set(text)
    assert list(json.loads(text)["generators"]) == [name]


@pytest.mark.unit
@pytest.mark.parametrize(
    "text", ["a" * 100_000, "token:" * 20_000, "eyJaaaaaaaa-" * 20_000]
)
def test_long_text_ends_quickly(text: str) -> None:
    raw = reference()
    raw["phases"][1] |= {"name": text, "description": ""}  # So a finding quotes it.
    started = time.perf_counter()
    rate(raw)
    assert time.perf_counter() - started < 5


@pytest.mark.unit
def test_long_email_is_still_hidden() -> None:
    raw = reference()
    raw["phases"][1] |= {"name": "x" * 90 + ".ana@example.com", "description": ""}
    assert "example.com" not in json.dumps(rate(raw))


@pytest.mark.unit
def test_many_visibility_rules_end_quickly() -> None:
    """Every pair of a rule and a field is a doubt that takes long to settle."""

    def alternatives(operation: str) -> dict[str, Any]:
        test = {"field": "104", "operation": operation}
        return {"any_of": [[test | {"value": f"v{i}"}] for i in range(230)]}

    raw = reference()
    raw["rules"], raw["field_rules"] = [], []
    for n in range(12):
        field = {"id": f"90{n}", "label": f"F{n}", "type": "short_text"}
        raw["phases"][1]["fields"].append(field | {"required": True})
        actions = [{"field": f"90{n}", "show": s, "when": s} for s in (True, False)]
        shown = {"name": f"r{n}", "condition": alternatives("date_is")}
        raw["field_rules"].append(shown | {"actions": actions})
        move = move_rule("3", "field_updated", fields=["202"]) | {"name": f"m{n}"}
        raw["rules"].append(move | {"condition": alternatives("string_contains")})
    started = time.perf_counter()
    rate(raw)
    assert time.perf_counter() - started < 8


@pytest.mark.unit
def test_help_text_of_a_field_is_read() -> None:
    api = FakeApi()
    api.pipe["start_form_fields"][0] |= {"description": "What", "help": "Name it"}
    field = parse_snapshot(capture(api, "10")).start_form[0]
    assert field.description == "What\nName it"


@pytest.mark.unit
@pytest.mark.parametrize("item", [None, {}])
def test_empty_item_in_a_list_is_a_gap(item: Any) -> None:
    api = FakeApi()
    api.pages = [[item]]
    assert [g["area"] for g in capture(api, "10")["gaps"]] == ["rules"]


def _renumbered(raw: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(raw).replace("101", "71017"))


@pytest.mark.unit
@pytest.mark.parametrize("token", ["%{101}", "%{field:101}", "%{action:a-101}"])
def test_hash_ignores_the_ids_in_the_text_of_an_agent(token: str) -> None:
    raw = reference()
    agent = move_rule("2") | {"by_agent": True, "moves_to": [], "text": f"Read {token}"}
    raw["rules"].append(agent | {"name": "agent"})
    raw["rules"][-1]["event"] = {"kind": "card_created"}
    hashes = {rate(x)["input_sha256"] for x in (raw, _renumbered(raw))}
    assert len(hashes) == 1


@pytest.mark.unit
def test_hash_ignores_the_id_of_a_connection_but_not_what_it_reads() -> None:
    def with_path(path: str) -> dict[str, Any]:
        raw = reference()
        raw["rules"][0]["condition"]["any_of"][0][0]["field"] = path
        return raw

    first = rate(with_path("101.555"))["input_sha256"]
    assert rate(_renumbered(with_path("101.555")))["input_sha256"] == first
    assert rate(with_path("101.556"))["input_sha256"] != first


@pytest.mark.unit
@pytest.mark.parametrize(("phase", "conflict"), [("1", True), ("4", False)])
def test_new_card_also_enters_the_first_phase(phase: str, conflict: bool) -> None:
    raw = reference()
    raw["rules"] = raw["rules"][2:]
    raw["rules"] += [move_rule("2", "card_created"), move_rule("3", phase=phase)]
    assert ("rules.no_conflicts" in losses(rate(raw))) is conflict


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    [
        "password: " + "a" * 5000 + "1",
        "eyJ" + "a" * 5000 + "." + "b" * 9000 + "." + "c" * 900,
        "id-eyJ" + "a" * 30 + "." + "b" * 30 + "." + "c" * 30,
        "aaaaaaaaaaaa.bbbbbbbbbbbb.eyJ" + "a" * 30 + "." + "b" * 30 + "." + "c" * 30,
    ],
)
def test_long_or_glued_credential_is_found(text: str) -> None:
    assert has_secret(text)


@pytest.mark.unit
def test_different_reads_of_a_written_value_have_different_hashes() -> None:
    results = []
    for value in ("%{999}", "%{field:999}"):
        raw = reference()
        raw["phases"][1]["fields"][1]["required"] = True
        writer = move_rule("2", phase="2") | {"action": "update_card_field"}
        writer |= {"moves_to": [], "writes": [{"field": "202", "value": value}]}
        raw["rules"].append(writer | {"name": "writer"})
        results.append(rate(raw))
    assert results[0]["input_sha256"] != results[1]["input_sha256"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    ["Password: 8-character minimum", "Senha: 8-caracteres", "Senha = obrigatória"]
    + ["Password: 8-16-character minimum", "Password: 12-character-long."]
    + ["Password: 8\u201316-characters"],
)
def test_instruction_about_a_password_is_not_a_credential(text: str) -> None:
    assert not has_secret(text)


@pytest.mark.unit
def test_json_output_has_sorted_keys_and_readable_letters(
    snapshot: str, tmp_path: Path, capfdbinary: pytest.CaptureFixture[bytes]
) -> None:
    run = {"generator": "Função", "scenario": SCENARIO, "delivered": True}
    _save(tmp_path / "run.json", run)
    _save(tmp_path / "result.json", rate(reference(), SCENARIO))
    assert main(["compare", str(tmp_path)]) == 0
    text = capfdbinary.readouterr().out.decode("utf-8")
    assert "Função" in text
    assert text == json.dumps(json.loads(text), **SHAPE) + "\n"


@pytest.mark.unit
def test_command_keeps_the_backslashes_of_a_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    def query(command: list[str]) -> Any:
        seen.append(command)
        raise CaptureError("stop")

    monkeypatch.setattr("process_benchmark.cli.cli_query", query)
    assert main(["capture", "1", "--command", r"C:\tools\pipefy.exe -v"]) == 2
    assert seen == [[r"C:\tools\pipefy.exe", "-v"]]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("one", "other"),
    [("%{field:101}", "%{field:102}"), ("%{other:101}", "%{field:101}")],
)
def test_hash_keeps_what_the_text_of_an_agent_reads(one: str, other: str) -> None:
    hashes = set()
    for text in (one, other):
        raw = reference()
        agent = move_rule("2") | {"by_agent": True, "moves_to": [], "text": text}
        raw["rules"].append(agent | {"event": {"kind": "card_created"}})
        hashes.add(rate(raw)["input_sha256"])
    assert len(hashes) == 2


@pytest.mark.unit
@pytest.mark.parametrize(
    ("cost", "points", "code"),
    [(0, 0, 0), (1_000_000, 100, 0), (1, -0.1, 2), (1, 100.1, 2), (1_000_001, 50, 2)],
)
def test_limits_of_a_run(cost: int, points: float, code: int, tmp_path: Path) -> None:
    run = {"generator": "A", "scenario": SCENARIO, "delivered": True}
    _save(tmp_path / "run.json", run | {"cost_usd": cost})
    result = rate(reference(), SCENARIO)
    result["benchmark"]["score"] = points
    _save(tmp_path / "result.json", result)
    assert main(["compare", str(tmp_path)]) == code


@pytest.mark.unit
def test_credential_that_starts_like_a_length_is_found() -> None:
    assert has_secret("password=" + "8-characterSecret123")
