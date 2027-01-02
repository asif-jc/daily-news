"""Check from outside that readers got this morning's edition. It uses only the public site, so it also sees a dead worker.

Usage: python -m daily_news.freshness --site-url URL
"""

import argparse
import hashlib
import json
from datetime import datetime, time, timedelta, timezone

from daily_news.legacy.monitoring import report

from daily_news.publish import MANIFEST, read_back
from daily_news.delivery.render import HOME_ZONE, edition_path

START_HOUR, TARGET_HOUR = 3, 7  # In Auckland: when the run is due, and when its edition has to be public.
CLOCK_TOLERANCE = timedelta(minutes=5)
ISSUE_TITLE = "The morning edition did not reach its readers"
ISSUE_TEXT = (
    f"By 07:00 in {HOME_ZONE.key} the site did not serve a complete edition of this morning. The run can be missed, late or "
    "stopped, or Pages can serve other files. Inspect the private run with news-timeline. "
    "This issue closes once the edition is served."
)


def latest(hour: int, moment: datetime) -> datetime:
    """The last time, at or before this moment, that it was this hour in the configured zone."""
    today = moment.astimezone(HOME_ZONE).date()
    due = datetime.combine(today, time(hour), HOME_ZONE)
    return due if due <= moment else datetime.combine(today - timedelta(days=1), time(hour), HOME_ZONE)


def check_edition(site_url: str, now: datetime) -> dict:
    """Healthy when the site serves the front page and the archived page of the last edition that has to be public."""
    due = latest(START_HOUR, latest(TARGET_HOUR, now))
    try:
        site_url = site_url.rstrip("/") + "/"
        manifest = json.loads(read_back(site_url, MANIFEST))
        # Writing can finish a day late, so only the cutoff tells which morning it is. The next one can be early.
        cutoff = datetime.fromisoformat(manifest["cutoff_at"])
        expected = (due, latest(START_HOUR, now))
        is_expected = cutoff in expected
        if manifest.get("manual_refresh") is True:
            morning = latest(START_HOUR, cutoff)
            is_expected = morning in expected and morning < cutoff <= datetime.fromisoformat(manifest["generated_at"])
        if not is_expected or not due <= datetime.fromisoformat(manifest["generated_at"]) <= now + CLOCK_TOLERANCE:
            raise ValueError(f"The site does not serve the edition of {due.date()}")
        for path in ("index.html", edition_path(manifest)):
            if hashlib.sha256(read_back(site_url, path)).hexdigest() != manifest["files"][path]:
                raise ValueError(f"The site serves another {path} than its manifest names")
    except Exception as error:  # The site can serve anything, and each of those is a failed delivery.
        return {"healthy": False, "problem": f"{type(error).__name__}: {error}"}
    return {"healthy": True, "edition_id": manifest["edition_id"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that the site serves this morning's edition.")
    parser.add_argument("--site-url", required=True)
    arguments = parser.parse_args(argv)
    return report(check_edition(arguments.site_url, datetime.now(timezone.utc)), ISSUE_TITLE, ISSUE_TEXT)


if __name__ == "__main__":
    raise SystemExit(main())
