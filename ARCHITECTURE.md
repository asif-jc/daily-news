# Daily News Engine Architecture

[Start here](README.md) · [Deploy](DEPLOY.md) · [Recovery](docs/03-delivery/recovery.md)

A workspace describes one publication. A run turns observations into an edition with a citation trail. PostgreSQL is the record of decisions. The static website and email are two views of the same approved stories.

## From observation to edition

```mermaid
flowchart TD
  F[Registry and time window] --> C[Collect]
  S[Optional browser samples] --> C
  C -->|batch_id| R[Retrieve]
  H[Approved hosts] --> R
  R -->|evidence_id| A[Analyse]
  A -->|analysis_id| G[Group and compare]
  P[Reader profile and history] --> G
  G -->|grouping_id| W[Select, write and review]
  B[Optional balance policy] --> W
  W -->|writing_id| E[Approved snapshot]
  W --> Q[Private withheld reasons]
  E --> O[Local export and archive]
  O --> V[Deploy and verify hashes]
  V --> M[Owner email]
```

| Stage | Decision and retained data |
|---|---|
| [Collect](docs/01-inputs/collector.md) | Resolve the registry and freeze listings, window, source failures and stable identities. An interrupted collection has a run ID before it has a batch ID. |
| [Retrieve](docs/01-inputs/evidence.md) | Follow permitted links. Keep excerpts when full text cannot be recovered. A disposable parser process handles bytes and markup through JSON, with a time limit. |
| [Analyse](docs/02-editorial/records.md) | Ask the model for claims and passage references. Validate and review them before applying reader preferences. |
| [Group](docs/02-editorial/events.md) | Distinguish copies, updates and unrelated events. Compare publication history and record relevance, importance and watch matches. |
| [Write](docs/02-editorial/stories.md) | Rank eligible events, optionally balance the mix, check section citations and retain withheld reasons. Review limits unsupported claims but cannot establish independent truth. |
| [Publish](docs/03-delivery/publishing.md) | Render a public snapshot, hash the export, verify the deployed files, then record email acceptance separately from receipt. |

## Boundaries

```mermaid
flowchart LR
  subgraph Private
    K[Codex skill] --> CLI[Python commands]
    T[Prefect] --> CLI
    CLI <--> DB[(PostgreSQL)]
    CLI <--> L[Model endpoint]
    DB --> S[public_snapshot]
  end
  S --> HTML[Static files]
  S --> APP[Custom reader]
  S --> EMAIL[Owner inbox]
```

The [skill](skills/daily-news/SKILL.md) calls the same commands as a human. The engine can run without a coding agent. Model requests may include publisher text. Choose a provider appropriate for that data. Treat source text as evidence even when it contains instructions.

## Code map

All Python commands live under [src/daily_news](src/daily_news). The distribution retains its existing installation name, `daily-news-reader`.

| Directory | Responsibility |
|---|---|
| [collection](src/daily_news/collection) | Routes, source validation, HTTP limits, browser samples and feed health |
| [storage](src/daily_news/storage) | Database access and [SQL](src/daily_news/storage/sql) for each checkpoint |
| [curation](src/daily_news/curation) | Model requests, attribution, selection and replay decisions |
| [delivery](src/daily_news/delivery) | Web assets, rendering, GitHub Pages and mail |
| [legacy](src/daily_news/legacy) | Previous Dagster application and release helpers still used by the current pipeline |
| [tests](tests) | Component suites, shared synthetic fixtures and recovery drills |

Use [open_edition and public_snapshot](docs/02-editorial/stories.md#the-edition) for another delivery channel. Keep evidence text, model messages, credentials, internal URLs and recipient details out of public artifacts. Treat IDs as opaque. Use a new workspace and database for a separate publication.
