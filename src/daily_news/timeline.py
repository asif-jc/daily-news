"""Show how one run came about: the frozen inputs, starts, attempts and checkpoints of its stage and every earlier one.

Usage: news-timeline ID | news-timeline YYYY-MM-DD
"""

import argparse
import json
import uuid
from collections import Counter
from datetime import date, datetime, timedelta

import psycopg

from daily_news.storage import batches
from daily_news import publish
from daily_news.curation.shared import run_command, sha256

COMPONENTS = (
    "batches", "evidence", "records", "events", "stories", "model_attempts", "model_queue", "reused_work", "releases",
    "morning_attempts",
)
# A call that got no turn has no request, so its wait stands for it.
MODEL_ATTEMPTS = """
    SELECT item_id, started_at, concat_ws(': ', coalesce(outcome, 'interrupted'), detail) AS outcome, elapsed_ms
    FROM model_attempts WHERE run_id = %(id)s
    UNION ALL
    SELECT item_id, started_at, coalesce(outcome, 'interrupted'), waited_ms
    FROM model_queue WHERE run_id = %(id)s AND outcome IS DISTINCT FROM 'acquired'"""
# The last stage first. `inputs` is all that a run froze. A batch is found by its own ID or by that of its run.
STAGES = {
    "writing": {
        "run": "SELECT writing_id AS run_id, grouping_id AS input_id, committed_at, config,"
        " jsonb_build_array(grouping_id, config) AS inputs FROM writing_runs WHERE writing_id = %(id)s",
        "starts": "SELECT * FROM writing_invocations WHERE writing_id = %(id)s",
        "checkpoints": "SELECT count(*) FROM stories WHERE writing_id = %(id)s",
        "attempts": MODEL_ATTEMPTS,
    },
    "grouping": {
        "run": "SELECT grouping_id AS run_id, analysis_id AS input_id, committed_at, config,"
        " jsonb_build_array(analysis_id, config, profile, history) AS inputs"
        " FROM grouping_runs WHERE grouping_id = %(id)s",
        "starts": "SELECT * FROM grouping_invocations WHERE grouping_id = %(id)s",
        "checkpoints": "SELECT (SELECT count(*) FROM event_comparisons WHERE grouping_id = %(id)s)"
        " + (SELECT count(outcome) FROM events WHERE grouping_id = %(id)s) AS count",
        "attempts": MODEL_ATTEMPTS,
    },
    "analysis": {
        "run": "SELECT analysis_id AS run_id, evidence_id AS input_id, committed_at, config,"
        " jsonb_build_array(evidence_id, config) AS inputs FROM analysis_runs WHERE analysis_id = %(id)s",
        "starts": "SELECT * FROM analysis_invocations WHERE analysis_id = %(id)s",
        "checkpoints": "SELECT count(*) FROM records WHERE analysis_id = %(id)s",
        "attempts": MODEL_ATTEMPTS,
    },
    "retrieval": {
        "run": "SELECT evidence_id AS run_id, batch_id AS input_id, committed_at, config,"
        " jsonb_build_array(batch_id, config) AS inputs"
        " FROM evidence_runs LEFT JOIN evidence USING (evidence_id) WHERE evidence_id = %(id)s",
        "starts": "SELECT * FROM evidence_invocations WHERE evidence_id = %(id)s",
        "checkpoints": "SELECT count(*) FROM evidence_pages WHERE evidence_id = %(id)s",
        "attempts": "SELECT page_url AS item_id, started_at, coalesce(outcome, 'interrupted') AS outcome,"
        " network_ms AS elapsed_ms FROM evidence_requests WHERE evidence_id = %(id)s",
    },
    "collection": {
        "run": "SELECT run_id, NULL AS input_id, committed_at, config, jsonb_build_array("
        "extract(epoch FROM window_start), extract(epoch FROM window_end), config) AS inputs"
        " FROM runs LEFT JOIN batches USING (batch_id) WHERE %(id)s IN (run_id, batch_id)",
        "starts": "SELECT * FROM invocations WHERE run_id = %(id)s",
        "checkpoints": "SELECT count(*) FROM source_results JOIN runs USING (batch_id) WHERE run_id = %(id)s",
        "attempts": "SELECT source_id AS item_id, started_at, coalesce(outcome, 'interrupted') AS outcome,"
        " network_ms AS elapsed_ms FROM attempts WHERE run_id = %(id)s",
    },
}


def read_timeline(connection: psycopg.Connection, some_id: uuid.UUID) -> dict:
    """The stage with this ID and those it was made from, the first one first. `publication` is that of an edition."""
    stages, wanted = [], some_id
    for name, queries in STAGES.items():
        if run := connection.execute(queries["run"], {"id": wanted}).fetchone():
            stages.insert(0, read_stage(connection, name, run))
            wanted = run["input_id"]
    if not stages:
        raise ValueError("There is no run, batch or edition with this ID")
    is_exported = connection.execute("SELECT FROM releases WHERE edition_id = %s", (some_id,)).rowcount
    return {"stages": stages, "publication": publish.read_status(connection, str(some_id)) if is_exported else None}


def read_stage(connection: psycopg.Connection, name: str, run: dict) -> dict:
    queries, key = STAGES[name], {"id": run["run_id"]}
    starts = connection.execute(queries["starts"] + " ORDER BY number", key).fetchall()
    attempts = connection.execute(queries["attempts"], key).fetchall()
    found = connection.execute("SELECT invocation, reused FROM reused_work WHERE run_id = %(id)s", key)
    reused = {row["invocation"]: row["reused"] for row in found}
    rows, tried = [], set()
    for place, start in enumerate(starts):
        until = starts[place + 1]["started_at"] if place + 1 < len(starts) else None
        own = [
            row for row in attempts
            if start["started_at"] <= row["started_at"] and (not until or row["started_at"] < until)
        ]
        items = {row["item_id"] for row in own}
        finished_at = start["finished_at"]
        rows.append(
            {
                "number": start["number"],
                "started_at": batches.utc(start["started_at"]),
                "elapsed_seconds": finished_at and (finished_at - start["started_at"]).total_seconds(),
                "reused": reused.get(start["number"]),
                "rerun": len(items & tried),
                "attempts": Counter(row["outcome"] for row in own),
                "attempts_ms": sum(row["elapsed_ms"] or 0 for row in own),
            }
        )
        tried |= items
    return {
        "stage": name,
        "run_id": str(run["run_id"]),
        "input_id": run["input_id"] and str(run["input_id"]),
        "inputs_sha256": sha256(run["inputs"]),
        "prompt_versions": run["config"].get("prompt_versions"),
        "committed_at": run["committed_at"] and batches.utc(run["committed_at"]),
        "checkpoints": connection.execute(queries["checkpoints"], key).fetchone()["count"],
        "starts": rows,
    }


def read_morning(connection: psycopg.Connection, morning: date) -> dict:
    """The timeline of the edition of this morning, and `morning`: how the workflow brought it to its readers."""
    attempts = connection.execute(
        "SELECT * FROM morning_attempts WHERE morning = %s ORDER BY attempt_id", (morning,)
    ).fetchall()
    if not attempts:
        raise ValueError("No edition was started on this morning")
    run_ids = [attempt["run_id"] for attempt in attempts if attempt["run_id"]]
    found = read_timeline(connection, run_ids[-1]) if run_ids else {"stages": [], "publication": None}
    checkpoints = [
        {name: stage[name] for name in ("stage", "run_id", "checkpoints", "committed_at")}
        for stage in found["stages"] if stage["checkpoints"]
    ]
    scheduled_at, started_at, last = attempts[0]["scheduled_at"], attempts[0]["started_at"], attempts[-1]
    delivery = found["publication"] and found["publication"]["verified_at"]
    delivered_at = delivery and datetime.fromisoformat(delivery)
    # An interrupted attempt has no end, so its time counts as waiting. The email follows delivery, and is left out.
    processing = sum(
        (
            min(attempt["finished_at"], delivered_at or attempt["finished_at"]) - attempt["started_at"]
            for attempt in attempts
            if attempt["finished_at"] and (not delivered_at or attempt["started_at"] < delivered_at)
        ),
        timedelta(),
    )
    return {
        **found,
        "morning": {
            "scheduled_at": batches.utc(scheduled_at),
            "started_at": batches.utc(started_at),
            "delivered_at": delivery,
            "failed_stage": last["stage"] if last["error"] or not last["finished_at"] else None,
            "last_checkpoint": checkpoints[-1] if checkpoints else None,
            "start_delay_seconds": (started_at - scheduled_at).total_seconds(),
            "processing_seconds": processing.total_seconds(),
            "waiting_seconds": delivered_at and (delivered_at - started_at - processing).total_seconds(),
            "elapsed_seconds": delivered_at and (delivered_at - scheduled_at).total_seconds(),
            "retries": len(attempts) - len({attempt["stage"] for attempt in attempts}),
            "attempts": [
                {
                    **{name: attempt[name] for name in ("stage", "error")},
                    **{name: attempt[name] and str(attempt[name]) for name in ("run_id", "flow_run_id")},
                    **{name: attempt[name] and batches.utc(attempt[name]) for name in ("started_at", "alerted_at")},
                    "elapsed_seconds": attempt["finished_at"]
                    and (attempt["finished_at"] - attempt["started_at"]).total_seconds(),
                }
                for attempt in attempts
            ],
        },
    }


def _id_or_morning(value: str) -> uuid.UUID | date:
    return date.fromisoformat(value) if len(value) == len("2026-01-01") else uuid.UUID(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show what was reused and rerun on the way to one run or edition.")
    parser.add_argument("--env-file", default=".env", help="ignored file that sets NEWS_DATABASE_URL")
    parser.add_argument("--schema", default=batches.DEFAULT_SCHEMA, help="collector, or a test_ schema")
    parser.add_argument("id", type=_id_or_morning, help="the ID of a run, a batch or an edition, or a date")
    arguments = parser.parse_args(argv)

    def work(dsn: str) -> int:
        with batches.connect(dsn, arguments.schema) as connection:
            for component in COMPONENTS:
                batches.create_tables(connection, arguments.schema, component)
            read = read_morning if isinstance(arguments.id, date) else read_timeline
            print(json.dumps(read(connection, arguments.id), indent=2))
        return 0

    return run_command("Timeline", arguments.env_file, work)


if __name__ == "__main__":
    raise SystemExit(main())
