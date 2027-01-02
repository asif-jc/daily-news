"""Save grouping checkpoints in PostgreSQL and read committed events.

Downstream code needs only `open_events`. It uses no network besides the database, and no model.
"""

import uuid

import psycopg
from psycopg.types.json import Jsonb

from daily_news.storage.batches import DEFAULT_SCHEMA, connect, utc
from daily_news.storage.records import read_records

# ========================================================================
# CHECKPOINTS
# ========================================================================


def create_run(connection: psycopg.Connection, analysis_id: str, config: dict, profile: dict, history: list) -> str:
    grouping_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO grouping_runs VALUES (%s, %s, %s, %s, %s)",
        (grouping_id, analysis_id, Jsonb(config), Jsonb(profile), Jsonb(history)),
    )
    return grouping_id


def get_run(connection: psycopg.Connection, grouping_id: str) -> dict:
    """The run with its analysis and what it froze. `committed_at` is empty until it is finished."""
    run = connection.execute("SELECT * FROM grouping_runs WHERE grouping_id = %s", (grouping_id,)).fetchone()
    if not run:
        raise ValueError("There is no grouping with this ID")
    return run


def start_invocation(connection: psycopg.Connection, grouping_id: str) -> int:
    return connection.execute(
        "INSERT INTO grouping_invocations (grouping_id, number)"
        " SELECT %s, coalesce(max(number), 0) + 1 FROM grouping_invocations WHERE grouping_id = %s RETURNING number",
        (grouping_id, grouping_id),
    ).fetchone()["number"]


def read_invocations(connection: psycopg.Connection, grouping_id: str) -> list[dict]:
    """How often the grouping was started. An interrupted one has no elapsed time."""
    return connection.execute(
        "SELECT number, extract(epoch FROM finished_at - started_at)::float AS elapsed_seconds"
        " FROM grouping_invocations WHERE grouping_id = %s ORDER BY number",
        (grouping_id,),
    ).fetchall()


def save_comparisons(connection: psycopg.Connection, grouping_id: str, comparisons: list[dict]) -> None:
    with connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO event_comparisons VALUES (%(grouping_id)s, %(number)s, %(historical)s, %(other)s,"
            " %(same_event)s, %(novelty)s, %(change)s, %(disagreement)s, %(reason)s)",
            [{**comparison, "grouping_id": grouping_id} for comparison in comparisons],
        )


def read_comparisons(connection: psycopg.Connection, grouping_id: str) -> list[dict]:
    return connection.execute(
        "SELECT number, historical, other, same_event, novelty, change, disagreement, reason FROM event_comparisons"
        ' WHERE grouping_id = %s ORDER BY number, historical, other COLLATE "C"',
        (grouping_id,),
    ).fetchall()


def save_events(connection: psycopg.Connection, grouping_id: str, events: list[dict]) -> None:
    """All the events with their members, or none. Those without an outcome are decided later."""
    lists = ("changes", "previous_event_ids", "uncertain_matches", "disagreements")
    with connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO events VALUES (%(grouping_id)s, %(number)s, %(event_id)s, %(novelty)s, %(changes)s,"
            " %(previous_event_ids)s, %(uncertain_matches)s, %(disagreements)s, %(outcome)s, NULL, %(reason)s)",
            [{**event, **{name: Jsonb(event[name]) for name in lists}, "grouping_id": grouping_id} for event in events],
        )
        cursor.executemany(
            "INSERT INTO event_members VALUES (%s, %s, %s, %s, %s)",
            [
                (grouping_id, event["number"], member["number"], member["novelty"], member["copy_of"])
                for event in events
                for member in event["members"]
            ],
        )


def read_events(connection: psycopg.Connection, grouping_id: str) -> list[dict]:
    """The events in the order of their first reports, each with its members, the first report first."""
    members = {}
    for row in connection.execute(
        "SELECT event_number, number, novelty, copy_of FROM event_members WHERE grouping_id = %s ORDER BY number",
        (grouping_id,),
    ):
        members.setdefault(row.pop("event_number"), []).append(row)
    rows = connection.execute(
        "SELECT number, event_id, novelty, changes, previous_event_ids, uncertain_matches, disagreements, outcome,"
        " importance, reason, rank FROM events WHERE grouping_id = %s ORDER BY number",
        (grouping_id,),
    )
    return [{**row, "members": members[row["number"]]} for row in rows]


def save_decisions(connection: psycopg.Connection, grouping_id: str, decisions: list[dict]) -> None:
    with connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(
            "UPDATE events SET outcome = %(outcome)s, importance = %(importance)s, reason = %(reason)s"
            " WHERE grouping_id = %(grouping_id)s AND number = %(number)s",
            [{**decision, "grouping_id": grouping_id} for decision in decisions],
        )

        for decision in decisions:
            if decision.get("watch"):
                cursor.execute(
                    "INSERT INTO watch_matches VALUES (%s, %s, %s)",
                    (grouping_id, decision["number"], decision["watch"]),
                )


def commit_events(connection: psycopg.Connection, grouping_id: str, invocation: int) -> None:
    """Rank the selected events, the most important first and then the first reported, and make all of it readable."""
    with connection.transaction():
        connection.execute(
            "UPDATE events SET rank = ranked.rank FROM ("
            " SELECT number, row_number() OVER (ORDER BY importance DESC, (topic IS NOT NULL) DESC, number) AS rank"
            " FROM events LEFT JOIN watch_matches USING (grouping_id, number) WHERE grouping_id = %(id)s AND outcome = 'selected') AS ranked"
            " WHERE grouping_id = %(id)s AND events.number = ranked.number",
            {"id": grouping_id},
        )
        connection.execute(
            "UPDATE grouping_invocations SET finished_at = now() WHERE grouping_id = %s AND number = %s",
            (grouping_id, invocation),
        )
        connection.execute("UPDATE grouping_runs SET committed_at = now() WHERE grouping_id = %s", (grouping_id,))


# ========================================================================
# READING
# ========================================================================


def open_events(dsn: str, grouping_id: str, schema: str = DEFAULT_SCHEMA) -> dict:
    """The committed grouping: IDs, what it froze, every comparison, and the events with references to their reports."""
    with connect(dsn, schema) as connection:
        return read_grouping(connection, grouping_id)


def read_grouping(connection: psycopg.Connection, grouping_id: str) -> dict:
    run = get_run(connection, grouping_id)
    if not run["committed_at"]:
        raise ValueError("This grouping is not finished")
    analysis = read_records(connection, str(run["analysis_id"]))
    references = ("part_id", "source_id", "position", "observation_id", "citation_url")
    records = {record["number"]: {name: record[name] for name in references} for record in analysis["records"]}
    events = read_events(connection, grouping_id)
    for event in events:
        event["members"] = [{**member, **records[member["number"]]} for member in event["members"]]
    return {
        "grouping_id": str(run["grouping_id"]),
        **{name: analysis[name] for name in ("analysis_id", "batch_id", "evidence_id", "evidence_version")},
        **{name: run[name] for name in ("config", "profile", "history")},
        "committed_at": utc(run["committed_at"]),
        "comparisons": read_comparisons(connection, grouping_id),
        "events": events,
    }
