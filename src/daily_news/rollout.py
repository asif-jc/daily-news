"""Compare exhaustive editions and a privately exported balanced run without changing production."""

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from uuid import UUID

from daily_news.storage import batches, stories
from daily_news import coverage, publish
from daily_news.curation import editorial
from daily_news.curation.shared import run_command


def observed(connection, writing_id):
    report = coverage.report(connection, writing_id)
    stages = report["stages"]
    start = datetime.fromisoformat(stages[0]["starts"][0]["started_at"])
    durations = [attempt["elapsed_seconds"] for attempt in stages[-1]["starts"]]
    gaps = {}
    for key, source in report["sources"].items():
        result = source["collection"]
        if result["status"] in ("failed", "partial", "missing") or result.get("coverage") == "gap":
            gaps[key] = {field: result.get(field) for field in ("status", "coverage", "coverage_reason")}
    finish = datetime.fromisoformat(stages[-1]["committed_at"])
    return {
        "collection_to_writing_seconds": (finish - start).total_seconds(),
        "writing_seconds": None if None in durations else sum(durations),
        "model": {row["stage"]: row["model"] for row in stages if "model" in row},
        "source_gaps": gaps,
        "withheld": report["withheld"],
    }


def comparison(connection, writing_id, policy):
    result = editorial.replay(connection, writing_id, policy)
    edition = stories.read_edition(connection, writing_id)
    if "selection" in edition["config"]:
        raise ValueError("Baseline must use exhaustive writing")
    result["grouping_id"] = edition["grouping_id"]
    titles = {row["event_id"]: row["title"] for row in edition["stories"]}
    result["displaced"] = [
        {**row, "title": titles[row["event_id"]]} for row in result["order"]
        if row["event_id"] in result["displaced_approved"]
    ]
    result["observed_baseline"] = observed(connection, writing_id)
    return result


def shadow(connection, writing_id, folder, policy):
    edition = stories.read_edition(connection, writing_id)
    plan = edition["config"].get("selection")
    if not plan or plan["policy"] != policy:
        raise ValueError("Shadow needs the same selection policy")
    release = publish.get_release(connection, writing_id)
    delivery = connection.execute("SELECT 1 FROM deliveries WHERE edition_id = %s", (writing_id,)).fetchone()
    # A push can succeed before Pages readback or delivery has started.
    record = publish.deployment_record(writing_id)
    if record.exists() or (folder.resolve().parent / record.parent.name / record.name).exists():
        raise ValueError("Shadow has a recorded deployment")
    if release["verified_at"] or delivery or not {"index.html", "release.json"} <= release["files"].keys():
        raise ValueError("Expected a private export without delivery")
    for name, digest in release["files"].items():
        if hashlib.sha256((folder / writing_id / name).read_bytes()).hexdigest() != digest:
            raise ValueError("Shadow export differs from its saved hashes")
    approved = {row["event_id"] for row in edition["stories"]}
    rows = [row for row in plan["order"] if row["event_id"] in approved]
    return {
        "grouping_id": edition["grouping_id"], "batch_id": edition["batch_id"], "writing_id": writing_id, "approved": len(rows),
        "top_20": editorial.distribution(rows[:20]), "full": editorial.distribution(rows),
        "withheld_protected": [
            {"event_id": story["event_id"], "reason": story["reason"]}
            for story in edition["withheld"]
            if any(row["protected"] and row["event_id"] == story["event_id"] for row in plan["order"])
        ],
        "observed": observed(connection, writing_id),
    }


def assess(comparisons, trial):
    windows = {row["window"]["end"] for row in comparisons}
    missing = []
    if len(windows) < 7:
        missing.append("seven distinct cutoffs")
    if not trial or not any(row["grouping_id"] == trial["grouping_id"] for row in comparisons):
        missing.append("private balanced export paired with an exhaustive grouping")
    if any(event["protected"] for row in comparisons for event in row["displaced"]):
        missing.append("retention of protected approvals")
    return {"windows": len(windows), "status": "incomplete" if missing else "ready_for_review", "missing": missing}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--baseline", nargs=2, action="append", metavar=("SCHEMA", "ID"), default=[])
    parser.add_argument("--shadow", nargs=3, metavar=("SCHEMA", "ID", "RELEASES"))
    args = parser.parse_args(argv)

    def read(dsn):
        policy = editorial.load_policy(args.policy)
        comparisons = []
        trial = None
        for schema, value in args.baseline:
            with batches.connect(dsn, schema) as connection, connection.transaction():
                connection.execute("SET TRANSACTION READ ONLY")
                comparisons.append(comparison(connection, str(UUID(value)), policy))
        if args.shadow:
            schema, value, folder = args.shadow
            if not schema.startswith("test_"):
                raise ValueError("Use an isolated schema for the shadow")
            with batches.connect(dsn, schema) as connection, connection.transaction():
                connection.execute("SET TRANSACTION READ ONLY")
                trial = shadow(connection, str(UUID(value)), Path(folder), policy)
        verdict = assess(comparisons, trial)
        print(json.dumps({**verdict, "comparisons": comparisons, "shadow": trial}, indent=2))
        return 2 if verdict["missing"] else 0

    return run_command("Rollout", args.env_file, read)


if __name__ == "__main__":
    raise SystemExit(main())
