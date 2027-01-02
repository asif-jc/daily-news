"""Give each selected event one editorial budget charge using its frozen inputs."""

from daily_news.region import CODE, is_local
from daily_news.storage import batches, records
from daily_news.collection.config import SOCIAL_TARGETS, source_metadata

TOPIC_BEATS = {
    "ai": "ai", "technology": "software", "software": "software", "data": "software",
    "science": "science", "environment": "science", "economy": "markets", "business": "markets",
    "energy": "markets", "markets": "markets", "politics": "global", "conflict": "global",
    "global": "global", "local": "nz", CODE.lower(): "nz", "discovery": "discovery",
}


def primary_beat(metadata, record, watch):
    if (watch or "").startswith(CODE.lower() + "-") or is_local(record["geography"]):
        return "nz"
    # Specialist feeds give a finer label than the model's broad Technology category.
    for label in [*metadata["beats"], *record["topics"]]:
        if beat := TOPIC_BEATS.get(label.casefold()):
            return beat
    return "discovery"


def candidates(connection, grouping):
    """Use the first independent report, preferring the update over earlier background."""
    batch = batches.read_batch(connection, grouping["batch_id"])
    registry = {source["id"]: source for source in batch["config"]["sources"]}
    analysis = records.read_records(connection, grouping["analysis_id"])
    by_number = {record["number"]: record for record in analysis["records"]}
    watches = {}
    if grouping["profile"].get("watchlist"):
        watches = {
            row["number"]: row["topic"] for row in connection.execute(
                "SELECT number, topic FROM watch_matches WHERE grouping_id = %s", (grouping["grouping_id"],)
            )
        }

    result = []
    for event in grouping["events"]:
        if event["outcome"] != "selected":
            continue
        primary = min(
            (member for member in event["members"] if member["copy_of"] is None),
            key=lambda member: (member["novelty"] != "update", member["number"]),
        )
        source = registry[primary["source_id"]]
        metadata = source_metadata(source)
        publisher = metadata["publisher_family"]
        # Older RNZ section feeds predate explicit publisher families.
        if publisher == source["id"] and publisher.startswith("rnz-"):
            publisher = "rnz"
        watch = watches.get(event["number"])
        result.append({
            **{name: event[name] for name in ("number", "event_id", "importance", "rank")},
            "protected": event["importance"] >= 9 or watch is not None,
            "beat": primary_beat(metadata, by_number[primary["number"]], watch),
            "publisher": publisher,
            "platform": source["route"] if source["route"] in SOCIAL_TARGETS else None,
            "medium": metadata["medium"],
            "source_id": source["id"],
        })
    return result
