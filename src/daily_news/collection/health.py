"""Private source diagnostics, reconstructed as of one committed batch."""

from collections import defaultdict
from datetime import datetime, timezone

from daily_news.storage.batches import utc


def source_history(connection, batch: dict) -> dict:
    """Order by actual read time. Backfills must not rewrite an earlier report."""
    rows = connection.execute(
        """WITH reads AS (
               SELECT source_id, finished_at, error,
                      max(finished_at) FILTER (WHERE error IS NULL) OVER (PARTITION BY source_id) AS last_ok,
                      EXISTS (SELECT FROM observations o WHERE o.batch_id = s.batch_id
                              AND o.source_id = s.source_id AND change = 'new') AS discovered
               FROM source_results s JOIN batches USING (batch_id)
               WHERE committed_at <= %s
           )
           SELECT source_id, last_ok, max(finished_at) FILTER (WHERE discovered) AS last_discovery,
                  count(*) FILTER (WHERE last_ok IS NULL OR finished_at > last_ok) AS failures
           FROM reads GROUP BY source_id, last_ok""",
        (batch["committed_at"],),
    )
    history = {row["source_id"]: row for row in rows}
    sources = {source["id"]: source for source in batch["config"]["sources"]}
    observations = defaultdict(list)
    for row in batch["observations"]:
        observations[row["source_id"]].append(row)
    result = {}
    for source in batch["sources"]:
        name = source["source_id"]
        cadence = sources[name].get("cadence_hours")
        result[name] = diagnose(source, observations[name], history[name], cadence, batch["window"]["end"])
    return result


def diagnose(source: dict, observations: list[dict], history: dict, cadence: int | None, cutoff: str) -> dict:
    dates = []
    for row in observations:
        if row["published_at"] and row["eligibility"] != "invalid":
            date = datetime.fromisoformat(row["published_at"])
            dates.append((date if date.tzinfo else date.replace(tzinfo=timezone.utc), row["published_at"]))
    error = (source["error"] or "").lower()
    flags = []
    if error:
        if any(term in error for term in ("login", "sign-in", "verification")):
            flags.append("check_browser_session")
        elif "403" in error or "401" in error:
            flags.append("access_denied")
        else:
            flags.append("read_failed")
        if history["failures"] >= 2:
            flags.append("repeated_failure")
    elif not observations or all(o["eligibility"] == "outside_window" for o in observations):
        flags.append("quiet")
    if source["coverage"] == "gap" and not error:
        flags.append("bounded_sample" if source["coverage_reason"].startswith("bounded sample") else "missing_overlap")
    if any(o["eligibility"] == "invalid" for o in observations):
        flags.append("invalid_entries")
    if any(not o["published_at"] for o in observations):
        flags.append("missing_publication_date")
    if cadence and dates and (datetime.fromisoformat(cutoff) - max(dates)[0]).total_seconds() > cadence * 3600:
        flags.append("past_expected_cadence")
    return {
        "flags": flags,
        "consecutive_failures": history["failures"],
        "last_success_at": history["last_ok"] and utc(history["last_ok"]),
        "last_discovery_at": history["last_discovery"] and utc(history["last_discovery"]),
        "latest_original_in_listing": max(dates)[1] if dates else None,
        "first_discoveries": sum(o["change"] == "new" for o in observations),
        "revisions": sum(o["change"] == "revised" for o in observations),
    }
