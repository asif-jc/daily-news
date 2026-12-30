"""Collect every enabled source into one frozen batch, or resume a run that was interrupted.

Usage: news-collect run --config FILE | news-collect resume RUN_ID | news-collect show BATCH_ID
"""

import argparse
import hashlib
import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from dotenv import load_dotenv

from . import batches
from .config import load_config
from .download import Download, download
from .routes import ROUTES

MAX_ATTEMPTS = 3
MAX_RETRY_WAIT_SECONDS = 30
# These list newest first. The others are rankings or figures, where position says nothing about time.
NEWEST_FIRST_ROUTES = ("rss", "github_releases", "snowflake_releases")
# One shared row can be a pinned one. Two show that this listing follows on from the last.
MIN_OVERLAP = 2
REPORT_FOLDER = Path(".local/collector")


# ========================================================================
# ONE SOURCE
# ========================================================================


def collect_source(connection: psycopg.Connection, run: dict, invocation: int, source: dict) -> None:
    response = _download_with_retries(connection, run["run_id"], invocation, source)
    started, listing, error = time.monotonic(), [], response.error
    if not error:
        try:
            for row in ROUTES[source["route"]](response.body, source["url"]):
                listing.append(_observe(row, run, source["id"]))
        except Exception as problem:  # A source can send anything, and must not stop the others.
            error = f"{type(problem).__name__}: {problem}"
    parse_ms = _milliseconds_since(started)
    observations = listing[: source["limit"]]
    _mark_changes(connection, run, source["id"], observations)
    if not error and observations and all(row["eligibility"] == "invalid" for row in observations):
        error = "every row is invalid"
    if error:
        status = "partial" if observations else "failed"
    else:
        status = "ok" if observations else "empty"
    coverage, coverage_reason = _coverage(connection, run, source, observations, error)
    result = {
        "batch_id": run["batch_id"],
        "source_id": source["id"],
        "invocation": invocation,
        "status": status,
        "error": error and _storable(error),
        "listed": len(listing),
        "coverage": coverage,
        "coverage_reason": coverage_reason,
        "parse_ms": parse_ms,
    }
    batches.save_source(connection, result, observations)


def _download_with_retries(connection: psycopg.Connection, run_id: str, invocation: int, source: dict) -> Download:
    for number in range(1, MAX_ATTEMPTS + 1):
        attempt_id = batches.start_attempt(connection, run_id, invocation, source["id"])
        started = time.monotonic()
        response = download(source["url"], source["headers"])
        batches.finish_attempt(connection, attempt_id, response.error or "ok", _milliseconds_since(started))
        if not response.temporary or number == MAX_ATTEMPTS:
            return response
        wait_seconds = 2 ** (number - 1) if response.retry_after_seconds is None else response.retry_after_seconds
        time.sleep(min(wait_seconds, MAX_RETRY_WAIT_SECONDS))


def _observe(row: dict, run: dict, source_id: str) -> dict:
    """Give a row its identity and eligibility. No row is dropped or merged."""
    record = {name: _storable(value) for name, value in row.items()}
    key = record.pop("key")
    record["invalid_reason"] = record["invalid_reason"] or _fault(record)
    content = [record[name] for name in ("title", "url", "text", "published_at", "details")]
    return {
        "observation_id": _sha256([source_id, key]),
        "eligibility": _eligibility(record, run["window_start"], run["window_end"]),
        "content_sha256": _sha256(content),
        "record": record,
    }


def _mark_changes(connection: psycopg.Connection, run: dict, source_id: str, observations: list[dict]) -> None:
    """Compare each row with the last batch that had it or, when there is none, with the same listing higher up."""
    ids = [observation["observation_id"] for observation in observations]
    earlier, higher_up = batches.previous_contents(connection, source_id, run["window_end"], ids), {}
    for observation in observations:
        identity, current = observation["observation_id"], observation["content_sha256"]
        known = earlier.get(identity) or higher_up.get(identity) or [None]
        previous = current if current in known else known[-1]
        observation["previous_sha256"] = previous
        observation["change"] = "new" if not previous else "unchanged" if previous == current else "revised"
        higher_up[identity] = [current]


def _fault(record: dict) -> str | None:
    if not (record["title"] or "").strip():
        return "the title is missing"
    try:
        url = urlsplit(record["url"] or "")
    except ValueError:
        return "the url is not valid"
    return None if url.scheme in ("http", "https") and url.hostname else "the url is not valid"


def _eligibility(record: dict, window_start: datetime, window_end: datetime) -> str:
    if record["invalid_reason"]:
        return "invalid"
    dates = [date for date in (record["published_at"], record["updated_at"]) if date]
    if not dates:
        return "undated"
    in_window = any(_first_moment(date) <= window_end and _last_moment(date) >= window_start for date in dates)
    return "eligible" if in_window else "outside_window"


def _first_moment(date: str) -> datetime:
    moment = datetime.fromisoformat(date)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _last_moment(date: str) -> datetime:
    """A date without a time stands for the whole day."""
    is_whole_day = len(date) == len("2026-01-01")
    return _first_moment(date) + (timedelta(days=1, microseconds=-1) if is_whole_day else timedelta())


def _coverage(
    connection: psycopg.Connection, run: dict, source: dict, observations: list[dict], error: str | None
) -> tuple[str, str]:
    """Could the source have published something in the window that this listing no longer shows?"""
    if error:
        return "gap", "the listing could not be read in full"
    if not observations:
        return "unknown", "the listing is empty"
    oldest = observations[-1]["record"]["published_at"]
    dates = [_first_moment(row["record"]["published_at"]) for row in observations if row["record"]["published_at"]]
    # Not every feed keeps to newest first, and then its last row says nothing about the rows it left out.
    newest_first = source["route"] in NEWEST_FIRST_ROUTES and dates == sorted(dates, reverse=True)
    if newest_first and oldest and dates[-1] <= run["window_start"]:
        return "complete", "the listing reaches back to the start of the window"
    earlier = batches.previous_listing(connection, source["id"], run["window_end"])
    if not earlier:
        return "unknown", "there is no earlier batch to compare with"
    current = {observation["observation_id"] for observation in observations}
    shared = len(current & earlier)
    reason = f"{shared} of {len(current)} rows were also in the last batch"
    return ("complete" if shared >= min(MIN_OVERLAP, len(current), len(earlier)) else "gap"), reason


def _storable(value):
    """PostgreSQL stores neither NUL, nor half of a surrogate pair, nor a number that is not finite."""
    if isinstance(value, dict):
        return {_storable(name): _storable(item) for name, item in value.items()}
    if isinstance(value, list):
        return [_storable(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value.replace("\0", "").encode("utf-8", "replace").decode() if isinstance(value, str) else value


def _sha256(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _milliseconds_since(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


# ========================================================================
# ONE RUN
# ========================================================================


def collect(connection: psycopg.Connection, run_id: str) -> dict:
    """Finish the run and return its private report. A finished run is only reported on."""
    batches.lock_run(connection, run_id)
    run = batches.get_run(connection, run_id)
    if not run["status"]:
        invocation = batches.start_invocation(connection, run_id)
        finished = batches.finished_sources(connection, run["batch_id"])
        for source in run["config"]["sources"]:
            if source["enabled"] and source["id"] not in finished:
                collect_source(connection, run, invocation, source)
        batches.commit_batch(connection, run_id, run["batch_id"], invocation)
    return build_report(connection, run["batch_id"])


def build_report(connection: psycopg.Connection, batch_id: str) -> dict:
    batch = batches.read_batch(connection, batch_id)
    invocations = batches.read_invocations(connection, batch["run_id"])
    sources = [
        {
            **source,
            "network_ms": sum(attempt["network_ms"] or 0 for attempt in source["attempts"]),
            # The first request after each start is not a retry.
            "retries": len(source["attempts"]) - len({attempt["invocation"] for attempt in source["attempts"]}),
            "reused": source["invocation"] < len(invocations),
            "resumed": source["attempts"][0]["invocation"] < source["invocation"],
        }
        for source in batch["sources"]
    ]

    def count(values) -> dict:
        values = list(values)
        return {value: values.count(value) for value in sorted(set(values))}

    return {
        **{name: batch[name] for name in ("run_id", "batch_id", "status", "window")},
        "invocations": invocations,
        "totals": {
            "sources": count(source["status"] for source in sources),
            "coverage": count(source["coverage"] for source in sources),
            "observations": len(batch["observations"]),
            "eligibility": count(row["eligibility"] for row in batch["observations"]),
            "change": count(row["change"] for row in batch["observations"]),
            **{name: sum(source[name] for source in sources) for name in ("network_ms", "parse_ms", "retries")},
        },
        "sources": sources,
    }


# ========================================================================
# PRIMARY EXECUTION
# ========================================================================


def _utc_argument(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    if not moment.tzinfo:
        raise ValueError("The time needs an offset")
    return moment.astimezone(timezone.utc)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Collect news sources into a frozen, private batch.")
    parser.add_argument("--env-file", default=".env", help="ignored file that sets NEWS_DATABASE_URL")
    parser.add_argument("--schema", default=batches.DEFAULT_SCHEMA, help="collector, or a test_ schema")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="start a new batch")
    run.add_argument("--config", type=Path, required=True, help="private TOML source registry")
    run.add_argument("--window-end", type=_utc_argument, help="ISO time with an offset; now when left out")
    resume = commands.add_parser("resume", help="finish an interrupted run with its frozen settings")
    resume.add_argument("run_id")
    show = commands.add_parser("show", help="print a committed batch as JSON")
    show.add_argument("batch_id")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    load_dotenv(arguments.env_file)
    try:
        dsn = os.environ.get("NEWS_DATABASE_URL")
        if not dsn:
            raise ValueError("Set NEWS_DATABASE_URL in an ignored environment file")
        if arguments.command == "show":
            print(json.dumps(batches.open_batch(dsn, arguments.batch_id, arguments.schema), indent=2))
            return 0
        config = load_config(arguments.config) if arguments.command == "run" else None
        with batches.connect(dsn, arguments.schema) as connection:
            batches.create_tables(connection, arguments.schema)
            if config:
                window_end = arguments.window_end or datetime.now(timezone.utc)
                run_id = batches.create_run(connection, config, window_end)
            else:
                run_id = arguments.run_id
            print(f"Run {run_id}", file=sys.stderr, flush=True)
            report = collect(connection, run_id)
        REPORT_FOLDER.mkdir(parents=True, exist_ok=True)
        path = REPORT_FOLDER / f"{report['run_id']}.json"
        path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps({**{name: report[name] for name in ("run_id", "batch_id", "status")}, "report": str(path)}))
        return 1 if report["status"] == "failed" else 0
    except (ValueError, OSError) as error:
        print(f"Collection stopped: {error}", file=sys.stderr)
    except psycopg.Error as error:
        # The driver's message can name the private database host.
        print(f"Collection stopped: database error {type(error).__name__}", file=sys.stderr)
    return 2
