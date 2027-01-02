"""Save analysis checkpoints in PostgreSQL and read committed article records.

Downstream code needs only `open_records`. It uses no network besides the database, and no model.
"""

import uuid

import psycopg
from psycopg.types.json import Jsonb

from daily_news.storage.batches import DEFAULT_SCHEMA, connect, utc

# ========================================================================
# CHECKPOINTS
# ========================================================================


def create_run(connection: psycopg.Connection, evidence_id: str, config: dict) -> str:
    analysis_id = str(uuid.uuid4())
    connection.execute("INSERT INTO analysis_runs VALUES (%s, %s, %s)", (analysis_id, evidence_id, Jsonb(config)))
    return analysis_id


def get_run(connection: psycopg.Connection, analysis_id: str) -> dict:
    """The run with its evidence and frozen configuration. `committed_at` is empty until it is finished."""
    run = connection.execute("SELECT * FROM analysis_runs WHERE analysis_id = %s", (analysis_id,)).fetchone()
    if not run:
        raise ValueError("There is no analysis with this ID")
    return run


def start_invocation(connection: psycopg.Connection, analysis_id: str) -> int:
    return connection.execute(
        "INSERT INTO analysis_invocations (analysis_id, number)"
        " SELECT %s, coalesce(max(number), 0) + 1 FROM analysis_invocations WHERE analysis_id = %s RETURNING number",
        (analysis_id, analysis_id),
    ).fetchone()["number"]


def finished_numbers(connection: psycopg.Connection, analysis_id: str) -> set[int]:
    rows = connection.execute("SELECT number FROM records WHERE analysis_id = %s", (analysis_id,))
    return {row["number"] for row in rows}


def failure_reason(connection: psycopg.Connection, analysis_id: str) -> str | None:
    """Why the first item failed, when the model failed and no item is ready. Then the analysis is of no use."""
    failure = connection.execute(
        "SELECT reason FROM records WHERE analysis_id = %(id)s AND outcome IN ('failed', 'queue_timeout')"
        " AND NOT EXISTS (SELECT FROM records WHERE analysis_id = %(id)s AND outcome = 'ready')"
        " ORDER BY number LIMIT 1",
        {"id": analysis_id},
    ).fetchone()
    return failure and failure["reason"]


def approved_record(connection: psycopg.Connection, run: dict, part_id: str) -> dict | None:
    """A ready record of this item, from the same version of the evidence, model settings, prompts and rules."""
    return connection.execute(
        "SELECT outcome, summary, topics, geography, passages, coalesce(reused_from, analysis_id) AS reused_from"
        " FROM records JOIN analysis_runs USING (analysis_id)"
        " WHERE part_id = %s AND outcome = 'ready' AND evidence_id = %s AND config = %s LIMIT 1",
        (part_id, run["evidence_id"], Jsonb(run["config"])),
    ).fetchone()


def save_review(
    connection: psycopg.Connection, analysis_id: str, number: int, draft: dict, review: dict, approved: bool
) -> None:
    connection.execute(
        "INSERT INTO analysis_reviews (analysis_id, number, draft, review, approved) VALUES (%s, %s, %s, %s, %s)",
        (analysis_id, number, Jsonb(draft), Jsonb(review), approved),
    )


def save_record(connection: psycopg.Connection, analysis_id: str, part: dict, record: dict) -> None:
    empty = dict.fromkeys(("reason", "summary", "topics", "geography", "passages", "reused_from"))
    lists = {name: Jsonb(record[name]) for name in ("topics", "geography", "passages") if name in record}
    connection.execute(
        "INSERT INTO records VALUES (%(analysis_id)s, %(number)s, %(part_id)s, %(outcome)s, %(reason)s, %(summary)s,"
        " %(topics)s, %(geography)s, %(passages)s, %(reused_from)s)",
        {
            **empty, **record, **lists,
            "analysis_id": analysis_id, "number": part["number"], "part_id": part["part_id"],
        },
    )


def commit_records(connection: psycopg.Connection, analysis_id: str, invocation: int) -> None:
    with connection.transaction():
        connection.execute(
            "UPDATE analysis_invocations SET finished_at = now() WHERE analysis_id = %s AND number = %s",
            (analysis_id, invocation),
        )
        connection.execute("UPDATE analysis_runs SET committed_at = now() WHERE analysis_id = %s", (analysis_id,))


# ========================================================================
# READING
# ========================================================================


def open_records(dsn: str, analysis_id: str, schema: str = DEFAULT_SCHEMA) -> dict:
    """The committed analysis: IDs, evidence version, config and one record for each eligible item."""
    with connect(dsn, schema) as connection:
        return read_records(connection, analysis_id)


def read_records(connection: psycopg.Connection, analysis_id: str) -> dict:
    run = get_run(connection, analysis_id)
    if not run["committed_at"]:
        raise ValueError("This analysis is not finished")
    source = connection.execute(
        "SELECT batch_id, version FROM evidence_runs WHERE evidence_id = %s", (run["evidence_id"],)
    ).fetchone()
    rows = connection.execute(
        "SELECT records.number, part_id, source_id, position, observation_id, citation_url, records.outcome,"
        " records.reason, summary, topics, geography, passages, reused_from::text"
        " FROM records JOIN evidence_parts USING (number, part_id)"
        " WHERE analysis_id = %s AND evidence_id = %s ORDER BY number",
        (analysis_id, run["evidence_id"]),
    )
    return {
        "analysis_id": str(run["analysis_id"]),
        "batch_id": str(source["batch_id"]),
        "evidence_id": str(run["evidence_id"]),
        "evidence_version": source["version"],
        "config": run["config"],
        "committed_at": utc(run["committed_at"]),
        "records": rows.fetchall(),
    }


def read_activity(connection: psycopg.Connection, analysis_id: str) -> dict[str, list[dict]]:
    """What the analysis did, kept apart: its starts and its reviews."""
    queries = {
        "invocations": "SELECT number, extract(epoch FROM finished_at - started_at)::float AS elapsed_seconds"
        " FROM analysis_invocations WHERE analysis_id = %s ORDER BY number",
        "reviews": "SELECT approved FROM analysis_reviews WHERE analysis_id = %s",
    }
    return {name: connection.execute(query, (analysis_id,)).fetchall() for name, query in queries.items()}
