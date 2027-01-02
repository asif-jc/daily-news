# Collect a frozen source batch

[Back to the project](../../README.md) · [Legacy operations](../04-legacy/operations.md)

The collector is the first component of the pipeline, in [`src/daily_news`](../../src/daily_news). It downloads every enabled source once, keeps every row it finds, and saves them as one batch that never changes. It uses no model and publishes nothing. The legacy `news` workflow does not depend on it.

- [Configure](#configure)
- [Run and resume](#run-and-resume)
- [Inspect](#inspect)
- [Read a batch from code](#read-a-batch-from-code)
- [Check a merged revision on the worker](#check-a-merged-revision-on-the-worker)
- [Test](#test)

## Configure

Copy [`deploy/01-config/collector.example.toml`](../../deploy/01-config/collector.example.toml) to the ignored `.local/` folder and fill in the approved sources there. It holds a template for each route:

| Route | Reads |
|---|---|
| `rss` | Any RSS or Atom feed |
| `hacker_news` | The free Algolia Hacker News search API |
| `github_releases` | The public GitHub API, up to 60 requests an hour without a token |
| `github_trending` | The GitHub Trending page |
| `bls_cpi` | The public BLS API, version 1, one series for each source |
| `hugging_face_papers` | The public daily papers API |
| `snowflake_releases` | The Snowflake release notes page |

Another feed needs only another `[[sources]]` entry. Keep a source's `id` once it has run: its history is found by that ID. The whole configuration is saved with each batch, `headers` too, so keep credentials out of it.

Optional coverage settings belong in each `[[sources]]` entry, before any `[sources.headers]` table.

```toml
[[sources]]
id = "example-business"
url = "https://example.org/business.xml"
route = "rss"
publisher_family = "example"
medium = "journalism"
beats = ["markets", "energy"]
cadence_hours = 24
limit = 50
```

Use the same `publisher_family` for feeds from one publisher. The default is the source ID.
The default `medium` is feed for RSS, social for Reddit and X, discussion for Hacker News,
repository for GitHub Trending, statistics for CPI, research for papers and release for release notes.
`beats` defaults to an empty list. Use distinct labels without surrounding spaces.
`cadence_hours` is the expected gap between publications in whole hours. Omit it for unknown
or irregular timing. It does not change the collection schedule or eligibility window.
`limit` remains the sample budget (default 100). New runs freeze all settings.
Reports derive missing defaults from each older saved source without reading the current registry.

Set `NEWS_DATABASE_URL` in the ignored `.env`. The collector creates its own `collector` schema in the `news` database.

## Run and resume

```sh
news-collect run --config .local/collector.toml
news-collect resume RUN_ID
```

`run` prints the run ID before the first download. If it is interrupted, `resume` continues with the same window and configuration: finished sources are reused and the others are downloaded. Resuming a finished run downloads nothing and writes its report again. `--window-end 2026-03-09T18:00:00+00:00` sets the end of the window, which is otherwise the time of the start.

Sources are downloaded one after another. Each gets at most three attempts for each start of the run, and only for connection problems, HTTP 429 and temporary server errors. A redirect is followed only to a public `https` address. The command ends with code 0, with 1 when every source failed (the batch is still saved), or with 2 when no batch was finished.

## Inspect

The private report is `.local/collector/RUN_ID.json`. It holds the run, batch and source IDs, the counts, network and parse time, every attempt, and which sources were reused or resumed. `news-collect show BATCH_ID` prints the batch itself. Keep both private.

| Field | Values |
|---|---|
| Source `status` | `ok`; `empty`, nothing was listed; `partial`, some rows were read before a problem, or no row is valid; `failed`, nothing could be read |
| Batch `status` | `complete`; `empty` or `failed`, every source was; `partial`, any other batch with a partial or failed source |
| `coverage` | `complete`; `gap`, rows may have come and gone unseen; `unknown`, there is nothing to compare with |
| `eligibility` | `eligible`; `outside_window`; `undated`; `invalid`, with the reason in `invalid_reason` |
| `change` | `new`; `unchanged`; `revised`, with the earlier content hash in `previous_sha256` |

Coverage is `complete` when a feed that lists its newest rows first reaches back to the start of the window, or when at least two rows were also in the source's previous batch. `listed` above `saved` means the source's `limit` left rows out.

Rows are never merged, also when two sources share a URL. `observation_id` comes from the source ID and the source's own identity for the row, such as a feed GUID or a CPI series and period, so it stays the same from batch to batch.

## Read a batch from code

```python
from daily_news.storage.batches import open_batch

batch = open_batch(dsn, batch_id)
```

The result is a dictionary with `schema_version`, `batch_id`, `run_id`, `status`, `committed_at`, `window`, `config`, `sources` and `observations`. The reader uses only the database, and refuses an unfinished batch or a schema version it does not know. [`tests/fixtures/collector/batch.json`](../../tests/fixtures/collector/batch.json) is a recorded synthetic batch in this shape, without the IDs and times that differ in every run. Build the next component against it.

## Check a merged revision on the worker

Before the next component starts, install the merged revision on the worker, stop access to the model, and run the approved registry. Then check in the private report that:

1. `sources` holds every enabled source, each with at least one attempt.
2. Every `failed`, `partial` or `empty` source, and every coverage `gap`, has an explanation.

A first batch shows `unknown` coverage for sources without a full window. A second run gives them something to compare with. Keep the revision, the batch ID and the findings private.

## Test

```sh
python -m pytest tests/collection/test_collector.py
```

The tests run `news-collect` against synthetic responses. They use `NEWS_TEST_DATABASE_URL` when it is set, or start a throwaway server when PostgreSQL is installed, and are skipped otherwise. After an intended change to the batch, record the fixture again with `python -m tests.collector_fixture`.

## Public Browser Samples

Install `.[social]` and run `playwright install chromium`. Desktop Chromium needs a display.
On a headless Linux worker use `xvfb-run -a` around the collector process for a virtual display.
Copy a disabled example per target and enable only in a private trial registry first.
Use the exact public URL form shown. No cookies, API keys or custom headers are needed.

Compare two overlapping runs and the visible listing by native ID and publication time.
The collector samples up to four rendered batches and the first three Reddit threads
(up to 30 visible replies each). A partial result never establishes full coverage.
Check coverage_reason for dates, new and reused IDs and in-window posts. A challenge
or inaccessible profile is a failed source. Disable the entry to stop sampling.
Posts use direct evidence with attributed reply context. No automatic link traversal.

### Signed-In Desktop

For public targets that need a session, load `deploy/02-browser/extension` unpacked in
the intended Chromium profile. The reader opens temporary listing and thread windows.
Keep this profile running. Use only public communities and accounts you have checked.
There is no cookie export, debugging port or access to another window's contents.

Copy `deploy/02-browser/host.py` outside the extension directory, make it executable
with Python 3 on PATH, and create a sibling `queue` directory with mode 0700.
Register the following private Chromium native messaging manifest as
`org.dailynews.reader.json` in the user data directory's NativeMessagingHosts folder.
Replace the path and extension ID with the ones seen by Chromium.

```json
{
  "name": "org.dailynews.reader",
  "description": "Daily News",
  "type": "stdio",
  "path": "<absolute executable path>",
  "allowed_origins": ["chrome-extension://<installed-id>/"]
}
```

Set `NEWS_BROWSER_QUEUE` in the worker's private environment to that same queue
as seen by the worker. Only the browser and collector should have access. The
extension reads selected card fields. The collector validates the target and
parses those fields with the same rules as the anonymous reader. A disconnected
reader times out after 40 seconds per request. Check the extension, sign-in and
source errors before retrying. Unset the variable to restore the anonymous reader.

## Edition Coverage

Run `news-coverage EDITION_ID` in the private runtime. This read-only report follows the
frozen batch through writing, including editions that have yet to be published.
Collection lists status, error, eligibility, coverage gaps, retries and timing.
Evidence and analysis count records. Selection and writing count distinct events
per contributing feed. Only actual section citations count towards cited_stories.
A story can credit two feeds, so use stories for the edition total. Supplementary
references are counted separately by host. Absent outcome keys mean zero.

Stage starts show duration, attempts and reused checkpoints. Model requests and
reported tokens stay at stage level because one call can serve multiple feeds.
Null usage means unknown. Check missing_usage before comparing token totals.
