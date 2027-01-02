"""Save retrieval checkpoints in PostgreSQL and read committed evidence.

Downstream code needs only `open_evidence`. It uses no network besides the database, and no model.
"""

import uuid

import psycopg
from psycopg.types.json import Jsonb

from daily_news.storage.batches import DEFAULT_SCHEMA, connect, utc

EVIDENCE_SCHEMA_VERSION = 1


# ========================================================================
# CHECKPOINTS
# ========================================================================


def create_run(connection: psycopg.Connection, batch_id: str, config: dict) -> str:
    """Each retrieval of a batch is its next version. Earlier versions stay as they are."""
    return str(
        connection.execute(
            "INSERT INTO evidence_runs SELECT %s, %s, coalesce(max(version), 0) + 1, %s"
            " FROM evidence_runs WHERE batch_id = %s RETURNING evidence_id",
            (uuid.uuid4(), batch_id, Jsonb(config), batch_id),
        ).fetchone()["evidence_id"]
    )


def reference_versions(connection: psycopg.Connection, writing_id: str) -> list[str]:
    """The committed evidence that holds only the extra pages this writing asked for."""
    rows = connection.execute(
        "SELECT evidence_id::text FROM evidence_runs JOIN evidence USING (evidence_id)"
        " WHERE (config->>'references_for')::uuid = %s ORDER BY version",
        (writing_id,),
    )
    return [row["evidence_id"] for row in rows]


def get_run(connection: psycopg.Connection, evidence_id: str) -> dict:
    """The run with its batch and frozen configuration. `schema_version` is empty until it is committed."""
    run = connection.execute(
        "SELECT evidence_runs.*, schema_version, committed_at"
        " FROM evidence_runs LEFT JOIN evidence USING (evidence_id) WHERE evidence_id = %s",
        (evidence_id,),
    ).fetchone()
    if not run:
        raise ValueError("There is no retrieval with this ID")
    return run


def start_invocation(connection: psycopg.Connection, evidence_id: str) -> int:
    return connection.execute(
        "INSERT INTO evidence_invocations (evidence_id, number)"
        " SELECT %s, coalesce(max(number), 0) + 1 FROM evidence_invocations WHERE evidence_id = %s RETURNING number",
        (evidence_id, evidence_id),
    ).fetchone()["number"]


def start_request(
    connection: psycopg.Connection, evidence_id: str, invocation: int, page_url: str, attempt: int, url: str
) -> int:
    return connection.execute(
        "INSERT INTO evidence_requests (evidence_id, invocation, page_url, attempt, url)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING request_id",
        (evidence_id, invocation, page_url, attempt, url),
    ).fetchone()["request_id"]


def finish_request(connection: psycopg.Connection, request_id: int, outcome: str, network_ms: int) -> None:
    connection.execute(
        "UPDATE evidence_requests SET outcome = %s, network_ms = %s WHERE request_id = %s",
        (outcome, network_ms, request_id),
    )


def save_page(
    connection: psycopg.Connection, evidence_id: str, page_url: str, final_url: str, text: str | None, error: str | None
) -> None:
    connection.execute(
        "INSERT INTO evidence_pages VALUES (%s, %s, %s, %s, %s)", (evidence_id, page_url, final_url, text, error)
    )


def read_pages(connection: psycopg.Connection, evidence_id: str) -> dict[str, dict]:
    rows = connection.execute(
        "SELECT page_url, final_url, text, error, fetched_at FROM evidence_pages WHERE evidence_id = %s"
        ' ORDER BY page_url COLLATE "C"',
        (evidence_id,),
    )
    return {row["page_url"]: {**row, "fetched_at": utc(row["fetched_at"])} for row in rows}


def commit_evidence(connection: psycopg.Connection, evidence_id: str, invocation: int, parts: list[dict]) -> None:
    with connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO evidence_parts VALUES (%(evidence_id)s, %(number)s, %(part_id)s, %(source_id)s, %(position)s,"
            " %(observation_id)s, %(observation_sha256)s, %(outcome)s, %(reason)s, %(page_url)s, %(shared)s,"
            " %(citation_url)s, %(text)s)",
            [{**part, "evidence_id": evidence_id, "number": number} for number, part in enumerate(parts, start=1)],
        )
        cursor.execute(
            "UPDATE evidence_invocations SET finished_at = now() WHERE evidence_id = %s AND number = %s",
            (evidence_id, invocation),
        )
        cursor.execute(
            "INSERT INTO evidence (evidence_id, schema_version) VALUES (%s, %s)", (evidence_id, EVIDENCE_SCHEMA_VERSION)
        )


def read_invocations(connection: psycopg.Connection, evidence_id: str) -> list[dict]:
    """How often the retrieval was started. An interrupted one has no elapsed time."""
    rows = connection.execute(
        "SELECT number, started_at, extract(epoch FROM finished_at - started_at)::float AS elapsed_seconds"
        " FROM evidence_invocations WHERE evidence_id = %s ORDER BY number",
        (evidence_id,),
    )
    return [{**row, "started_at": utc(row["started_at"])} for row in rows]


# ========================================================================
# READING
# ========================================================================


def open_evidence(dsn: str, evidence_id: str, schema: str = DEFAULT_SCHEMA) -> dict:
    """The committed evidence: schema_version, IDs, version, config, parts, pages and requests."""
    with connect(dsn, schema) as connection:
        return read_evidence(connection, evidence_id)


def read_evidence(connection: psycopg.Connection, evidence_id: str) -> dict:
    run = get_run(connection, evidence_id)
    if not run["schema_version"]:
        raise ValueError("This retrieval is not finished")
    if run["schema_version"] != EVIDENCE_SCHEMA_VERSION:
        raise ValueError(f"This reader cannot read evidence schema version {run['schema_version']}")
    parts = connection.execute(
        "SELECT * FROM evidence_parts WHERE evidence_id = %s ORDER BY number", (evidence_id,)
    ).fetchall()
    requests = connection.execute(
        "SELECT invocation, page_url, attempt, url, started_at, coalesce(outcome, 'interrupted') AS outcome, network_ms"
        " FROM evidence_requests WHERE evidence_id = %s ORDER BY request_id",
        (evidence_id,),
    )
    pages = read_pages(connection, evidence_id).values()
    return {
        "schema_version": run["schema_version"],
        "evidence_id": str(run["evidence_id"]),
        "batch_id": str(run["batch_id"]),
        "version": run["version"],
        "committed_at": utc(run["committed_at"]),
        "config": run["config"],
        "parts": [{name: value for name, value in part.items() if name != "evidence_id"} for part in parts],
        "pages": [{name: value for name, value in page.items() if name != "text"} for page in pages],
        "requests": [{**request, "started_at": utc(request["started_at"])} for request in requests],
    }
