# Run one edition each morning

[Back to the project](../README.md) · [The recovery](recovery.md) · [The publishing](publishing.md)

A Prefect deployment starts one run at 03:00 in Auckland, and its edition should be public by 07:00. The run calls the command of each stage, so every stage can still be [run and resumed by hand](recovery.md#resume) without Prefect.

The schedule is inactive. Turning it on is part of the cutover, which needs its own approval.

## Set up

Install `.[orchestration]` in the private runtime folder, and create a work pool of the type `process`. Set `PREFECT_API_URL`, `NEWS_WORK_POOL` and `DO_NOT_TRACK` in the ignored `.env`, beside the settings of the database, the model, Pages and the email.

| File | Holds |
|---|---|
| `.local/collector.toml` | [The sources](collector.md) |
| `.local/evidence.toml` | [The approved publishers](evidence.md) |
| `.local/history.json` | [The published stories](events.md#run-and-resume). Nothing refreshes it, so write it again before each run |

```sh
news-schedule
prefect worker start --pool WORK_POOL_NAME
prefect deployment run morning-edition/morning
```

`news-schedule` registers the deployment with the current folder as its working folder, and makes the schedule inactive again. The last command starts a run now. The addresses, the folder and the name of the pool are only in `.env` and on the Prefect server.

## One edition for each morning

A run belongs to the last 03:00 before the time it was scheduled for. Collection takes that 03:00 as the end of its window, however late the run starts. Another run of the same morning goes on with the same edition: it leaves finished stages alone and resumes the one that stopped. Only when no source at all could be read does it collect again, and only when the model failed and no article record is ready does it start a new analysis.

Only one run works at a time, and Prefect lets the next one wait. A run that starts after the next 03:00 is refused, so that a worker that comes back does not first publish old news.

A stage that fails is tried twice more, five minutes apart. The run exports the release but deploys nothing. When Pages does not serve the release in time, the run stops at `publication`. Deploy it, and run the deployment again.

A model stage refuses to resume after its settings, prompts or rules have changed. Then restore them, or finish that morning by hand with `run`.

## Alerts

| Alert | Comes from | When |
|---|---|---|
| An email to the owner | The run | A stage stopped the edition. Later failures of that stage on the same morning send no other email |
| One GitHub issue | `Check the morning edition`, each hour | From 07:00 the site does not serve a complete edition of that morning. The issue closes once it does |

The second one uses only the public site, so it also finds a run that never started. The manifest has to hold the 03:00 of that morning as its `cutoff_at`, whenever the writing finished. An edition that is public before 07:00 already counts. The front page and the archived page have to match the manifest. It is skipped until the repository variable `NEWS_MORNING_SITE_URL` holds the address of the site. GitHub can start a scheduled check late.

A dead worker, or a database that cannot be reached, sends no email. The issue is the only alert then.

## What happened

`news-timeline 2026-03-10` prints [the stages and the publication](recovery.md#timeline) of that morning's edition, and `morning`:

| Field | Holds |
|---|---|
| `scheduled_at`, `started_at`, `delivered_at` | When it was due, when the first stage started, and when Pages was verified to serve it |
| `start_delay_seconds` | From due to started: a late start |
| `processing_seconds` | The time of all attempts until delivery: slow processing |
| `waiting_seconds` | The rest until delivery: between attempts, and in interrupted ones |
| `elapsed_seconds` | From due to delivered, the sum of those three |
| `retries` | How many attempts tried a stage again |
| `failed_stage` | The stage of the last attempt, when that failed, was interrupted or is still running |
| `last_checkpoint` | The last stage that saved something, and whether it was committed |
| `attempts` | One row for each attempt on a stage, with its Prefect run, the ID and time of the stage, its error, and when an alert was sent |

Keep the output private.
