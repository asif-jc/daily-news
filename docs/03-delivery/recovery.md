# Resume after an interruption and see what was reused

[Back to the project](../../README.md) · [The publishing](../03-delivery/publishing.md)

Each stage of the pipeline saves its work piece by piece, and has a `resume` command that keeps the saved pieces and does only the others.

## Resume

| Stage | Command | One saved piece |
|---|---|---|
| Collection | `news-collect resume RUN_ID` | A source with its rows |
| Retrieval | `news-retrieve resume EVIDENCE_ID` | A page |
| Analysis | `news-analyse resume ANALYSIS_ID` | The record of an item |
| Grouping | `news-group resume GROUPING_ID` | A comparison, or the decision on an event |
| Writing | `news-write resume WRITING_ID` | A story |
| Publication | `news-publish resume EDITION_ID` | The record that Pages serves the release, and [the outcome of the email](../03-delivery/publishing.md#the-email) |

A run keeps the inputs it started with. A model stage refuses to resume when its settings, prompts or rules have changed since. Use `run` for a changed input: it always makes a new run with an ID of its own, and leaves the earlier one as it is.

Only one process works on a run at a time. Another one that resumes it ends with code 2 and changes nothing.

## Timeline

```sh
news-timeline ID
news-timeline 2026-03-10
```

`ID` is that of a run of any stage, a batch or an edition, finished or not. The command prints that stage and every earlier one it was made from, the first one first. `publication` is what `news-publish show` prints, or `null` when the ID is not that of an exported edition. For each stage:

| Field | Holds |
|---|---|
| `run_id`, `input_id` | The stage's own ID, and that of the result it reads |
| `inputs_sha256` | The identity of all that the run froze: its `input_id`, settings and prompts, for a grouping also the profile and history, and for a collection the window. Runs with the same one are replays of the same inputs |
| `prompt_versions` | The prompts of a model stage |
| `committed_at` | Empty until the stage is finished |
| `checkpoints` | How many pieces are saved |
| `starts` | One row for `run`, and one for each `resume` that found work to do |

Each start has:

| Field | Holds |
|---|---|
| `elapsed_seconds` | Empty when the start did not finish the stage |
| `reused` | How many pieces it found saved. Empty for a start from before this was recorded |
| `rerun` | How many sources, pages, items, events or grouping requests it tried again after an earlier start had |
| `attempts` | How many requests had each outcome, with the reason of a failure. `interrupted` means that no outcome was recorded, also while a request is still running |
| `attempts_ms` | The time of those requests together |

An attempt is never counted as a checkpoint. The records that an analysis took from an earlier analysis are `reused` in [its own report](../02-editorial/records.md#inspect).

A date shows the edition of that morning, and [how the morning run brought it to its readers](../03-delivery/morning.md#what-happened).

The output can quote the model, and has the address of the site. Keep it private.

## Test

```sh
python -m pytest tests/operations/test_recovery.py
```

The tests interrupt every stage once, resume it, and read the checkpoints and attempts back. They do the same with the morning run, on a temporary Prefect server, which needs the extra `orchestration`. They need the same database as the collector's tests.
