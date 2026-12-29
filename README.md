# Process benchmark

Scores a Pipefy process from 0 to 100. The same input always gets the same score: the scorer is a pure function with no network, no clock, no random choice and no AI model.

It answers two questions:

- **Quality.** How sound is this pipe? Works on any pipe, with no request to compare against.
- **Benchmark.** How well does this pipe do what a fixed request asked for? Use it to compare the people, tools or models that build processes.

[RUBRIC.md](RUBRIC.md) lists every check, its points and the reason behind it.

## Run it

The tool needs Python 3.11 or later and has no dependencies. To read a live pipe it also needs the [Pipefy CLI](https://github.com/pipefy/ai-toolkit/blob/main/docs/install.md), signed in.

```bash
alias process-benchmark='uvx --from "git+https://github.com/pipefy/process-benchmark@v0.1.0" process-benchmark'

process-benchmark capture 123456 --out snapshot.json
process-benchmark score snapshot.json --rubric v1
process-benchmark score snapshot.json --rubric v1 --scenario purchase-approval --out result.json
```

From a checkout, use `uvx --from . process-benchmark`.

`capture` only reads. It runs `pipefy graphql exec` with fixed queries, reads the pipe twice, and refuses a pipe that changed in between. `score` works offline.

| Exit code | Meaning |
|-----------|---------|
| 0 | Complete: one score |
| 3 | Partial: a range, because part of the process could not be read or understood |
| 2 | Invalid input, or the read failed. There is no score |

## Read the result

- **`complete`** gives one number. Only complete scores can be compared.
- **`partial`** gives a range, or one number when a cap makes both ends equal. The low end assumes that everything unknown is wrong, and the high end assumes that it is right.
- `input_sha256` identifies the process, not its ids: two pipes with the same content have the same hash. The result also names the rubric, the scenario and the scorer version. Quote them next to the score.
- Each point lost in Quality comes with the place, the problem and the fix. A failed acceptance test says what went wrong.

## Scenarios

A scenario is a request, a list of acceptance tests and a reference solution. The request exists in English and Portuguese.

| Scenario | What it measures |
|----------|------------------|
| `purchase-approval` | A limit with an exact boundary, and a rejection that returns the card |
| `expense-reimbursement` | Two reviews in sequence, each with a reason for the rejection |
| `employee-onboarding` | Time limits and hand-offs between teams, with no automation |

```bash
process-benchmark scenarios
process-benchmark scenarios purchase-approval --lang pt-BR
process-benchmark scenarios purchase-approval --file reference
```

The tests look for roles, such as "the decision field in the approval phase", by type, place and common names in both languages. When it is not clear which part plays a role, the result is partial. Name the right part in a bindings file and pass it with `--bindings`. The file becomes part of the input hash:

```json
{"phases": {"approval": "1"}, "fields": {"reason": "2"}, "options": {"decision": {"reject": "0"}}}
```

Each value is a position that starts at 0. Here `1` is the second phase of the pipe, `2` is the third field of the phase or form where the scenario looks for the role, and `0` is the first option of that field. For a field, `null` says that the process does not have it.

## Compare generators

Anything that builds a process can take part: an agent with any model, a product, a script or a person.

1. Give the generator the text of the request and nothing else from this folder.
2. Capture the pipe and score it with `--scenario` and `--out result.json`.
3. Save a `run.json` in the same folder as `result.json`.
4. Repeat at least five times per scenario, and use the same scenarios for each generator.
5. Run `process-benchmark compare <folder>`.

```json
{"generator": "Tool X 1.2 with model Y", "scenario": "purchase-approval", "delivered": true, "cost_usd": 0.42}
```

`generator` is free text, and the scorer never reads it. When the generator finishes without a pipe, write `"delivered": false`: the run scores 0 and counts in the mean. When the capture or the network fails, the run says nothing about the generator, so capture it again.

`compare` reports the mean, the deviation, the lowest score and the failed runs. It says that one generator scores higher only when an exact permutation test, which moves runs only inside each scenario, gives p ≤ 0.05. Otherwise it says "no demonstrated difference". A comparison also needs one scorer version, one rubric and one version of each scenario.

## Bring your own snapshot

`capture` is one way to make a snapshot. Any program can write the same JSON for a process that comes from another place. `process-benchmark scenarios purchase-approval --file reference` prints an example.

| Key | Content |
|-----|---------|
| `schema_version` | `1` |
| `name`, `description` | Text |
| `title_field` | Id of the field that gives the card its title |
| `start_form` | List of fields |
| `phases` | In board order: `id`, `name`, `done`, `description`, `sla_seconds`, `moves_to` (phase ids that a person can move the card to), `fields` |
| field | `id`, `label`, `type`, `required`, `options`, `description`, `aliases` (other ids of the same field) |
| `rules` | Automations and agent behaviors: `name`, `event` (`kind`, `fields`, `phase`), `action`, `condition`, `active` (on when the key is absent), `moves_to`, `writes` (`field`, `value`; no `value` when it is not known), `external` (acts on another card or pipe), `by_agent`, `text` |
| `field_rules` | Conditions that show or hide fields, in the order that they apply: `name`, `condition`, `actions` (`field`, `show`, `when`) |
| `event.kind` | `card_created`, `card_moved` (enters `phase`), `card_left_phase` (leaves `phase`) and `field_updated` (any of `fields`). The scorer accepts any other kind, but it does not know which phase the card is in, so check the spelling |
| condition | `any_of`: a list of groups. A group is a list of tests (`field`, `operation`, `value`) that must all hold. No groups means always. `never: true` means that it matches no card, and `readable: false` that it could not be read |
| `gaps` | What could not be read: `area` (`rules`, `agents` or `field_rules`) and `reason` |

Unknown keys, repeated ids and wrong types are refused. Declare a gap when you could not read something: an empty list means that there is nothing there.

## Change it

- A published rubric does not change. A change that moves any score needs a new file in `data/rubrics/`, and the old one stays. The same goes for the `version` of a scenario.
- A change in the scorer that moves a score needs a new package version.
- The tests are in `tests/`. Each check has a planted defect, and the test names every check that the defect costs.

## Versions

Each release has a tag, and a tag never changes, so a pinned version always gives the same score to the same input. A change that can move a score comes in a new release. A published rubric does not change either: new checks or points make a new rubric, and the old one stays available with `--rubric`.

## Develop

```bash
uv sync
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
```
