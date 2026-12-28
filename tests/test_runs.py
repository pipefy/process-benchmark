from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from process_benchmark_support import rate, reference

from process_benchmark.cli import COMPLETE, INVALID, PARTIAL, main
from process_benchmark.runs import Run, RunError, compare, parse_run, permutation_p

PURCHASE = "purchase-approval"


def _runs(generator: str, scores: list[int], scenario: str = "a") -> list[Run]:
    return [Run(generator, scenario, s, True) for s in scores]


@pytest.mark.unit
def test_exact_permutation_value() -> None:
    # 2 of the 20 ways to split six runs in halves are as extreme as this one.
    p = permutation_p(_runs("x", [900, 910, 920]), _runs("y", [700, 710, 720]))
    assert p == Fraction(2, 20)


@pytest.mark.unit
def test_labels_move_only_inside_a_scenario() -> None:
    left = _runs("x", [900, 910]) + _runs("x", [500, 510], "b")
    right = _runs("y", [800, 810]) + _runs("y", [400, 410], "b")
    assert permutation_p(left, right) == Fraction(2, 36)


@pytest.mark.unit
def test_verdict_needs_evidence() -> None:
    reverse = compare(_runs("x", [100] * 5) + _runs("y", [900] * 5))
    assert reverse["pairs"][0]["verdict"] == "y scores higher"
    few = compare(_runs("x", [900]) + _runs("y", [100]))
    assert few["pairs"][0]["verdict"] == "no demonstrated difference"
    many = compare(_runs("x", [900] * 5) + _runs("y", [100] * 5))
    assert many["pairs"][0]["verdict"] == "x scores higher"
    same = compare(_runs("x", [900] * 5) + _runs("y", [900] * 5))
    assert same["pairs"][0]["p_value"] == 1.0


@pytest.mark.unit
def test_summary_values() -> None:
    result = compare(_runs("x", [900, 1000]) + _runs("x", [500], "b"))
    summary = result["generators"]["x"]
    assert (summary["mean"], summary["lowest"], summary["not_delivered"]) == (
        72.5,
        50,
        0,
    )
    assert summary["scenarios"]["a"]["deviation"] == 7.1
    assert summary["scenarios"]["b"]["deviation"] is None


@pytest.mark.unit
def test_different_scenarios_do_not_compare() -> None:
    with pytest.raises(RunError):
        compare(_runs("x", [900]) + _runs("y", [900], "b"))


@pytest.mark.unit
def test_run_that_delivers_nothing_counts_as_zero() -> None:
    raw = {"generator": "Any tool", "scenario": PURCHASE, "delivered": False}
    failed = parse_run(raw, None)
    assert failed.tenths == 0
    summary = compare([failed, Run("Any tool", PURCHASE, 1000, True)])["generators"]
    assert summary["Any tool"]["mean"] == 50.0
    assert summary["Any tool"]["not_delivered"] == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"scenario": PURCHASE, "delivered": True},
        {"generator": "x", "delivered": True},
        {"generator": "x", "scenario": PURCHASE},
        {"generator": "x", "scenario": PURCHASE, "delivered": True, "cost_usd": "1"},
        {"generator": "x", "scenario": "employee-onboarding", "delivered": True},
    ],
)
def test_bad_run_is_refused(raw: Any) -> None:
    with pytest.raises(RunError):
        parse_run(raw, rate(reference(), PURCHASE))


@pytest.mark.unit
def test_partial_score_does_not_enter_a_comparison() -> None:
    raw = reference()
    raw["gaps"] = [{"area": "rules", "reason": "x"}]
    run = {"generator": "x", "scenario": PURCHASE, "delivered": True}
    with pytest.raises(RunError, match="complete"):
        parse_run(run, rate(raw, PURCHASE))


def _save(folder: Path, generator: str, result: dict[str, Any]) -> None:
    folder.mkdir()
    run = {"generator": generator, "scenario": PURCHASE, "delivered": True}
    (folder / "run.json").write_text(json.dumps(run), encoding="utf-8")
    (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")


@pytest.mark.unit
def test_cli_scores_and_compares(
    tmp_path: Path, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps(reference()), encoding="utf-8")
    out = tmp_path / "result.json"
    arguments = ["score", str(snapshot), "--scenario", PURCHASE, "--out", str(out)]
    assert main(arguments) == COMPLETE
    assert b"Benchmark: 100.0 / 100" in capsysbinary.readouterr().out
    result = json.loads(out.read_text(encoding="utf-8"))
    _save(tmp_path / "one", "A", result)
    _save(tmp_path / "two", "B", result)
    assert main(["compare", str(tmp_path)]) == COMPLETE
    pairs = json.loads(capsysbinary.readouterr().out)["pairs"]
    assert pairs[0]["verdict"] == "no demonstrated difference"
    other = result | {"rubric": {"name": "v2", "sha256": "0"}}
    _save(tmp_path / "three", "B", other)
    assert main(["compare", str(tmp_path)]) == INVALID


@pytest.mark.unit
def test_cli_exit_codes(
    tmp_path: Path, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    file = tmp_path / "snapshot.json"
    raw = reference()
    raw["gaps"] = [{"area": "rules", "reason": "x"}]
    file.write_text(json.dumps(raw), encoding="utf-8")
    assert main(["score", str(file)]) == PARTIAL
    assert b"between" in capsysbinary.readouterr().out
    assert main(["score", str(tmp_path / "missing.json")]) == INVALID
    file.write_text('{"maria@example.com": 1}', encoding="utf-8")
    assert main(["score", str(file)]) == INVALID
    assert b"maria" not in capsysbinary.readouterr().err


@pytest.mark.unit
def test_cli_prints_the_request(capsysbinary: pytest.CaptureFixture[bytes]) -> None:
    assert main(["scenarios", PURCHASE, "--lang", "pt-BR"]) == COMPLETE
    assert "Aprovação".encode() in capsysbinary.readouterr().out
