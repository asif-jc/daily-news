"""Freeze the writing order and replay it against recorded review outcomes."""

import json
import time
from collections import Counter

from daily_news.curation import attribution, selection
from daily_news.storage import events, stories
from daily_news.storage.batches import utc
from daily_news.curation.shared import milliseconds_since


def plan(connection, grouping, policy):
    started = time.monotonic()
    order = selection.rank(attribution.candidates(connection, grouping), policy)
    for position, row in enumerate(order, 1):
        row["position"] = position
        row["places_gained"] = row["rank"] - position
    return {"policy": policy, "order": order, "elapsed_ms": milliseconds_since(started)}


def load_policy(path):
    return json.loads(path.read_text()) if path else selection.DEFAULT_POLICY


def needed(row, approved, policy):
    return row["protected"] or approved < policy["target"]


def distribution(rows):
    return {
        field: Counter(row[field] for row in rows if row[field])
        for field in ("beat", "publisher", "medium", "platform")
    }


def replay(connection, writing_id, policy):
    """Compare with an exhaustive edition only. Missing reviews cannot be simulated."""
    edition = stories.read_edition(connection, writing_id)
    grouping = events.read_grouping(connection, edition["grouping_id"])
    frozen = plan(connection, grouping, policy)
    by_id = {row["event_id"]: row for row in frozen["order"]}
    outcomes = {s["event_id"]: s["outcome"] for s in edition["stories"] + edition["withheld"]}
    if outcomes.keys() != by_id.keys():
        raise ValueError("Replay needs a recorded decision for every selected event")
    calls = {
        row["item_id"]: row["calls"] for row in connection.execute(
            "SELECT item_id, count(DISTINCT call_id) AS calls FROM model_attempts WHERE run_id = %s GROUP BY item_id",
            (writing_id,),
        )
    }
    window = connection.execute(
        "SELECT window_start, window_end FROM runs WHERE batch_id = %s", (edition["batch_id"],)
    ).fetchone()
    baseline = [by_id[s["event_id"]] for s in edition["stories"]]
    kept, reserved = [], []
    for row in frozen["order"]:
        if not needed(row, len(kept), policy):
            reserved.append(row["event_id"])
        elif outcomes[row["event_id"]] == "approved":
            kept.append(row)

    def describe(rows):
        return {"approved": len(rows), "top_20": distribution(rows[:20]), "full": distribution(rows),
                "event_ids": [row["event_id"] for row in rows]}

    return {
        "writing_id": writing_id, "batch_id": edition["batch_id"], **frozen,
        "window": {"start": utc(window["window_start"]), "end": utc(window["window_end"])},
        "baseline": describe(baseline), "candidate": describe(kept), "reserve": reserved,
        "estimated_calls_avoided": sum(calls.get(key, 0) for key in reserved),
        "displaced_approved": [key for key in reserved if outcomes[key] == "approved"],
    }
