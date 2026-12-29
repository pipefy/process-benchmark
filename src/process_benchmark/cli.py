"""Command line. Exit codes: 0 complete, 3 partial, 2 invalid input or failed read."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Any

from process_benchmark import __version__
from process_benchmark.capture import CaptureError, capture, cli_query
from process_benchmark.resources import (
    DEFAULT_RUBRIC,
    UnknownResource,
    load_rubric,
    load_scenario,
    rubric_names,
    scenario_names,
    scenario_text,
)
from process_benchmark.runs import RunError, check_same_rules, compare, parse_run
from process_benchmark.scenario import ScenarioError
from process_benchmark.score import UNSAFE, score
from process_benchmark.snapshot import SnapshotError, load_json, parse_snapshot

COMPLETE, INVALID, PARTIAL = 0, 2, 3


class OutputError(ValueError):
    """The result has no place to go."""


def _dump(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    # Names from the process must not control the terminal.
    return UNSAFE.sub(lambda match: f"\\u{ord(match.group()):04x}", text)


def _check_output(path: str | None, *inputs: str | None) -> None:
    """Refuse a bad place before the work, and never write over an input."""
    if path is None:
        return
    target = Path(path)
    if target.is_dir() or not target.parent.is_dir():
        raise OutputError("--out must be a file in a folder that exists")
    if any(i and i != "-" and Path(i).resolve() == target.resolve() for i in inputs):
        raise OutputError("--out would replace an input file")


def _write(text: str, path: str | None) -> None:
    if path is None:
        sys.stdout.buffer.write(text.encode("utf-8"))
        sys.stdout.buffer.flush()
    else:
        try:
            Path(path).write_bytes(text.encode("utf-8"))
        except OSError:
            raise OutputError("the --out file could not be written") from None


def _load(path: str) -> Any:
    try:
        data = sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes()
    except OSError:
        raise SnapshotError("a file could not be read") from None
    return load_json(data)


def _headline(name: str, part: dict[str, Any], top: int = 100) -> str:
    if part["low"] == part["high"]:
        shown = f"{part['low']:.1f}"
    else:
        shown = f"between {part['low']:.1f} and {part['high']:.1f}"
    return f"{name}: {shown} / {top}" + ("  (capped)" if part.get("capped") else "")


def report(result: dict[str, Any]) -> str:
    lines = [f"Status: {result['status']}"]
    if "benchmark" in result:
        lines.append(_headline("Benchmark", result["benchmark"]))
        lines.append(_headline("  Acceptance", result["benchmark"]["acceptance"]))
    lines.append(_headline("Quality", result["quality"]))
    if "note" in result["quality"]:
        lines.append(f"  {result['quality']['note']}")
    for test in result.get("benchmark", {}).get("acceptance", {}).get("tests", []):
        if test["verdict"] != "pass":
            lines.append(
                f"  {test['verdict'].upper()}  {test['title']}: {test['detail']}"
            )
    for name, dimension in result["quality"].get("dimensions", {}).items():
        lines.append(_headline(f"  {name}", dimension, dimension["points"]))
        for check in dimension["findings"]:
            lines.append(f"    -{check['points_lost']:.1f}  {check['check']}")
            for finding in check["defects"]:
                fix = f" {finding['fix']}" if finding.get("fix") else ""
                lines.append(f"      {finding['where']}: {finding['problem']}.{fix}")
            for finding in check["unknowns"]:
                lines.append(f"      unclear: {finding['where']}: {finding['problem']}")
    for gap in result["not_read"]:
        lines.append(f"Not read: {gap['area']} ({gap['reason']})")
    lines.append(
        f"Rubric {result['rubric']['name']}, scorer {result['scorer_version']}, "
        f"input {result['input_sha256'][:12]}"
    )
    return "\n".join(lines) + "\n"


def _score(args: argparse.Namespace) -> int:
    _check_output(args.out, args.snapshot, args.bindings)
    snapshot = parse_snapshot(_load(args.snapshot))
    bindings = _load(args.bindings) if args.bindings else None
    if bindings is not None and args.scenario is None:
        raise ScenarioError("a bindings file needs a scenario")
    scenario = load_scenario(args.scenario) if args.scenario else None
    result = score(snapshot, load_rubric(args.rubric), scenario, bindings)
    if args.out:
        _write(_dump(result), args.out)
    _write(_dump(result) if args.json else report(result), None)
    return COMPLETE if result["status"] == "complete" else PARTIAL


def _capture(args: argparse.Namespace) -> int:
    _check_output(args.out)
    try:
        command = shlex.split(args.command, posix=False)
    except ValueError:
        raise CaptureError("--command has a quote that never closes") from None
    raw = capture(cli_query(command), args.pipe)
    _write(_dump(raw), args.out)
    return PARTIAL if raw["gaps"] else COMPLETE


def _scenarios(args: argparse.Namespace) -> int:
    if args.name is None:
        lines = [f"{n}: {load_scenario(n)['title']}" for n in scenario_names()]
        _write("\n".join(lines) + "\n", None)
    elif args.file == "request":
        _write(scenario_text(args.name, f"request.{args.lang}.md"), None)
    else:
        _write(scenario_text(args.name, f"{args.file}.json"), None)
    return COMPLETE


def _compare(args: argparse.Namespace) -> int:
    runs, results = [], []
    for folder in sorted(p.parent for p in Path(args.folder).rglob("run.json")):
        raw = _load(str(folder / "run.json"))
        path = folder / "result.json"
        result = _load(str(path)) if path.is_file() else None
        run = parse_run(raw, result, scenario_names())
        runs.append(run)
        if run.delivered and result is not None:
            results.append(result)
    if not runs:
        raise RunError("the folder has no run.json")
    check_same_rules(results)
    _write(_dump(compare(runs)), None)
    return COMPLETE


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="process-benchmark", description="Score a Pipefy process from 0 to 100."
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(required=True, metavar="command")

    read = commands.add_parser("capture", help="save a live pipe as a snapshot")
    read.add_argument("pipe", help="numeric pipe id")
    read.add_argument("--out", help="file for the snapshot (default: print it)")
    read.add_argument("--command", default="pipefy", help="how to run the Pipefy CLI")
    read.set_defaults(run=_capture)

    rate = commands.add_parser("score", help="score a snapshot file")
    rate.add_argument("snapshot", help="snapshot file, or - for standard input")
    rate.add_argument("--rubric", default=DEFAULT_RUBRIC, choices=rubric_names())
    rate.add_argument("--scenario", choices=scenario_names())
    rate.add_argument("--bindings", help="file that names the part for each role")
    rate.add_argument("--json", action="store_true", help="print JSON, not text")
    rate.add_argument("--out", help="also save the JSON result here")
    rate.set_defaults(run=_score)

    show = commands.add_parser("scenarios", help="list the scenarios or print one")
    show.add_argument("name", nargs="?", choices=scenario_names())
    show.add_argument(
        "--file", choices=("request", "scenario", "reference"), default="request"
    )
    show.add_argument("--lang", choices=("en", "pt-BR"), default="en")
    show.set_defaults(run=_scenarios)

    versus = commands.add_parser("compare", help="compare generators over many runs")
    versus.add_argument("folder", help="folder with run.json and result.json files")
    versus.set_defaults(run=_compare)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return args.run(args)
    except (
        SnapshotError,
        ScenarioError,
        CaptureError,
        RunError,
        OutputError,
        UnknownResource,
    ) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return INVALID
