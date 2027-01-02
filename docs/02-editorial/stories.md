# Write and review stories

[Back to the project](../../README.md) · [The events](../02-editorial/events.md) · [The model client](../02-editorial/model.md)

Story Writing is the fifth component of the pipeline. It reads the selected [events](../02-editorial/events.md) of one grouping by ID, asks the model for a short story about each, has every section checked in a request of its own, and retains the approved stories as one edition. It publishes nothing.

## Run and resume

Set the model as [the model client](../02-editorial/model.md) describes. The tables go in the collector's schema.

```sh
news-write run GROUPING_ID
news-write resume WRITING_ID
news-write show WRITING_ID
```

`run` prints the writing ID before the first request. If it is interrupted, or the model cannot be reached, `resume` keeps the finished stories and writes the others with the same prompts. It refuses when the model settings or the rules in code have changed. The commands end with code 0, or with 2 when no edition was finished. Withheld stories do not change the code, so read the outcomes.

## Sections

| Section | When |
|---|---|
| `lead` | Always, with the title. Without an approved lead there is no story |
| `update` | Only for an event that updates a published one, with what is new |
| `significance` | Only a consequence that the passages state |
| `explanation` | Only when the passages answer a specific question that a reader would still have. It keeps that `question` |

Every section cites passages of the retained evidence, and the code refuses a citation of anything else. The review checks one section at a time for support, attribution, reporting period, units, certainty and disagreement: when sources contradict each other, the section has to give each version with who gives it.

A rejected section is written once more with the reviewer's reason and reviewed again. The approved ones stay as they are. When an optional section is rejected again, or the writer drops it, the story goes on without it. When the lead is rejected again, the story is `withheld`. That also happens when the evidence is too thin for a lead, or the model gives no usable draft. A section without a usable review counts as rejected. The review is made by the same model, so it is no independent fact check.

A story gets at most 60,000 characters of passages, which the reports whose text is sent share equally. When a report is longer, the passages that its record cites come first. Of reports with nearly the same text, or where one holds the other, all are named but only the longest text is sent. A shorter one is sent too when only that one updates a published event, or when the two contradict each other.

## References

The writer sees which stories the event continues, but can cite only passages. Before its first draft it can ask once for at most two more pages: the sources of those stories, or links that the event's own reports name. A page that the evidence already has is used from there. Any other goes through [retrieval](../01-inputs/evidence.md), with the approved hosts that the evidence was retrieved with, and is saved as a new version of the evidence. A page that cannot be retrieved is left out. A resumed writing uses the pages that it had already saved.

## The edition

The `feature_policy` that the grouping recorded is applied to the approved stories, as [the events](../02-editorial/events.md#feature-policy) describe. The featured stories come first, in the order in which the policy picks them, and then the others by `rank`.

```python
from daily_news.storage.stories import open_edition, public_snapshot

edition = open_edition(dsn, writing_id)
snapshot = public_snapshot(edition)
```

`edition` is private. It has the IDs, `evidence_version`, `config`, `committed_at`, the approved `stories` and the `withheld` ones with their `reason`. Each citation has its exact `text`, `evidence_id` and `url`, with the `number` and `part_id` of the evidence part, or the `page_url` of a reference. `omitted` has the reason for each section that was left out.

`snapshot` holds only what a reader may see: `edition_id`, `generated_at` and `stories`. A story keeps the `event_id` of its event, and has its `title`, `sections`, `topics`, `geography`, `novelty`, `importance`, `featured` and `sources`. The `citations` of a section are the addresses of its sources. An edition can have no stories.

## Compare prompts

```sh
news-write run GROUPING_ID --prompts .local/candidate.json
news-write compare BASELINE_WRITING_ID CANDIDATE_WRITING_ID
```

The file can hold a `write_story` and a `review_section` prompt. Each one replaces the current prompt for that run, and is saved with it. `compare` prints the prompt versions, settings, outcomes and times of both runs, and the two stories of each event side by side. It refuses runs of different groupings.

## Inspect

The private report is `.local/stories/WRITING_ID.json`. It counts outcomes, sections, omitted sections, reviews and revisions, and has the time of each story and of the calls for each task. Every request and answer is kept, with its prompt version, verdict and time, retries and waits included:

```sql
SELECT * FROM collector.story_answers WHERE writing_id = 'WRITING_ID' ORDER BY answer_id;
```

The single requests are in `model_attempts` and `model_queue`, with the writing ID as `run_id` and the event ID as `item_id`. Keep all of this private.

## Test

```sh
python -m pytest tests/curation/test_stories.py
```

The tests take synthetic batches through all five components with a scripted model. They need the same database as the collector's tests.
