# Run one edition each morning

[Back to the project](../../README.md) · [The recovery](../03-delivery/recovery.md) · [The publishing](../03-delivery/publishing.md)

A Prefect deployment starts one run at 03:00 in the workspace timezone, and its edition should be public by 07:00. The run calls the command of each stage, so every stage can still be [run and resumed by hand](../03-delivery/recovery.md#resume) without Prefect.

New registrations start paused. Register from the runtime directory with the same `.local/region.json` used by the worker. Set the GitHub Actions variable `NEWS_TIMEZONE` to the same IANA name.

## Set up

Install `.[orchestration]` in the private runtime folder, and create a work pool of the type `process`. Set `PREFECT_API_URL`, `NEWS_WORK_POOL` and `DO_NOT_TRACK` in the ignored `.env`, beside the settings of the database, the model, Pages and the email.

| File | Holds |
|---|---|
| `.local/collector.toml` | [The sources](../01-inputs/collector.md) |
| `.local/evidence.toml` | [The approved publishers](../01-inputs/evidence.md) |
| `.local/history.json` | [The published stories](../02-editorial/events.md#run-and-resume). Start with an empty stories list for a new publication. The production flow adds verified replacement editions. |

```sh
news-schedule
prefect worker start --pool WORK_POOL_NAME
prefect deployment run morning-edition/morning
```

`news-schedule` registers the deployment with the current folder as its working folder, and makes the schedule inactive again. The last command starts a run now. The addresses, the folder and the name of the pool are only in `.env` and on the Prefect server.

## One edition for each morning

A run belongs to the last 03:00 before the time it was scheduled for. Collection takes that 03:00 as the end of its window, however late the run starts. Another run of the same morning goes on with the same edition: it leaves finished stages alone and resumes the one that stopped. Only when no source at all could be read does it collect again, and only when the model failed and no article record is ready does it start a new analysis.

Only one run works at a time, and Prefect lets the next one wait. A run that starts after the next 03:00 is refused, so that a worker that comes back does not first publish old news.

A stage that fails is tried twice more, five minutes apart. The production flow exports, pushes the checked reader to the existing publisher branch, and verifies what Pages serves. If deployment or readback stops, a manual run resumes that stage under the same edition. Staging leaves the push step disabled.

A model stage refuses to resume after its settings, prompts or rules have changed. Then restore them, or finish that morning by hand with `run`.

## Cutover and rollback

1. In an isolated runtime, rehearse the intended collection, model, publisher and owner-only delivery. Verify the exact release and keep the current public commit so it can be restored.
2. Set `NEWS_DEPLOY_PAGES=1` and `NEWS_PUBLISH_CHECKOUT` in the private production worker. Use the trusted repository checkout and the existing Pages URL. Pause the legacy Daily News schedule before attempting the first live push.
3. With the Prefect schedule still paused, run `prefect deployment run morning-edition/morning`. Read the exported manifest and the served files, then check the delivery state and the day's timeline.
4. Once the first live release is verified, use `prefect deployment schedule resume morning-edition/morning` and list the schedules to confirm one active 03:00 local schedule.
5. If cutover fails, pause the replacement deployment. Use the normal reviewed Git flow to restore the previous reader files, then verify that Pages serves them before resuming the legacy publisher.

## Alerts

| Alert | Comes from | When |
|---|---|---|
| An email to the owner | The run | A stage stopped the edition. Later failures of that stage on the same morning send no other email |
| One GitHub issue | The existing `Check news freshness` workflow, each hour | From 07:00 the site does not serve a complete edition of that morning. The issue closes once it does |

The second one uses only the public site, so it also finds a run that never started. The scheduled manifest has to hold the 03:00 of that morning as its `cutoff_at`, whenever the writing finished. An edition that is public before 07:00 already counts. The front page and the archived page have to match the manifest. The existing workflow reads the format of the live manifest. Leave the optional separate morning freshness workflow disabled when the existing workflow monitors the replacement site. GitHub can start a scheduled check late.

A dead worker, or a database that cannot be reached, sends no email. The issue is the only alert then.

## What happened

`news-timeline 2026-03-10` prints [the stages and the publication](../03-delivery/recovery.md#timeline) of that morning's edition, and `morning`:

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


## Manual Refresh

After a verified morning, use a new collection with the current time as its window
end. Run retrieval, analysis, grouping with updated publication history, writing
and export in order. Inspect the staged edition. Run `news-publish deploy EDITION_ID
--refresh` then `news-publish resume EDITION_ID` after Pages updates. Resume the
same ID on interruption. The regular deployment still resumes its original run.

Only a strictly later cutoff in the same 03:00 cycle can replace that morning.
The release keeps its real cutoff and carries `manual_refresh: true`. The next
07:00 deadline still requires the next morning's edition. No extra schedule is added.

## Balanced Edition Rollout

Keep the previous runtime revision, private collector and evidence files, optional
`.local/selection.json` and last verified Pages commit together for rollback.
The morning writer reads that JSON only for a new run. Removing it restores
exhaustive writing for future runs. Resume always uses the frozen queue.
Changing feeds is independent of this switch. Keep the existing single active
03:00 local schedule. Registering again pauses it.

1. In a private working folder use a separate `test_` schema, approved registry,
   evidence hosts, profile and history for the cutoff. Leave Pages disabled.
   Run collection through grouping, then write exhaustively and again with
   [balanced selection](../02-editorial/selection.md) on that same grouping. Run only
   `news-publish --schema test_shadow export BALANCED_ID` for the candidate.
   Keep every stage ID and start and finish time, including export.
2. Repeat the baseline argument below for at least seven distinct edition
   cutoffs. Use saved exhaustive editions where available. Save stdout privately.

   ```sh
   python -m daily_news.rollout --baseline collector SAVED_ID \
     --baseline test_shadow EXHAUSTIVE_ID \
     --shadow test_shadow BALANCED_ID .local/releases
   ```

3. An incomplete comparison exits 2. A successful report only means ready
   for review. Check the first 20 and full publisher, platform and beat counts,
   share exceptions, displaced titles, withheld protected events, access gaps,
   retries and model calls. Inspect the evidence for lost major, NZ and AI
   coverage. Review overlapping windows together and track weekday, weekend
   and release-day coverage. Never relax review to fill a quota.
4. Replay savings are estimates. Collection-to-writing elapsed time includes any
   pause or other writing run between those stages. Compare writing durations
   separately and time a continuous private run to export against three hours.
5. After acceptance install the verified registry, evidence hosts and policy
   between runs. Confirm the next morning via the timeline, Pages manifest
   hashes including archives, freshness for the scheduled cutoff by 07:00 and
   the same approved story order in the owner's inbox. For a failure restore
   the saved settings before new work. Preserve the last verified release.
   Reconcile an uncertain delivery before any retry.
