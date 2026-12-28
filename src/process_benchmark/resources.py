"""The rubrics and scenarios that ship with the package."""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any

_DATA = files("process_benchmark") / "data"
DEFAULT_RUBRIC = "v1"


class UnknownResource(ValueError):
    pass


def _names(kind: str) -> list[str]:
    entries = (_DATA / kind).iterdir()
    return sorted(
        e.name.removesuffix(".json") for e in entries if e.name[0] not in "._"
    )


def rubric_names() -> list[str]:
    return _names("rubrics")


def scenario_names() -> list[str]:
    return _names("scenarios")


def load_rubric(name: str = DEFAULT_RUBRIC) -> dict[str, Any]:
    if name not in rubric_names():
        raise UnknownResource(f"unknown rubric; choose one of {rubric_names()}")
    return json.loads((_DATA / "rubrics" / f"{name}.json").read_text(encoding="utf-8"))


def scenario_text(name: str, file: str) -> str:
    if name not in scenario_names():
        raise UnknownResource(f"unknown scenario; choose one of {scenario_names()}")
    return (_DATA / "scenarios" / name / file).read_text(encoding="utf-8")


def load_scenario(name: str) -> dict[str, Any]:
    return json.loads(scenario_text(name, "scenario.json"))
