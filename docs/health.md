# Source Freshness and Evidence Health

The collection report includes `sources[].health`. The private edition coverage report exposes the same fields under each source’s `collection.health`. Both use only records committed by the selected batch. Replaying the report after another run does not make an old failure disappear.

| Field | Meaning |
| --- | --- |
| `last_success_at` | Latest completed read without a source error. An empty listing or a readable, bounded social sample still counts. |
| `last_discovery_at` | Most recent read that saw a new observation ID. The source may have published it much earlier. |
| `latest_original_in_listing` | Most recent valid original publication date in this listing, preserving date-only precision. A missing value means unknown. |
| `first_discoveries`, `revisions` | New IDs and changed content in this batch. |
| `consecutive_failures` | Reads with errors since the last successful read, excluding retries within a run. |

A published timestamp takes precedence over an edit. When only an update is available the collector can still use it for window eligibility and flags the missing original. The normal window remains 24 hours. Expected cadence is a diagnostic only.

| Flag | Next check |
| --- | --- |
| `quiet`, `past_expected_cadence` | Compare the last original with the release calendar and the publisher's normal gaps. |
| `missing_publication_date`, `invalid_entries` | Verify source dates and required fields. Do not date the story from its discovery. |
| `bounded_sample`, `missing_overlap` | Check oldest visible IDs and sampling limits. Neither proves that a story was missed. |
| `check_browser_session`, `access_denied` | Inspect sign-in and access in the intended browser. Stop at verification challenges. |
| `read_failed`, `repeated_failure` | Inspect the private source report and retry history. Repeated means at least two consecutive reads. |

## CPI and Publisher Links

For dated releases use the existing `bls_cpi` route with `https://www.bls.gov/news.release/cpi.nr0.htm`. Read the Eastern release clock and keep the reference month and USDL release ID together as the stable key. A correction changes the evidence digest without changing that key. The text retains the release's own units. Missing identity, date or percentage prose fails the source. The legacy BLS series JSON remains readable for old registries. Repeated unchanged undated series observations are skipped during new retrievals.

Hacker News destinations still pass the normal host and network checks. If the destination fails but the submitter supplied text, fallback evidence cites the discussion. A link without an excerpt leaves evidence unavailable. Inspect the evidence part's reason before considering host policy changes.
