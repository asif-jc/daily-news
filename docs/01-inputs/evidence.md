# Retrieve evidence for a batch

[Back to the project](../../README.md) · [The collector](../01-inputs/collector.md)

Retrieval is the second component of the pipeline. It reads one [collected batch](../01-inputs/collector.md) by ID, fetches the publisher pages behind it, and saves what each source said as one version of evidence that never changes. It uses no model and publishes nothing.

## Configure

Copy [`deploy/01-config/evidence.example.toml`](../../deploy/01-config/evidence.example.toml) to the ignored `.local/` folder and list the approved publishers in `approved_hosts`. A host stands for its subdomains too. Every address, also after a redirect, must be on this list, use `https` and be public. The list is saved with each version. The tables go in the collector's schema, through the same `NEWS_DATABASE_URL`.

## Run and resume

```sh
news-retrieve run BATCH_ID --config .local/evidence.toml
news-retrieve resume EVIDENCE_ID
news-retrieve show EVIDENCE_ID
```

`run` prints the evidence ID before the first request. If it is interrupted, `resume` reuses the finished pages and fetches the others. Each `run` of the same batch fetches again and saves the next `version`. A version with `references_for` in its `config` holds only the extra pages that [a story](../02-editorial/stories.md) asked for, and no parts. The commands end with code 0, or with 2 when no evidence was finished.

A page gets at most three attempts for each start, only for connection problems, HTTP 429 and temporary server errors, and only while they fit in 60 seconds. A response may hold 10 MB, and a page with more than 2,000 tags open at once is not read. Reading a downloaded page may take 20 seconds. A page that reaches a limit is saved with the reason, so `resume` does not fetch it again, and its observations keep their own excerpts. Turning an excerpt into plain text may take 5 seconds, and 30 seconds for all of one source. After that an excerpt is kept as the source sent it. Up to eight hosts are fetched side by side, with at most two requests to one host at a time.

## Inspect

The private report is `.local/evidence/EVIDENCE_ID.json`. It holds the totals, every page and every request, redirects too. Keep it private.

Every observation in the batch has one part:

| `outcome` | `text` | `citation_url` |
|---|---|---|
| `article` | The publisher's article | The address that gave the text |
| `direct` | The source's own record: a GitHub release, CPI figure, Hugging Face paper, or Hacker News post without a link | The record's own link |
| `fallback` | The source's excerpt, because the page was of no use | The observation's link |
| `unavailable` | None: no page and no excerpt | The observation's link |
| `skipped` | None: the observation is invalid or outside the window | The observation's link |

`reason` explains the last three. `page_url` is the canonical address of the page, and `shared` is true when an earlier part already uses that page. `observation_id`, `observation_sha256`, `source_id` and `position` lead back to the row in the batch, which has the title and dates. `part_id` identifies the retained text of one observation, so records that share an observation ID or a link stay apart, and the same text keeps its ID in later versions.

## Read evidence from code

```python
from daily_news.storage.evidence import open_evidence

evidence = open_evidence(dsn, evidence_id)
```

The result is a dictionary with `schema_version`, `evidence_id`, `batch_id`, `version`, `committed_at`, `config`, `parts`, `pages` and `requests`. The parts are in a stable order that does not depend on how the sources listed their rows.

## Test

```sh
python -m pytest tests/collection/test_retrieval.py
```

The tests collect the synthetic batch and retrieve its evidence through a fake HTTP transport. They need the same database as the collector's tests.
