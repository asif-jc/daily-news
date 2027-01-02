"""Save writing checkpoints in PostgreSQL and read committed editions.

Downstream code needs only `open_edition` and `public_snapshot`. It uses no network besides the database, and no model.
"""

import uuid

import psycopg
from psycopg.types.json import Jsonb

from daily_news.storage.batches import DEFAULT_SCHEMA, connect, utc
from daily_news.storage.events import read_grouping

# ========================================================================
# CHECKPOINTS
# ========================================================================


def create_run(connection: psycopg.Connection, grouping_id: str, config: dict) -> str:
    writing_id = str(uuid.uuid4())
    connection.execute("INSERT INTO writing_runs VALUES (%s, %s, %s)", (writing_id, grouping_id, Jsonb(config)))
    return writing_id


def get_run(connection: psycopg.Connection, writing_id: str) -> dict:
    """The run with its grouping and frozen configuration. `committed_at` is empty until it is finished."""
    run = connection.execute("SELECT * FROM writing_runs WHERE writing_id = %s", (writing_id,)).fetchone()
    if not run:
        raise ValueError("There is no writing with this ID")
    return run


def start_invocation(connection: psycopg.Connection, writing_id: str) -> int:
    return connection.execute(
        "INSERT INTO writing_invocations (writing_id, number)"
        " SELECT %s, coalesce(max(number), 0) + 1 FROM writing_invocations WHERE writing_id = %s RETURNING number",
        (writing_id, writing_id),
    ).fetchone()["number"]


def save_answer(connection: psycopg.Connection, writing_id: str, row: dict) -> None:
    connection.execute(
        "INSERT INTO story_answers (writing_id, number, revision, task, section, prompt_version, request, answer,"
        " approved, elapsed_ms) VALUES (%(writing_id)s, %(number)s, %(revision)s, %(task)s, %(section)s,"
        " %(prompt_version)s, %(request)s, %(answer)s, %(approved)s, %(elapsed_ms)s)",
        {
            **row,
            "writing_id": writing_id,
            "request": Jsonb(row["request"]),
            "answer": row["answer"] and Jsonb(row["answer"]),
        },
    )


def save_story(connection: psycopg.Connection, writing_id: str, number: int, story: dict) -> None:
    connection.execute(
        "INSERT INTO stories VALUES (%(writing_id)s, %(number)s, %(outcome)s, %(reason)s, %(content)s, %(omitted)s,"
        " %(revisions)s, %(elapsed_ms)s, %(reference_evidence_id)s)",
        {
            **story,
            "writing_id": writing_id,
            "number": number,
            "content": story["content"] and Jsonb(story["content"]),
            "omitted": Jsonb(story["omitted"]),
        },
    )


def read_stories(connection: psycopg.Connection, writing_id: str) -> list[dict]:
    """The approved stories in the order of the edition, and then the withheld ones."""
    return connection.execute(
        "SELECT number, outcome, reason, content, omitted, revisions, elapsed_ms, reference_evidence_id::text, place,"
        " featured FROM stories WHERE writing_id = %s ORDER BY place, number",
        (writing_id,),
    ).fetchall()


def commit_edition(connection: psycopg.Connection, writing_id: str, invocation: int, placed: list[dict]) -> None:
    """Save the place of each approved story, given in the order of the edition, and make all of it readable."""
    with connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(
            "UPDATE stories SET place = %s, featured = %s WHERE writing_id = %s AND number = %s",
            [(place, story["featured"], writing_id, story["number"]) for place, story in enumerate(placed, start=1)],
        )
        cursor.execute(
            "UPDATE writing_invocations SET finished_at = now() WHERE writing_id = %s AND number = %s",
            (writing_id, invocation),
        )
        cursor.execute("UPDATE writing_runs SET committed_at = now() WHERE writing_id = %s", (writing_id,))


# ========================================================================
# READING
# ========================================================================


def open_edition(dsn: str, writing_id: str, schema: str = DEFAULT_SCHEMA) -> dict:
    """The committed edition, private: IDs, config, the approved stories in their order, and the withheld ones."""
    with connect(dsn, schema) as connection:
        return read_edition(connection, writing_id)


def read_edition(connection: psycopg.Connection, writing_id: str) -> dict:
    run = get_run(connection, writing_id)
    if not run["committed_at"]:
        raise ValueError("This writing is not finished")
    grouping = read_grouping(connection, str(run["grouping_id"]))
    events = {event["number"]: event for event in grouping["events"]}
    stories = [
        {**{name: events[story["number"]][name] for name in ("event_id", "novelty", "importance", "rank")}, **story}
        for story in read_stories(connection, writing_id)
    ]
    ids = ("grouping_id", "analysis_id", "batch_id", "evidence_id", "evidence_version")
    return {
        "writing_id": str(run["writing_id"]),
        **{name: grouping[name] for name in ids},
        "config": run["config"],
        "committed_at": utc(run["committed_at"]),
        "stories": [{**story.pop("content"), **story} for story in stories if story["outcome"] == "approved"],
        "withheld": [story for story in stories if story["outcome"] == "withheld"],
    }


def read_activity(connection: psycopg.Connection, writing_id: str) -> dict[str, list[dict]]:
    """What the writing did: its starts, and the verdict on each section that was reviewed."""
    queries = {
        "invocations": "SELECT number, extract(epoch FROM finished_at - started_at)::float AS elapsed_seconds"
        " FROM writing_invocations WHERE writing_id = %s ORDER BY number",
        "reviews": "SELECT section, approved FROM story_answers WHERE writing_id = %s AND task = 'review_section'",
    }
    return {name: connection.execute(query, (writing_id,)).fetchall() for name, query in queries.items()}


def public_snapshot(edition: dict) -> dict:
    """Only what a reader may see: approved text and links, without passages, reasons or anything withheld."""
    names = ("event_id", "title", "novelty", "importance", "featured", "topics", "geography", "sources")
    return {
        "edition_id": edition["writing_id"],
        "generated_at": edition["committed_at"],
        "stories": [
            {
                **{name: story[name] for name in names},
                "sections": [
                    {
                        **{name: section[name] for name in ("name", "question", "text")},
                        "citations": list(dict.fromkeys(citation["url"] for citation in section["citations"])),
                    }
                    for section in story["sections"]
                ],
            }
            for story in edition["stories"]
        ],
    }
