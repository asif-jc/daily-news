# Write checked article records

[Back to the project](../../README.md) · [The evidence](../01-inputs/evidence.md) · [The model client](../02-editorial/model.md)

First Pass is the third component of the pipeline. It reads one version of [evidence](../01-inputs/evidence.md) by ID, asks the model for a short factual record of every eligible item, and has each draft checked in a separate request. It publishes nothing.

## Run and resume

Set the model as [the model client](../02-editorial/model.md) describes. The tables go in the collector's schema.

```sh
news-analyse run EVIDENCE_ID
news-analyse resume ANALYSIS_ID
news-analyse show ANALYSIS_ID
```

`run` prints the analysis ID before the first request. If it is interrupted, `resume` keeps the finished items and does the others with the same evidence, even when a newer version exists. It refuses when the model settings, the prompts or the rules in code have changed. The commands end with code 0, or with 2 when no analysis was finished. Items without a ready record do not change the code, so read the outcomes.

Items are done one at a time. The code checks the item ID, the form and the cited passages of each draft, and then the review checks support, attribution, reporting period, units and certainty. A draft that fails any of these is revised once and reviewed again. An answer that cannot be used is asked for once more. So an item takes at most eight calls, besides the model client's own attempts.

For `fallback` evidence, which is only the source's excerpt, the summary must be an extract: one complete sentence, or consecutive complete sentences, copied from the cited passages. The code compares them before the review, and only whitespace may differ. So a name or role that the excerpt does not have cannot become ready, even when the review would approve it. The code is strict about what is complete:

- An extract ends in a full stop, question mark or exclamation mark, and has no ellipsis. A headline without punctuation cannot be used, and neither can an excerpt that ends in a bare single digit, as in "rose 2.", which may have lost its decimals.
- The excerpt is split only where a full stop follows a number, a percentage or an uncapitalised word of at least four letters that is no known abbreviation, and a capital follows. Elsewhere, as after "Dr." or "U.S.", the extract has to include the next sentence.
- An excerpt with quotation marks, or with a colon before a space, is not split at all. It can only be used whole, and only when every quotation is closed. The apostrophe in "the workers' union" does not count as an unclosed quotation, but the excerpt still stays whole, because the mark could close a quotation that began before it.

Only the review guards the cases that stay unclear: a possessive that looks like a closing quotation mark, an excerpt that is only a quotation without its speaker, and a long abbreviation that is not in the code's list.

The code also refuses some fit sentences. The model returns too little text (`unavailable`) when no extract is fit, and a summary that is twice no extract gives `failed`. Summaries of `article` and `direct` evidence are written freely.

A new `run` reuses a ready record only for the same item and version of the evidence, with equal model settings, prompts and rules. The rules are the code that decides what the model gets and which answers are accepted. `RULES_VERSION` in `analyse.py` stands for them, so raise it with every change to that code. Every other outcome is tried again. The address of the model server is not one of these settings.

## Outcomes

Every part of the evidence that was not `skipped` has one record:

| `outcome` | Meaning |
|---|---|
| `ready` | The review approved the summary, which for `fallback` evidence is an extract |
| `unavailable` | There is no text, or the model found too little in it to say what happened |
| `needs_review` | The review also rejected the revised draft |
| `queue_timeout` | Other calls kept the model too long |
| `failed` | The model gave no usable answer; `reason` names the task and the [model client's outcome](../02-editorial/model.md) |

Only a `ready` record has a `summary`, `topics`, `geography` and the cited `passages`. All others have a `reason`. `reused_from` is the analysis that made a reused record. The review is made by the same model, so it is no independent fact check.

## Inspect

The private report is `.local/analysis/ANALYSIS_ID.json`. It counts outcomes, reused records, reviews, waits for the model, and calls and their time for each task, all apart. `invocations` has the elapsed time of each start. Every review is kept with the draft it judged:

```sql
SELECT * FROM collector.analysis_reviews WHERE analysis_id = 'ANALYSIS_ID' ORDER BY review_id;
```

The single requests are in `model_attempts` and `model_queue`, with the analysis ID as `run_id` and the part ID as `item_id`. Keep all of this private.

## Read records from code

```python
from daily_news.storage.records import open_records

analysis = open_records(dsn, analysis_id)
```

The result is a dictionary with `analysis_id`, `batch_id`, `evidence_id`, `evidence_version`, `config`, `committed_at` and `records`. `number` and `part_id` lead back to the evidence part.

## Test

```sh
python -m pytest tests/curation/test_records.py
```

The tests collect a synthetic batch, retrieve its evidence and analyse it with a scripted model. They need the same database as the collector's tests.
