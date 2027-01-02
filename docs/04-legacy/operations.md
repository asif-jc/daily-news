# Compatibility and migration

[Current deployment](../../DEPLOY.md) · [Storage and recovery](../03-delivery/recovery.md)

The original application used Dagster, a single `news` command and the `news` database schema. Its implementation now lives in [daily_news.legacy](../../src/daily_news/legacy). Existing installations should reinstall the wheel and replace `news.dagster_defs` with `daily_news.legacy.dagster_defs` in any module-based launch command. Historic examples are in [03-legacy](../../deploy/03-legacy). Keep those schedules off when running Prefect.

The current engine still calls the release verifier, git publication helpers and monitoring from this package. The `news verify-release --manifest site/release.json` command is also used by CI and Pages. Removing the old package would break publication.

For a migration, retain a database backup and the last verified export. Seed the new workspace with [recent published stories](../02-editorial/events.md#run-and-resume) before collecting. Compare one private export with the live archive, then switch a single publisher between runs. The new tables use the `collector` schema. Never replay a send until the last receipt has been reconciled.
