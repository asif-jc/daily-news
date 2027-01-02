"""Compare two private, bounded source samples without a database or publication step."""

import argparse
import json
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from dotenv import load_dotenv

from daily_news.collection import social
from daily_news.collection.config import SOCIAL_TARGETS, load_config, social_target, source_metadata
from daily_news.collection.download import download
from daily_news.collection.routes import ROUTES, utc_time
from daily_news.curation.shared import milliseconds_since, sha256

ROOT = Path(".local/trials")


def web_link(url):
    try:
        parsed = urlsplit(url or "")
        return bool(parsed.hostname and parsed.scheme in ("https", "http") and parsed.username is None)
    except ValueError:
        return False


def inspect_row(source, row):
    route, details = source["route"], row["details"]
    key, link = str(row["key"] or ""), row["url"] or ""
    author = details.get("author")
    flags = []
    if not key or not row["title"] or row["invalid_reason"] or not web_link(link):
        flags.append("invalid identity or URL")
    if route in SOCIAL_TARGETS:
        name = social_target(route, source["url"])
        if route == "x":
            if (author or "").lower() != name:
                flags.append("different author")
            if link.lower() != f"https://x.com/{name}/status/{key}":
                flags.append("different profile or status")
        elif not link.lower().startswith(f"https://www.reddit.com/r/{name}/comments/{key}/"):
            flags.append("different community or thread")
        if not author:
            flags.append("missing author")
        if details.get("reply_sample") == "blocked":
            flags.append("blocked reply sample")
    published = utc_time(row["published_at"])
    if not published:
        flags.append("update only" if utc_time(row["updated_at"]) else "undated")
    elif datetime.fromisoformat(published) > datetime.now(timezone.utc):
        flags.append("future publication")
    links = [details.get("link"), *details.get("links", [])] if route in SOCIAL_TARGETS else [link]
    body = bool((row["text"] or "").strip())
    primary = any(web_link(item) for item in links)
    if not (body or primary):
        flags.append("no body or primary link")
    return {
        "id": sha256(key), "url_hash": sha256(link), "published": published, "author": author,
        "title": (row["title"] or "")[:120], "body": body, "primary_link": primary, "flags": flags,
    }


def capture(source):
    started = time.monotonic()
    result = {"at": datetime.now(timezone.utc).isoformat(), "rows": [], "error": None, "blocked": False}
    browser = source["route"] in SOCIAL_TARGETS
    try:
        response = social.capture(source) if browser else download(source["url"], source["headers"])
        if response.error:
            result["error"] = response.error
            result["blocked"] = browser and any(
                word in response.error.lower() for word in ("verification", "login", "sign-in")
            )
        else:
            for row in ROUTES[source["route"]](response.body, source["url"]):
                # The RSS parser can report a malformed feed after its last entry.
                if len(result["rows"]) >= source["limit"]:
                    continue
                sample = inspect_row(source, row)
                result["rows"].append(sample)
                if "blocked reply sample" in sample["flags"]:
                    result["blocked"] = True
                    break
    except Exception as problem:
        # Exceptions from third-party parsers can include request URLs or response bodies.
        result["error"] = type(problem).__name__
    result["duration_ms"] = milliseconds_since(started)
    return result


def summarize(sample):
    rows = sample["rows"]
    flags = Counter(flag for row in rows for flag in row["flags"])
    if sample["error"]:
        flags[sample["error"]] += 1
    if not rows:
        flags["empty sample"] += 1
    return {
        "at": sample["at"], "duration_ms": sample["duration_ms"], "listed": len(rows),
        "duplicates": len(rows) - len({r["id"] for r in rows}),
        "oldest_publication": min((r["published"] for r in rows if r["published"]), default=None),
        "dated": sum(bool(r["published"]) for r in rows),
        "with_body": sum(r["body"] for r in rows), "with_link": sum(r["primary_link"] for r in rows),
        "issues": flags, "examples": sorted(rows, key=lambda row: not row["flags"])[:3],
    }


def compare(first, second):
    old, new = ({r["id"]: r for r in s["rows"]} for s in (first, second))
    shared = old.keys() & new.keys()
    changed = {field: sum(old[k][field] != new[k][field] for k in shared) for field in ("url_hash", "author", "published")}
    summaries = [summarize(first), summarize(second)]
    concerns = any(s["issues"] or s["duplicates"] for s in summaries) or any(changed.values()) or len(shared) < 2
    return {
        "captures": summaries, "shared": len(shared), "new": len(new.keys() - old.keys()),
        "missing": len(old.keys() - new.keys()), "possible_gap": len(shared) < 2,
        "changed_urls": changed["url_hash"], "changed_authors": changed["author"],
        "changed_dates": changed["published"],
        "decision": "investigate" if concerns else "manual review",
    }


def save(path, value):
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temp:
        json.dump(value, temp, indent=2)
    Path(temp.name).replace(path)


def run(config, trial, number):
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,63}", trial):
        raise ValueError("Use a short lowercase trial name with digits or hyphens")
    sources = [s for s in config["sources"] if s["enabled"]]
    if any(s["route"] not in ("rss", "x", "reddit") for s in sources):
        raise ValueError("Trial only public RSS, X and Reddit candidates")
    folder = ROOT / trial
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    identity = folder / "registry.json"
    if not identity.exists() and number == 1:
        save(identity, sha256(config))
    if not identity.exists() or json.loads(identity.read_text()) != sha256(config):
        raise ValueError("Start a new trial with pass 1 for this registry")
    report = {}
    reused = 0
    for current in range(1, number + 1):
        for source in sources:
            key = source["id"]
            path = folder / f"{current}-{key}.json"
            if path.exists():
                sample = json.loads(path.read_text())
                reused += 1
            elif current != number:
                raise ValueError("Complete pass 1 before starting pass 2")
            else:
                sample = capture(source)
                save(path, sample)
            if sample["blocked"]:
                raise ValueError(f"{key} requires browser verification. Stop and inspect the private checkpoint.")
            if current == 1:
                report[key] = sample
            else:
                report[key] = {**source_metadata(source), **compare(report[key], sample)}
    if number == 2:
        save(folder / "comparison.json", report)
    return {"pass": number, "sources": len(sources), "reused_samples": reused, "retries": 0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--trial", required=True)
    parser.add_argument("--pass", dest="number", type=int, choices=(1, 2), required=True)
    args = parser.parse_args(argv)
    load_dotenv(".env")
    try:
        print(json.dumps(run(load_config(args.config), args.trial, args.number)))
    except (ValueError, OSError) as problem:
        parser.exit(2, f"Trial stopped: {problem}\n")


if __name__ == "__main__":
    main()
