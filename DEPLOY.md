# Deploy Daily News Engine

[Setup](README.md#try-it-locally) · [Architecture](ARCHITECTURE.md) · [Morning operations](docs/03-delivery/morning.md)

## Deployment map

```mermaid
flowchart LR
  subgraph Host
    P[Prefect process worker] --> E[Engine and private workspace]
    E <--> D[(PostgreSQL)]
    E <--> L[Chat endpoint]
    E --> R[Private release]
  end
  R -->|Approved site files| G[Git main]
  G --> A[Actions verifier]
  A --> B[gh-pages]
  B --> W[Public website]
  W -->|Readback| E
  E -->|Verified edition| M[Owner email]
  C[Independent freshness check] --> W
```

## Build a private edition

Follow the [README setup](README.md#try-it-locally) first. Use the virtual environment and stay in the workspace. The database must be named `news`. Give the runtime role permission to create its schema and tables. Use an OpenAI-compatible [model endpoint](docs/02-editorial/model.md). Keep `NEWS_DEPLOY_PAGES=0`.

Begin with the batch ID returned by collection. Replace each uppercase ID with the previous command's output. Use the same schema throughout.

```sh
news-retrieve --schema test_ireland run BATCH_ID --config .local/evidence.toml
news-analyse --schema test_ireland run EVIDENCE_ID
news-group --schema test_ireland run ANALYSIS_ID --profile .local/profile.json --history .local/history.json
news-write --schema test_ireland run GROUPING_ID --balanced
news-publish --schema test_ireland export WRITING_ID
news-timeline --schema test_ireland WRITING_ID
news-coverage --schema test_ireland WRITING_ID
```

Open `.local/releases/WRITING_ID/index.html`. Inspect the cited sources and withheld stories. For a custom mix replace `--balanced` with `--policy .local/selection.json` using the [example](docs/02-editorial/selection.md#example-policy). No web push or email occurs during export.

## Prepare a publisher

1. Use a dedicated workspace and the default `collector` schema. Copy the reviewed configuration, including the reader profile. Keep passwords in the ignored `.env`. Never put authorization headers in a registry because it is saved with the batch.
2. Set `NEWS_PUBLIC_URL` to the HTTPS site root and `NEWS_PUBLISH_CHECKOUT` to a separate clean Git checkout with permission to publish. Install Git and Gitleaks. Configure Pages to serve the root of `gh-pages`. The [publisher](.github/workflows/publish.yml) stages only verified `site/` files. Replace the example site with your own reviewed release before enabling Actions on a fork.
3. Configure the [owner mailbox](docs/03-delivery/publishing.md) for the scheduled flow. Manual local export needs no SMTP credentials. A custom domain or project path needs the GitHub Actions variable `NEWS_SITE_URL`. Set `NEWS_TIMEZONE` in Actions to the IANA zone in `.local/region.json`. Without regional configuration the original publication uses Pacific/Auckland.
4. Install `.[social]` and run `playwright install chromium` only for browser sources. Keep browser profiles, the native queue and credentials private. See [browser setup](docs/01-inputs/collector.md) before enabling a signed-in reader.
5. Test in staging. Set `NEWS_DEPLOY_PAGES=1` only for the publisher authorised to push. Use an edition collected with the scheduled 03:00 local cutoff for the morning check. A manual refresh does not establish scheduled delivery.

## One morning schedule

Install `.[orchestration]` in the worker environment. Set the Prefect API URL, process pool and working directory as described in [morning operations](docs/03-delivery/morning.md). Run `news-schedule` once from that directory. Registration creates a paused deployment. Re-registering pauses it again.

```mermaid
stateDiagram-v2
  [*] --> Paused
  Paused --> Rehearsal
  Rehearsal --> Verified
  Verified --> Scheduled
  Scheduled --> Running: 03:00 local
  Running --> Delivered: Web verified and email accepted
  Running --> Stopped: Stage failed
  Stopped --> Running: Resume checkpoint
  Delivered --> Scheduled
```

Confirm the working directory, edition and inbox before activating exactly one schedule. Keep the old Dagster schedule off. Check the public cutoff, index and archive hashes by 07:00 local. Use `news-timeline YYYY-MM-DD` and [recovery instructions](docs/03-delivery/recovery.md) on failure. An uncertain email result needs reconciliation before another send.

## Upgrade and rollback

Deploy between runs. Save the current revision, settings, database backup and last verified release. Install the new wheel in a fresh environment, check `news-check .local`, and verify the staged manifest with `news verify-release --manifest site/release.json` from the checkout. Restart the worker on the matching environment. Avoid changing packages under running subprocesses.

For an older installation, see [module migration](docs/04-legacy/operations.md). Roll back by pausing the schedule and restoring the previous environment and matching configuration. Retain the last verified public files and delivery receipts. Investigate database compatibility before resuming.

## Test a change

Use a disposable loopback PostgreSQL database named `news`. Set `NEWS_TEST_DATABASE_URL` to its connection URL. With the orchestration extra installed, run the same suites as [CI](.github/workflows/news-tests.yml).

```sh
python -m unittest discover -s tests -v
python skills/tests/test_daily_news_skill.py
```
