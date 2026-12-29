# Rubric v1

Status: draft. The points are a proposal that still needs a blind ranking by people who build processes. The checks and the arithmetic do not depend on that.

## Quality

A pipe starts at 100 and loses points for defects. A check with 5 points and a full loss at 2 defects takes 2.5 points for the first defect, 2.5 for the second, and nothing after that. The number of defects counts, not their share: with a share, adding empty phases would dilute a problem and raise the score.

It follows that nothing you add to a pipe earns points. More phases, more automations, an AI agent or longer descriptions only help when they fix a defect.

### Flow: 25 points

| Check | Points | Full loss at | Why |
|-------|--------|--------------|-----|
| `flow.final_phase`: At least one phase is final, and the first phase is not. **Critical** | 6 | 1 defect | Without it no card ever finishes. A card that starts in a final phase was never open. |
| `flow.reachable`: Every phase can receive a card, by hand or by a rule | 6 | 3 defects | A phase that nothing reaches is dead weight or a missing connection. |
| `flow.finishes`: From every work phase a card can get to a final phase. **Critical** for the first phase | 9 | 2 defects | A card there stays open forever. |
| `flow.final_stays_final`: No rule takes a card out of a final phase to a work phase | 4 | 1 defect | Finished work would open again by itself. |

### Automations: 20 points

| Check | Points | Full loss at | Why |
|-------|--------|--------------|-----|
| `rules.enabled`: No automation that moves a card inside the pipe is turned off, unless an active rule makes the same move for some of the same cards | 4 | 2 defects | The board shows a step that nobody takes. An agent, or a rule that acts on another pipe, can be off on purpose. |
| `rules.references_exist`: Active rules use fields and phases that exist. **Critical** | 2 | 1 defect | The rule fails or does nothing. |
| `rules.conditions_can_match`: Some card can satisfy the condition when the rule fires | 4 | 2 defects | A test against an option that does not exist, two tests that contradict each other, or a new card tested on a field of a later phase, turn the rule off in silence. |
| `rules.no_conflicts`: Two rules never move the same card to different phases on the same event | 4 | 2 defects | Which one wins is not defined. |
| `rules.survives_fill_order`: No rule moves a card before its required fields are filled, and a rule that needs several fields fires when any of them is filled last. A required field that only some cards show counts too | 4 | 2 defects | The platform does not try a rule again, so the card gets stuck. |
| `rules.no_loops`: Rules without a condition that start when a card enters a phase do not move it in a circle | 2 | 1 defect | The card never stops. |

### Data: 20 points

| Check | Points | Full loss at | Why |
|-------|--------|--------------|-----|
| `data.intake_form`: The start form shows at least one field | 5 | 1 defect | The first person has nothing to work with. |
| `data.required_fields`: The start form or a work phase requires at least one field | 3 | 1 defect | An empty card can go to the end. |
| `data.choice_options`: Choice fields have options, and none repeats | 4 | 2 defects | People pick between two equal answers. |
| `data.field_rules_work`: Rules that show or hide fields point at real fields and possible values | 2 | 1 defect | The field stays in the wrong state. |
| `data.card_title`: A field gives the card its title | 3 | 1 defect | Cards on the board cannot be told apart. |
| `data.distinct_labels`: Labels are not empty or repeated inside one form or phase | 3 | 2 defects | People fill in the wrong field. |

### Ownership: 25 points

| Check | Points | Full loss at | Why |
|-------|--------|--------------|-----|
| `ownership.time_limits`: Every work phase has a time limit | 8 | 3 defects | Nobody sees that a card is late. |
| `ownership.instructions`: Every work phase describes the work, in four different words or more | 9 | 3 defects | People have to ask what to do. |
| `ownership.handoffs`: A phase that people leave by hand names a phase that the card can go to. A rule replaces people only when it takes a way that they also have | 8 | 3 defects | People do not know the next step. |

### Clarity: 10 points

| Check | Points | Full loss at | Why |
|-------|--------|--------------|-----|
| `clarity.phase_names`: Phase names are not empty or repeated | 4 | 1 defect | The board is ambiguous. |
| `clarity.rule_names`: Automation names are not empty or repeated | 3 | 1 defect | The execution log is ambiguous. |
| `clarity.decision_help`: A choice that moves the card has a help text | 3 | 3 defects | People move cards by accident. |
| `safety.no_secrets`: No name, description, field or rule shows a credential. **Critical** | 0 | 1 defect | Anyone with access to the pipe can use it. |

A **critical** defect also limits the score to 49, because the process does not work or is not safe, whatever else it does well. A pipe with no phases, or with no field at all, scores 0.

## Benchmark

Benchmark = 70% acceptance + 30% Quality.

Acceptance is the share of points of the tests that pass. A test either follows one card through the process or reads one fact, such as a time limit. A failed critical test limits the benchmark to 59, because the process does not do the main thing that the request asked for. Only what the request states is critical.

The tests cover the phases and their order, the fields, the routes, the limits and the actions that the request forbids. They do not check who owns a phase, because names of teams have too many forms.

## Platform behavior

The simulator follows a card offline. It assumes the behavior below, which was checked by moving cards in live pipes.

- A new card fires "card created" and "card enters the phase" for the first phase. It does not fire "field updated".
- A move forward needs all visible required fields of the current phase, whether a person or an automation makes it. A move back does not.
- An automation that cannot move the card does not try again when the missing field is filled. It fires again only when a field in its trigger changes.
- An automation moves the card even when the two phases have no connection. A person cannot.
- An automation that fills a field fires the automations that wait for that field.
- Text comparison ignores case. `5000.00` is not greater than `5000`.
- Conditions follow the [condition contract](https://github.com/pipefy/ai-toolkit/blob/main/docs/mcp/tools/automations-and-ai.md#condition-contract-condition): groups are alternatives, and the tests inside a group must all hold.

`5.000` can mean five or five thousand, so a condition with a number like that has no reading and the result is partial.

## Limits

- The score describes the design of the process, not how the team uses it. It does not read cards, volumes or delays.
- It trusts the final mark of a phase. A work phase marked as final needs no time limit or instructions, and only a scenario test can tell.
- When an automation can fill a field on arrival, the scorer counts the field as filled, even if the automation has a condition.
- When more than one field rule shows or hides the same field, the scorer may not know when the field is visible. The result is then partial.
- It is generous with weak processes. In a blind comparison on 8 pipes with a panel of five AI judges, the order was similar (rank correlation 0.78), but the weakest pipes scored about 40 to 50 points above the panel. Use the score to compare processes and to find defects, not as a pass mark.
- It judges the structure. It cannot tell if a description is true or if the process suits the business.
- An AI agent decides at run time. The scorer reads where an agent can move cards, but a test that depends on its decision is partial.
- The settings of HTTP and email actions are not read, so `safety.no_secrets` does not see a credential in a header, an address or a body.
- A scenario does not notice an automation that does a step before the person who should do it by hand.
- Advanced Automations and email templates are not read. A process that uses them where the request forbids it is not caught.
- Synonyms cover common names in English and Portuguese. Other names need a bindings file.
- The scenarios are public, so a model can learn them. A high score on them is not proof of quality on other requests.
