"""Run one edition each morning with Prefect, from collection to verified delivery, with the stages' own commands.

Usage: news-schedule, in the private runtime folder. It registers the deployment, with its schedule inactive.
"""

import argparse
import contextlib
import io
import json
import os
import re
import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

from daily_news import legacy
import psycopg
from dotenv import load_dotenv
from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from prefect.flows import EntrypointType
from prefect.runtime import flow_run
from prefect.schedules import Cron

from daily_news import analyse, collect, group, publish, retrieve, timeline, write
from daily_news.storage import batches, records
from daily_news.freshness import START_HOUR, latest
from daily_news.delivery.render import HOME_ZONE
from daily_news.delivery.sender import send_message
from daily_news.storage.stories import read_edition

# A stage that is run gets the ID of the one before it. Exporting and publishing both get that of the edition.
STAGES = {
    "collection": (collect, "run", "--config", ".local/collector.toml"),
    "retrieval": (retrieve, "run", "--config", ".local/evidence.toml"),
    "analysis": (analyse, "run"),
    "grouping": (
        group, "run", "--profile", str(Path(legacy.__file__).with_name("profile.json")),
        "--history", ".local/history.json",
    ),
    "writing": (write, "run"),
    "export": (publish, "export"),
    "deployment": (publish, "deploy"),
    "publication": (publish, "resume"),
}


# ========================================================================
# CONNECTION
# ========================================================================


class MorningDatabase:
    """The connection that the run keeps for all its stages, and that holds its lock. One that was cut is replaced."""

    def __init__(self, schema: str):
        self.schema = schema
        self.connection = self._open()

    def _open(self) -> psycopg.Connection:
        connection = batches.connect(os.environ["NEWS_DATABASE_URL"], self.schema)
        try:
            # One edition at a time, also for a run that was started outside the deployment.
            batches.lock_run(connection, str(uuid.uuid5(uuid.NAMESPACE_OID, f"{self.schema} morning")))
        except Exception:
            connection.close()
            raise
        return connection

    def connect(self) -> psycopg.Connection:
        """Ask for it before each use: a cut only shows when the connection is used."""
        try:
            self.connection.execute("SELECT 1")
        except psycopg.OperationalError:
            self.close()
            self.connection = self._open()
        return self.connection

    def close(self) -> None:
        self.connection.close()


# ========================================================================
# ONE STAGE
# ========================================================================


class StageMessages(io.StringIO):
    """What a stage prints as messages. The first names its new run, which is kept at once for after a crash."""

    def __init__(self, save_run_id: Callable[[str], None]):
        super().__init__()
        self.save_run_id, self.run_id = save_run_id, None

    def write(self, text: str) -> int:
        if found := re.fullmatch(r"\w+ ([0-9a-f-]{36})", text):
            self.run_id = found[1]
            self.save_run_id(self.run_id)
        return super().write(text)


@task(task_run_name="{stage}", retries=2, retry_delay_seconds=300, cache_policy=NO_CACHE)
def run_stage(database: MorningDatabase, scheduled_at: datetime, stage: str, input_id: str | None) -> str:
    """Finish the stage, going on from what an earlier attempt of this morning saved. Returns what the next one reads."""
    last = database.connect().execute(
        "SELECT run_id::text, finished_at IS NOT NULL AND error IS NULL AS is_done FROM morning_attempts"
        " WHERE morning = %s AND stage = %s AND run_id IS NOT NULL ORDER BY attempt_id DESC LIMIT 1",
        (scheduled_at.date(), stage),
    ).fetchone()
    if last and last["is_done"]:
        run_id = last["run_id"]
    else:
        run_id = attempt_stage(database, scheduled_at, stage, input_id, last and last["run_id"])
    return str(batches.get_run(database.connect(), run_id)["batch_id"]) if stage == "collection" else run_id


def publication_history(connection: psycopg.Connection, scheduled_at: datetime) -> Path:
    """Combine the legacy seed with replacement editions that Pages served."""
    seed = Path(".local/history.json")
    since = scheduled_at - timedelta(days=60)
    history = {}
    if seed.exists() and seed.stat().st_mtime >= since.timestamp():
        history = {story["event_id"]: story for story in group.load_history(seed)}
    editions = connection.execute(
        "SELECT edition_id FROM releases WHERE verified_at >= %s AND verified_at < %s ORDER BY verified_at",
        (since, scheduled_at),
    )
    for edition in editions:
        for story in read_edition(connection, str(edition["edition_id"]))["stories"]:
            lead = next(section["text"] for section in story["sections"] if section["name"] == "lead")
            history[story["event_id"]] = {
                "event_id": story["event_id"], "title": story["title"], "summary": lead, "sources": story["sources"],
            }
    path = Path(".local/morning-history.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"stories": list(history.values())}, ensure_ascii=False))
    return path


def attempt_stage(
    database: MorningDatabase, scheduled_at: datetime, stage: str, input_id: str | None, last_id: str | None
) -> str:
    component, command, *options = STAGES[stage]
    connection = database.connect()
    if stage == "collection":
        options += ["--window-end", scheduled_at.isoformat()]
        if last_id and batches.get_run(connection, last_id)["status"] == "failed":
            last_id = None  # No source could be read, and that batch is frozen.
    if stage == "analysis" and last_id and records.failure_reason(connection, last_id):
        last_id = None  # Its failed records are kept, so resuming it would not ask the model again.
    if last_id and command == "run":
        command, input_id, options = "resume", last_id, []
    if stage == "writing" and command == "run" and Path(".local/selection.json").exists():
        options += ["--policy", ".local/selection.json"]
    if stage == "grouping" and command == "run" and Path(".local/profile.json").is_file():
        options[1] = ".local/profile.json"
    if stage == "grouping" and command == "run" and os.environ.get("NEWS_DEPLOY_PAGES") == "1":
        options[-1] = str(publication_history(connection, scheduled_at))
    attempt_id = connection.execute(
        "INSERT INTO morning_attempts (morning, scheduled_at, flow_run_id, stage, run_id)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING attempt_id",
        (scheduled_at.date(), scheduled_at, flow_run.id, stage, None if command == "run" else input_id),
    ).fetchone()["attempt_id"]

    def save_run_id(run_id: str) -> None:
        database.connect().execute(
            "UPDATE morning_attempts SET run_id = %s WHERE attempt_id = %s", (run_id, attempt_id)
        )

    def finish(error: str | None) -> str:
        return database.connect().execute(
            "UPDATE morning_attempts SET finished_at = now(), error = %s WHERE attempt_id = %s RETURNING run_id::text",
            (error, attempt_id),
        ).fetchone()["run_id"]

    messages = StageMessages(save_run_id)
    try:
        with contextlib.redirect_stderr(messages):
            code = component.main(["--schema", database.schema, command, *filter(None, [input_id]), *options])
        if code:
            raise ValueError(f"code {code}, {messages.getvalue().strip().splitlines()[-1]}")
        if stage == "analysis" and (reason := records.failure_reason(database.connect(), messages.run_id)):
            raise ValueError(f"No article record is ready. {reason}")
    except Exception as problem:
        finish(f"{type(problem).__name__}: {problem}")
        raise
    return finish(None)


# ========================================================================
# THE MORNING
# ========================================================================


@flow(name="morning-edition")
def publish_morning(database_schema: str = batches.DEFAULT_SCHEMA) -> None:
    """Bring the edition of the last 03:00 to its readers. A run of the same morning goes on with the same edition."""
    load_dotenv(".env")
    scheduled_at = latest(START_HOUR, flow_run.scheduled_start_time)
    if scheduled_at < latest(START_HOUR, datetime.now(timezone.utc)):
        raise ValueError(f"The morning of {scheduled_at.date()} is over, and a later edition is due")
    with contextlib.closing(MorningDatabase(database_schema)) as database:
        for component in timeline.COMPONENTS:
            batches.create_tables(database.connection, database_schema, component)
        input_id = None
        for stage in STAGES:
            if stage == "deployment" and os.environ.get("NEWS_DEPLOY_PAGES") != "1":
                continue
            try:
                input_id = run_stage(database, scheduled_at, stage, input_id)
            except Exception:
                alert(database, scheduled_at.date())
                raise


def alert(database: MorningDatabase, morning: date) -> None:
    """Email the owner when a stage stops the edition. Its later failures of that morning are recorded, not sent."""
    report = timeline.read_morning(database.connect(), morning)["morning"]
    failures = [attempt for attempt in report["attempts"] if attempt["stage"] == report["failed_stage"]]
    if any(attempt["alerted_at"] for attempt in failures):
        return
    address, app_password = publish.owner_settings()
    message = EmailMessage()
    message["From"] = message["To"] = address
    message["Subject"] = f"Daily News stopped at {report['failed_stage']}, {morning}"
    message.set_content(
        f"{failures[-1]['error']}\n\nLast checkpoint: {json.dumps(report['last_checkpoint'])}\n\n"
        "Fix the cause and run the deployment again: it goes on from there. More failures of this stage today send no"
        f" other email. To see everything: news-timeline {morning}\n"
    )
    outcome, _ = send_message(message, address, app_password)
    if outcome == "accepted":
        database.connect().execute(
            "UPDATE morning_attempts SET alerted_at = now()"
            " WHERE attempt_id = (SELECT max(attempt_id) FROM morning_attempts WHERE morning = %s)",
            (morning,),
        )


# ========================================================================
# PRIMARY EXECUTION
# ========================================================================


def main(argv=None) -> None:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    load_dotenv(".env")
    publish_morning.to_deployment(
        name="morning",
        # Inactive until the cutover to the public site is approved.
        schedules=[Cron(f"0 {START_HOUR} * * *", timezone=HOME_ZONE.key, active=False)],
        concurrency_limit=1,
        job_variables={"working_dir": str(Path.cwd())},
        entrypoint_type=EntrypointType.MODULE_PATH,
    ).apply(work_pool_name=os.environ["NEWS_WORK_POOL"])
