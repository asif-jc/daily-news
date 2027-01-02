"""Trace one private edition from discovery to citations without rerunning any stage."""

import argparse
import json
from collections import Counter, defaultdict
from urllib.parse import urlsplit
from uuid import UUID

from daily_news.storage import batches, stories
from daily_news import collect, timeline
from daily_news.collection.config import source_metadata
from daily_news.curation.shared import run_command

PROVENANCE = """
    SELECT p.source_id, p.number, p.outcome AS evidence, r.outcome AS analysis,
           e.number AS event, e.outcome AS selection, s.outcome AS writing
    FROM evidence_parts p
    LEFT JOIN records r ON r.analysis_id = %(analysis_id)s AND r.number = p.number AND r.part_id = p.part_id
    LEFT JOIN event_members m ON m.grouping_id = %(grouping_id)s AND m.number = r.number
    LEFT JOIN events e ON e.grouping_id = m.grouping_id AND e.number = m.event_number
    LEFT JOIN stories s ON s.writing_id = %(writing_id)s AND s.number = e.number
    WHERE p.evidence_id = %(evidence_id)s ORDER BY p.number
"""


def credits(approved, origins):
    """One story can cite several feeds, and cite a single feed in several sections."""
    direct, references = Counter(), Counter()
    for story in approved:
        feeds, hosts = set(), set()
        for section in story["sections"]:
            for citation in section["citations"]:
                if citation["number"] is None:
                    hosts.add(urlsplit(citation["url"]).hostname)
                else:
                    feeds.add(origins[citation["number"]])
        direct.update(sorted(feeds))
        references.update(sorted(hosts))
    return direct, references


def source_counts(parts):
    # Selecting two reports of the same event still buys just one story.
    events = {part["event"]: part for part in parts if part["event"] is not None}
    return {
        "evidence": Counter(part["evidence"] for part in parts),
        "analysis": Counter(part["analysis"] for part in parts if part["analysis"]),
        "discovered_events": len(events),
        "selection": Counter(part["selection"] for part in events.values() if part["selection"]),
        "writing": Counter(part["writing"] for part in events.values() if part["writing"]),
    }


def report(connection, edition_id):
    edition = stories.read_edition(connection, edition_id)
    batch = batches.read_batch(connection, edition["batch_id"])
    collection = collect.build_report(connection, edition["batch_id"])
    health = {row["source_id"]: row for row in collection["sources"]}
    origins, parts = {}, defaultdict(list)
    for row in connection.execute(PROVENANCE, edition):
        origins[row["number"]] = row["source_id"]
        parts[row["source_id"]].append(row)
    direct, references = credits(edition["stories"], origins)
    routes = {source["id"]: source["route"] for source in batch["config"]["sources"]}
    by_route, _ = credits(edition["stories"], {n: routes[key] for n, key in origins.items()})
    sources = {}
    for source in batch["config"]["sources"]:
        key = source["id"]
        sources[key] = {
            **source_metadata(source),
            "route": source["route"], "limit": source["limit"],
            "collection": health.get(key, {"status": "disabled" if not source["enabled"] else "missing"}),
            **source_counts(parts[key]),
            "cited_stories": direct[key],
        }

    # Keep shared requests at stage grain. Charging every contributing feed would inflate totals.
    stages = []
    wanted = edition_id
    for name, queries in timeline.STAGES.items():
        run = connection.execute(queries["run"], {"id": wanted}).fetchone()
        stage = timeline.read_stage(connection, name, run)
        if name in ("analysis", "grouping", "writing"):
            stage["model"] = connection.execute(
                """SELECT count(DISTINCT call_id) AS calls, count(*) AS requests,
                          count(*) - count(DISTINCT call_id) AS retries,
                          sum(prompt_tokens) AS prompt_tokens, sum(completion_tokens) AS completion_tokens,
                          count(*) FILTER (WHERE prompt_tokens IS NULL OR completion_tokens IS NULL) AS missing_usage
                   FROM model_attempts WHERE run_id = %s""", (run["run_id"],)
            ).fetchone()
        stages.insert(0, stage)
        wanted = run["input_id"]
    return {
        "edition_id": edition_id, "window": batch["window"], "stories": len(edition["stories"]),
        "cited_stories_by_route": by_route,
        "withheld": len(edition["withheld"]), "sources": sources, "secondary_hosts": references, "stages": stages,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--schema", default=batches.DEFAULT_SCHEMA)
    parser.add_argument("edition_id", type=UUID)
    args = parser.parse_args(argv)

    def read(dsn):
        with batches.connect(dsn, args.schema) as connection, connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            print(json.dumps(report(connection, str(args.edition_id)), indent=2, sort_keys=True))
        return 0

    return run_command("Coverage", args.env_file, read)


if __name__ == "__main__":
    raise SystemExit(main())
