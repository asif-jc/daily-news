"""Save collection checkpoints in PostgreSQL and read committed batches.

Downstream code needs only `open_batch`. It uses no network besides the database, and no model.
"""

import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

BATCH_SCHEMA_VERSION = 1
DEFAULT_SCHEMA = "collector"


# ========================================================================
# CONNECTION
# ========================================================================


def connect(dsn: str, schema: str = DEFAULT_SCHEMA) -> psycopg.Connection:
    if schema != DEFAULT_SCHEMA and not re.fullmatch(r"test_[a-z0-9_]+", schema):
        raise ValueError("Use the collector schema or an isolated test_ schema")
    connection = psycopg.connect(
        dsn, autocommit=True, row_factory=dict_row, connect_timeout=8, application_name="news-collect"
    )
    if connection.info.dbname != "news":
        connection.close()
        raise ValueError("The collector only uses the news database")
    connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
    return connection


def create_tables(connection: psycopg.Connection, schema: str, component: str = "batches") -> None:
    """Run a component's SQL file once. It creates a table with the same name."""
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("create " + schema,))
        connection.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
        if not connection.execute("SELECT to_regclass(%s) AS found", (component,)).fetchone()["found"]:
            connection.execute((Path(__file__).parent / "sql" / (component + ".sql")).read_text(encoding="utf-8"))


# ========================================================================
# CHECKPOINTS
# ========================================================================


def create_run(connection: psycopg.Connection, config: dict, window_end: datetime) -> str:
    run_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO runs VALUES (%s, %s, %s, %s, %s)",
        (run_id, uuid.uuid4(), window_end - timedelta(hours=config["window_hours"]), window_end, Jsonb(config)),
    )
    return run_id


def get_run(connection: psycopg.Connection, run_id: str) -> dict:
    """The run with its frozen window and configuration. `status` is empty until its batch is committed."""
    run = connection.execute(
        "SELECT runs.*, status FROM runs LEFT JOIN batches USING (batch_id) WHERE run_id = %s", (run_id,)
    ).fetchone()
    if not run:
        raise ValueError("There is no run with this ID")
    return run


def lock_run(connection: psycopg.Connection, run_id: str) -> None:
    """Held until the connection closes, so a killed process never blocks a resume."""
    same_id = str(uuid.UUID(run_id))  # PostgreSQL finds the run by any spelling of its ID, so all share one lock.
    locked = connection.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS locked", (same_id,))
    if not locked.fetchone()["locked"]:
        raise ValueError("Another process is working on this run")


def start_invocation(connection: psycopg.Connection, run_id: str) -> int:
    return connection.execute(
        "INSERT INTO invocations (run_id, number)"
        " SELECT %s, coalesce(max(number), 0) + 1 FROM invocations WHERE run_id = %s RETURNING number",
        (run_id, run_id),
    ).fetchone()["number"]


def save_reuse(connection: psycopg.Connection, run_id: str, invocation: int, reused: int) -> None:
    """How many checkpoints this start of a run, of any stage, found saved."""
    connection.execute("INSERT INTO reused_work VALUES (%s, %s, %s)", (run_id, invocation, reused))


def start_attempt(connection: psycopg.Connection, run_id: str, invocation: int, source_id: str) -> int:
    return connection.execute(
        "INSERT INTO attempts (run_id, invocation, source_id) VALUES (%s, %s, %s) RETURNING attempt_id",
        (run_id, invocation, source_id),
    ).fetchone()["attempt_id"]


def finish_attempt(connection: psycopg.Connection, attempt_id: int, outcome: str, network_ms: int) -> None:
    connection.execute(
        "UPDATE attempts SET outcome = %s, network_ms = %s WHERE attempt_id = %s", (outcome, network_ms, attempt_id)
    )


def finished_sources(connection: psycopg.Connection, batch_id: uuid.UUID) -> set[str]:
    rows = connection.execute("SELECT source_id FROM source_results WHERE batch_id = %s", (batch_id,))
    return {row["source_id"] for row in rows}


def previous_listing(connection: psycopg.Connection, source_id: str, window_end: datetime) -> set[str]:
    """Identities in the last earlier batch where this source listed anything."""
    rows = connection.execute(
        "SELECT observation_id FROM observations WHERE source_id = %(source)s AND batch_id = ("
        " SELECT batch_id FROM batches JOIN runs USING (batch_id) JOIN observations USING (batch_id)"
        " WHERE source_id = %(source)s AND window_end < %(end)s ORDER BY window_end DESC, committed_at DESC LIMIT 1)",
        {"source": source_id, "end": window_end},
    )
    return {row["observation_id"] for row in rows}


def previous_contents(connection: psycopg.Connection, source_id: str, window_end: datetime, ids: list[str]) -> dict:
    """{observation ID: content hashes} in the last earlier batch that listed it, which can list it more than once."""
    rows = connection.execute(
        "SELECT DISTINCT ON (observation_id) observation_id,"
        " array_agg(content_sha256 ORDER BY position) AS hashes"
        " FROM observations JOIN batches USING (batch_id) JOIN runs USING (batch_id)"
        " WHERE source_id = %s AND window_end < %s AND observation_id = ANY(%s)"
        " GROUP BY observation_id, batch_id, window_end, committed_at"
        " ORDER BY observation_id, window_end DESC, committed_at DESC",
        (source_id, window_end, ids),
    )
    return {row["observation_id"]: row["hashes"] for row in rows}


def save_source(connection: psycopg.Connection, result: dict, observations: list[dict]) -> None:
    """The source's checkpoint: its health and all its observations, or neither."""
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO source_results"
            " (batch_id, source_id, invocation, status, error, listed, coverage, coverage_reason, parse_ms)"
            " VALUES (%(batch_id)s, %(source_id)s, %(invocation)s, %(status)s, %(error)s, %(listed)s,"
            " %(coverage)s, %(coverage_reason)s, %(parse_ms)s)",
            result,
        )
        cursor.executemany(
            "INSERT INTO observations VALUES (%(batch_id)s, %(source_id)s, %(position)s, %(observation_id)s,"
            " %(eligibility)s, %(change)s, %(content_sha256)s, %(previous_sha256)s, %(record)s)",
            [
                {
                    **observation,
                    "batch_id": result["batch_id"],
                    "source_id": result["source_id"],
                    "position": position,
                    "record": Jsonb(observation["record"]),
                }
                for position, observation in enumerate(observations, start=1)
            ],
        )


def commit_batch(connection: psycopg.Connection, run_id: str, batch_id: uuid.UUID, invocation: int) -> None:
    rows = connection.execute("SELECT DISTINCT status FROM source_results WHERE batch_id = %s", (batch_id,))
    statuses = {row["status"] for row in rows}
    if statuses in ({"failed"}, {"empty"}):
        status = statuses.pop()
    else:
        status = "partial" if statuses & {"failed", "partial"} else "complete"
    with connection.transaction():
        connection.execute(
            "INSERT INTO batches (batch_id, schema_version, status) VALUES (%s, %s, %s)",
            (batch_id, BATCH_SCHEMA_VERSION, status),
        )
        connection.execute(
            "UPDATE invocations SET finished_at = now() WHERE run_id = %s AND number = %s", (run_id, invocation)
        )


# ========================================================================
# READING
# ========================================================================


def open_batch(dsn: str, batch_id: str, schema: str = DEFAULT_SCHEMA) -> dict:
    """The committed batch: schema_version, IDs, status, window, config, sources and observations."""
    with connect(dsn, schema) as connection:
        return read_batch(connection, batch_id)


def read_batch(connection: psycopg.Connection, batch_id: str) -> dict:
    batch = connection.execute(
        "SELECT * FROM batches JOIN runs USING (batch_id) WHERE batch_id = %s", (batch_id,)
    ).fetchone()
    if not batch:
        raise ValueError("There is no committed batch with this ID")
    if batch["schema_version"] != BATCH_SCHEMA_VERSION:
        raise ValueError(f"This reader cannot read batch schema version {batch['schema_version']}")
    observations = connection.execute(
        "SELECT source_id, position, observation_id, eligibility, change, content_sha256, previous_sha256, record"
        " FROM observations WHERE batch_id = %s ORDER BY source_id, position",
        (batch_id,),
    ).fetchall()
    return {
        "schema_version": batch["schema_version"],
        "batch_id": str(batch["batch_id"]),
        "run_id": str(batch["run_id"]),
        "status": batch["status"],
        "committed_at": utc(batch["committed_at"]),
        "window": {"start": utc(batch["window_start"]), "end": utc(batch["window_end"])},
        "config": batch["config"],
        "sources": _source_health(connection, batch, observations),
        "observations": [{**row.pop("record"), **row} for row in observations],
    }


def read_invocations(connection: psycopg.Connection, run_id: str) -> list[dict]:
    """How often the run was started. An interrupted one has no elapsed time."""
    rows = connection.execute(
        "SELECT number, started_at, finished_at FROM invocations WHERE run_id = %s ORDER BY number", (run_id,)
    )
    return [
        {
            "number": row["number"],
            "started_at": utc(row["started_at"]),
            "elapsed_seconds": row["finished_at"] and (row["finished_at"] - row["started_at"]).total_seconds(),
        }
        for row in rows
    ]


def _source_health(connection: psycopg.Connection, batch: dict, observations: list[dict]) -> list[dict]:
    attempts, saved = {}, {}
    for row in connection.execute("SELECT * FROM attempts WHERE run_id = %s ORDER BY attempt_id", (batch["run_id"],)):
        attempts.setdefault(row["source_id"], []).append(
            {
                "invocation": row["invocation"],
                "started_at": utc(row["started_at"]),
                "outcome": row["outcome"] or "interrupted",
                "network_ms": row["network_ms"],
            }
        )
    for observation in observations:
        counts = saved.setdefault(observation["source_id"], {})
        counts[observation["eligibility"]] = counts.get(observation["eligibility"], 0) + 1
    results = connection.execute(
        "SELECT source_id, status, error, listed, coverage, coverage_reason, parse_ms, invocation, finished_at"
        " FROM source_results WHERE batch_id = %s ORDER BY source_id",
        (batch["batch_id"],),
    )
    return [
        {
            **row,
            "finished_at": utc(row["finished_at"]),
            "saved": sum(saved.get(row["source_id"], {}).values()),
            "eligibility": saved.get(row["source_id"], {}),
            "attempts": attempts[row["source_id"]],
        }
        for row in results
    ]


def utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()
