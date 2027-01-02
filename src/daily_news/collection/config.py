"""Read the collector's private source registry and resolve every default before a run freezes it."""

import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from daily_news.collection.routes import ROUTES

DEFAULT_WINDOW_HOURS = 24
DEFAULT_LIMIT = 100
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
SOURCE_DEFAULTS = {"enabled": True, "limit": DEFAULT_LIMIT, "headers": {}}


DEFAULT_MEDIA = {
    "rss": "feed",
    "reddit": "social",
    "x": "social",
    "hacker_news": "discussion",
    "github_releases": "release",
    "github_trending": "repository",
    "bls_cpi": "statistics",
    "hugging_face_papers": "research",
    "snowflake_releases": "release",
}
SOCIAL_TARGETS = {
    "reddit": r"https://www\.reddit\.com/r/([A-Za-z0-9_]{2,21})/new/",
    "x": r"https://x\.com/([A-Za-z0-9_]{1,15})",
}


def social_target(route: str, url: str) -> str:
    match = re.fullmatch(SOCIAL_TARGETS[route], url)
    if not match:
        raise ValueError(f"Invalid {route} public listing URL")
    return match[1].lower()


def load_config(path: Path) -> dict:
    registry = tomllib.loads(path.read_text(encoding="utf-8"))
    unknown = set(registry) - {"window_hours", "sources"}
    if unknown:
        raise ValueError(f"Unknown settings: {', '.join(sorted(unknown))}")
    window_hours = registry.get("window_hours", DEFAULT_WINDOW_HOURS)
    if type(window_hours) is not int or window_hours < 1:
        raise ValueError("window_hours must be a whole number of at least 1")
    sources = [_resolve_source(source) for source in registry.get("sources", [])]
    ids = [source["id"] for source in sources]
    if len(ids) != len(set(ids)):
        raise ValueError("Each source needs its own id")
    if not any(source["enabled"] for source in sources):
        raise ValueError("Enable at least one source")
    return {"window_hours": window_hours, "sources": sources}


def source_metadata(source: dict) -> dict:
    """Interpret a frozen source without consulting today's registry or changing older snapshots."""
    return {
        "publisher_family": source.get("publisher_family", source["id"]),
        "medium": source.get("medium", DEFAULT_MEDIA.get(source["route"], "unknown")),
        "beats": list(source.get("beats", [])),
        "cadence_hours": source.get("cadence_hours"),
    }


def _validate_metadata(source: dict) -> None:
    name = source["id"]
    for field in ("publisher_family", "medium"):
        value = source.get(field, name)
        if not isinstance(value, str) or not value.strip() or value != value.strip():
            raise ValueError(f"Source {name}: {field} must be nonempty text without surrounding spaces")
    beats = source.get("beats", [])
    if (
        not isinstance(beats, list)
        or any(not isinstance(beat, str) or not beat.strip() or beat != beat.strip() for beat in beats)
        or len(set(beats)) != len(beats)
    ):
        raise ValueError(f"Source {name}: beats must be a list of distinct nonempty labels")
    cadence = source.get("cadence_hours")
    if cadence is not None and (type(cadence) is not int or cadence < 1):
        raise ValueError(f"Source {name}: cadence_hours must be a whole number of at least 1")


def _resolve_source(source: dict) -> dict:
    name = source.get("id")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise ValueError(f"Source id {name!r} must use lowercase letters, digits and hyphens")
    unknown = set(source) - {"id", "route", "url", *SOURCE_DEFAULTS, "publisher_family", "medium", "beats", "cadence_hours"}
    if unknown:
        raise ValueError(f"Source {name} has unknown settings: {', '.join(sorted(unknown))}")
    resolved = {**SOURCE_DEFAULTS, **source}
    if resolved.get("route") not in ROUTES:
        raise ValueError(f"Source {name} needs a route: {', '.join(ROUTES)}")
    url = urlsplit(str(resolved.get("url")))
    if not url.hostname or not (
        url.scheme == "https" or (url.scheme == "http" and url.hostname in LOOPBACK_HOSTS)
    ):
        raise ValueError(f"Source {name} needs an https url")
    if type(resolved["enabled"]) is not bool:
        raise ValueError(f"Source {name}: enabled must be true or false")
    if type(resolved["limit"]) is not int or resolved["limit"] < 1:
        raise ValueError(f"Source {name}: limit must be a whole number of at least 1")
    headers = resolved["headers"]
    if not isinstance(headers, dict) or not all(isinstance(value, str) for value in headers.values()):
        raise ValueError(f"Source {name}: headers must be a table of text values")
    if resolved["route"] in SOCIAL_TARGETS:
        social_target(resolved["route"], resolved["url"])
        if headers:
            raise ValueError("Browser sources require anonymous access")
    _validate_metadata(resolved)
    return {**resolved, **source_metadata(resolved)}
