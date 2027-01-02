# Group records into events and select them

[Back to the project](../../README.md) · [The article records](../02-editorial/records.md) · [The model client](../02-editorial/model.md)

Grouping is the fourth component of the pipeline. It reads the ready [records](../02-editorial/records.md) of one analysis by ID, groups those about the same event, compares them with what was already published, and decides which events are relevant and how important they are. It writes no stories and publishes nothing.

## Run and resume

Set the model as [the model client](../02-editorial/model.md) describes. The tables go in the collector's schema.

```sh
news-group run ANALYSIS_ID --profile .local/profile.json --history .local/history.json
news-group resume GROUPING_ID
news-group show GROUPING_ID
```

`run` prints the grouping ID before the first request, and saves the profile and the history with it. If it is interrupted, or the model cannot be reached, `resume` keeps the finished comparisons and scores and does the others with the same records, profile and history. It refuses when the model settings, the prompts or the rules in code have changed. The commands end with code 0, or with 2 when no grouping was finished.

The history file has the published stories, each with its `event_id`, `title`, `summary` and `sources` (`url` and `published`):

```json
{"stories": [{"event_id": "...", "title": "...", "summary": "...", "sources": [{"url": "https://...", "published": null}]}]}
```

It is required, because without it everything looks new. Use `{"stories": []}` when nothing was published. This takes the last version of each story of the past 60 days from the current workflow, long enough for the revision of a monthly figure:

```sh
psql "$NEWS_DATABASE_URL" -At -o .local/history.json -c "
  SELECT jsonb_build_object('stories', coalesce(jsonb_agg(story), '[]')) FROM (
    SELECT DISTINCT ON (story->>'event_id') story
    FROM news.editions, jsonb_array_elements(payload->'stories') AS story
    WHERE status = 'published' AND published_at > now() - interval '60 days'
    ORDER BY story->>'event_id', published_at DESC) AS latest"
```

## How reports are compared

1. Code picks the candidates: for each report the three most similar other reports, and the three most similar published events. Similar means a shared link, or shared words, where rare words count for more. Reports with too few words in common are not compared, so a report that says the same in entirely other words can be missed.
2. The model decides for each pair whether it is the same event. Figures for another reporting period are another event. A figure and its revision are the same event.
3. Matches can form a chain: A matches B, and B matches C. The pairs that are still open in the chains are compared too: first the most similar, up to three for each report in the run, and then all the others of a chain, the chain with the fewest first, as long as the total stays within twelve for each report in the run. That completes an event of about 25 reports in a run of its own, and larger ones in larger runs. In a chain that does not fit, the other pairs are never compared, so one event can stay split into several.

Reports become one event only when each matches all the others, and all match the same reports and published events outside it. So when A does not match C, all three stay separate, and `uncertain_matches` names the reports that may belong together.

A request holds twelve comparisons. When the model cannot answer it, also not the second time, each half is asked alone, down to one comparison. One that still has no answer is saved with an empty `same_event`.

A request that the server refuses with HTTP 400, 413 or 422, for example because it is too long, is halved in the same way, and so are the requests that score events. After each refusal a small control request checks that the server still answers. If it does not, the run stops and can be resumed.

## Events

`novelty` says how an event, and each report in it, relates to the published history:

| `novelty` | Meaning |
|---|---|
| `new` | It matches no published event |
| `update` | It has a material fact that is new since the event was published; `changes` names it |
| `repeat` | It has nothing new. An event is a repeat when all its reports are |
| `unknown` | The model gave no usable comparison with a published event, so it cannot be called new |

`previous_event_ids` holds the published events it matches. An event that continues one of them keeps its `event_id`. When separate events match the same published event, or one event matches several, each gets an ID of its own. A new ID is never one that the history has.

Each event has one `outcome`, with a `reason`:

| `outcome` | Meaning |
|---|---|
| `selected` | It fits the profile. It has an `importance` from 0 to 10 and a `rank` |
| `not_relevant` | It does not fit the profile |
| `repeat` | There is nothing new to tell, so it is not scored |
| `unresolved` | Its novelty is unknown, or the model gave no usable score |

`rank` 1 is the most important selected event. Of equally important ones, the one with the lowest `number` comes first.

Every ready record is in exactly one event. `disagreements` keeps what two of its reports contradict each other about. `copy_of` marks a report with the same page as an earlier one in the event, or nearly the same text, and names that report: it is another place to read it, but no second source.

## Feature policy

[Story Writing](../02-editorial/stories.md) applies this to the stories it approved, not to selected events, because a story can still be withheld. The numbers are saved as `feature_policy` in the `config` of each grouping.

- **Threshold:** a story can be featured from an `importance` of 7 (`minimum_importance`), and at most 6 are (`most_featured`). When fewer reach it, fewer are featured.
- **Balance:** take the stories in the order of `rank`. For each place, take the first one with a topic that no featured story has yet, if its importance is at most 1 below that of the best one left (`balance_margin`). Otherwise take the best one left.

The other approved stories stay in the edition, in the order of `rank`.

## Inspect

The private report is `.local/events/GROUPING_ID.json`. It counts records, comparisons, events, copies, uncertain events, and calls and their time for each task. `members` counts the records in the events of each outcome, so it adds up to the ready records. The single requests are in `model_attempts` and `model_queue`, with the grouping ID as `run_id` and what was asked about as `item_id`. Keep all of this private.

## Read events from code

```python
from daily_news.storage.events import open_events

grouping = open_events(dsn, grouping_id)
```

The result is a dictionary with `grouping_id`, `analysis_id`, `batch_id`, `evidence_id`, `evidence_version`, `config`, `profile`, `history`, `committed_at`, `comparisons` and `events`. Each event has `members`. Their `number` and `part_id` lead back to the record and its evidence part, and `source_id` and `position` to the row in the batch. `comparisons` holds every decision with its reason.

## Test

```sh
python -m pytest tests/curation/test_events.py
```

The tests take synthetic batches through all four components with a scripted model. They need the same database as the collector's tests.

## Seasonal Watchlist

Edit the optional watchlist in `.local/profile.json`. Copy an entry, choose a unique ID,
inclusive ISO start and end dates in Auckland and describe material developments in guidance.
Bump the profile version. Remove the entry or use an empty list to disable it for new runs.
The batch cutoff determines the day, even on replay. Resume uses the frozen profile.
A match breaks equal importance ties among selected events. Feature diversity still applies.
The private grouping report records active IDs, matches and old/new ranks.

See [Balanced Story Selection](../02-editorial/selection.md) for optional ranking before writing and private replay.
